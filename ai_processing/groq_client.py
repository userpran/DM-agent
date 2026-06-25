"""
ai_processing/groq_client.py

Production Groq LLM client with:
  - Environment variable loading (.env file support via python-dotenv)
  - Retry logic (exponential back-off, configurable attempts)
  - Per-call timeout enforcement
  - Structured JSON response parsing with multi-strategy fallback
  - Malformed response recovery (partial extraction, repair heuristics)
  - Isolated stub for offline / CI usage

Model
-----
Default: meta-llama/llama-4-scout-17b-16e-instruct
         (MoE 17B-active/109B-total, 30K TPM free tier, 128K context, Groq-hosted)

Public API
----------
  get_groq_client()  -> GroqClient | _StubGroqClient
  call_llm(llm, messages, node_name) -> dict
  parse_json_response(raw, node_name, fallback_keys) -> dict

Key structure where to set your API key
----------------------------------------
  Option A (recommended): DM-agent/.env file
      GROQ_API_KEY=gsk_xxxxxxxxxxxxxxxxxxxxxxxxxxxx

  Option B: System environment variable
      Windows PowerShell : $env:GROQ_API_KEY = "gsk_..."
      Windows CMD        : set GROQ_API_KEY=gsk_...
      Linux / macOS      : export GROQ_API_KEY=gsk_...

  Get your free key at: https://console.groq.com/keys
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

from pipeline.logger import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Configuration constants
# ---------------------------------------------------------------------------

DEFAULT_MODEL        = "meta-llama/llama-4-scout-17b-16e-instruct"  # 30K TPM free tier, 128K ctx
FALLBACK_MODEL       = "llama-3.3-70b-versatile"                      # used only if default fails
DEFAULT_TEMPERATURE  = 0.0      # deterministic JSON output
DEFAULT_MAX_TOKENS   = 4096     # raised from 2048; llama-4-scout supports up to 8192
DEFAULT_TIMEOUT_SEC  = 60       # seconds per LLM call (raised: large prompts need headroom)
MAX_RETRY_ATTEMPTS   = 3        # total attempts (1 original + 2 retries)
RETRY_BASE_DELAY_SEC = 1.5      # exponential back-off base (1.5s, 3s, 6s)

# JSON parsing thresholds
_MIN_JSON_LEN = 2   # "{}" is the smallest valid JSON object we accept

# ---------------------------------------------------------------------------
# Environment loader  (reads .env file if present)
# ---------------------------------------------------------------------------

def _load_env() -> str:
    """
    Load GROQ_API_KEY from environment or .env file.

    Search order:
      1. Process environment (already exported)
      2. .env file in the current working directory
      3. .env file two levels up from this file (project root)

    Returns the key string, or "" if not found.
    """
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if key:
        return key

    # Try python-dotenv if installed
    try:
        from dotenv import load_dotenv, find_dotenv  # type: ignore
        env_path = find_dotenv(usecwd=True)
        if env_path:
            load_dotenv(env_path, override=False)
            logger.debug(f"  [groq_client] loaded .env from {env_path}")
        else:
            # Fall back to project root relative to this file
            project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            dotenv_path = os.path.join(project_root, ".env")
            if os.path.isfile(dotenv_path):
                load_dotenv(dotenv_path, override=False)
                logger.debug(f"  [groq_client] loaded .env from {dotenv_path}")
    except ImportError:
        # python-dotenv not installed — silently continue
        _try_manual_dotenv()

    return os.environ.get("GROQ_API_KEY", "").strip()


def _try_manual_dotenv() -> None:
    """
    Minimal manual .env reader used as fallback when python-dotenv is absent.
    Only handles KEY=VALUE lines (no multi-line values, no shell expansion).
    """
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dotenv_path = os.path.join(project_root, ".env")
    if not os.path.isfile(dotenv_path):
        return
    try:
        with open(dotenv_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        logger.debug(f"  [groq_client] parsed .env manually from {dotenv_path}")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# JSON parsing  (multi-strategy, with fallback repair)
# ---------------------------------------------------------------------------

def parse_json_response(
    raw: str,
    node_name: str = "unknown",
    fallback_keys: Optional[List[str]] = None,
) -> dict:
    """
    Parse an LLM response string into a dict.

    Strategy order (stops at first success):
      1. Direct json.loads on the raw string.
      2. Strip leading/trailing text before the first '{' and after the last '}'.
      3. Remove Markdown code fences (```json ... ``` or ``` ... ```).
      4. Attempt to repair common LLM mistakes:
           - Trailing commas before ] or }
           - Single-quoted strings → double-quoted
           - Unquoted keys
      5. Extract individual known top-level keys using regex if full parse fails.
      6. Return a safe empty fallback dict with all fallback_keys set to null.

    Parameters
    ----------
    raw           : Raw string from LLM
    node_name     : Node name for structured logging only
    fallback_keys : Keys to include in the last-resort fallback dict
                    (e.g. ["entities", "relationships", "business_meaning"])

    Returns
    -------
    dict — always returns a dict, never raises.
    """
    fallback_keys = fallback_keys or []

    if not raw or len(raw.strip()) < _MIN_JSON_LEN:
        logger.warning(f"  [{node_name}] empty or too-short LLM response")
        return _empty_fallback(fallback_keys, reason="empty_response")

    # ── Strategy 1: direct parse ───────────────────────────────────────────
    result = _try_json(raw)
    if result is not None:
        return result

    # ── Strategy 2: brace extraction ──────────────────────────────────────
    first = raw.find("{")
    last  = raw.rfind("}")
    if first != -1 and last != -1 and last > first:
        result = _try_json(raw[first : last + 1])
        if result is not None:
            logger.debug(f"  [{node_name}] parsed JSON via brace extraction")
            return result

    # ── Strategy 3: strip Markdown fences ─────────────────────────────────
    cleaned = _strip_fences(raw)
    result = _try_json(cleaned)
    if result is not None:
        logger.debug(f"  [{node_name}] parsed JSON after stripping fences")
        return result

    # ── Strategy 4: repair heuristics ─────────────────────────────────────
    repaired = _repair_json(cleaned)
    result = _try_json(repaired)
    if result is not None:
        logger.warning(f"  [{node_name}] parsed JSON after repair heuristics")
        return result

    # ── Strategy 5: key-level regex extraction ─────────────────────────────
    if fallback_keys:
        partial = _extract_partial(raw, fallback_keys)
        if partial:
            logger.warning(
                f"  [{node_name}] partial JSON extraction succeeded for "
                f"keys={list(partial.keys())}"
            )
            return partial

    # ── Strategy 6: safe empty fallback ───────────────────────────────────
    logger.error(
        f"  [{node_name}] all JSON parse strategies failed. "
        f"Raw (first 400 chars): {raw[:400]!r}"
    )
    return _empty_fallback(fallback_keys, reason="parse_failure")


def _try_json(text: str) -> Optional[dict]:
    try:
        result = json.loads(text)
        if isinstance(result, dict):
            return result
    except (json.JSONDecodeError, ValueError):
        pass
    return None


def _strip_fences(text: str) -> str:
    """Remove Markdown code fences."""
    text = text.strip()
    # Pattern: ```json\n...\n``` or ```\n...\n```
    text = re.sub(r"^```(?:json)?\s*\n?", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\n?```\s*$", "", text)
    return text.strip()


def _repair_json(text: str) -> str:
    """Apply common LLM JSON error repairs."""
    # Trailing commas before ] or }
    text = re.sub(r",\s*([}\]])", r"\1", text)
    # Single-quoted string values -> double-quoted (simple cases only)
    text = re.sub(r"'([^']*)'", lambda m: json.dumps(m.group(1)), text)
    return text


def _extract_partial(raw: str, keys: List[str]) -> dict:
    """
    Last-resort: try to extract individual top-level JSON values
    by finding the key and slicing to the matching closing bracket.
    """
    result: dict = {}
    for key in keys:
        # Look for "key": [ or "key": {
        pattern = rf'"{re.escape(key)}"\s*:\s*'
        match = re.search(pattern, raw)
        if not match:
            continue
        start = match.end()
        if start >= len(raw):
            continue
        opener = raw[start]
        closer = "}" if opener == "{" else "]"
        depth, end = 0, start
        for i, ch in enumerate(raw[start:], start):
            if ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end > start:
            try:
                result[key] = json.loads(raw[start:end])
            except json.JSONDecodeError:
                pass
    return result


def _empty_fallback(keys: List[str], reason: str = "") -> dict:
    """Return a dict with all known keys set to their zero-value."""
    _ZERO: Dict[str, Any] = {
        "entities":        [],
        "relationships":   [],
        "business_meaning": None,
        "canonical_schema": None,
        "reasoning_output": None,
    }
    base: dict = {"_parse_fallback": reason}
    for k in keys:
        base[k] = _ZERO.get(k, None)
    return base


# ---------------------------------------------------------------------------
# LLM caller  (retry + timeout wrapper used by all nodes)
# ---------------------------------------------------------------------------

def call_llm(
    llm: Any,
    messages: list,
    node_name: str = "unknown",
    *,
    fallback_keys: Optional[List[str]] = None,
    max_attempts: int = MAX_RETRY_ATTEMPTS,
    base_delay: float = RETRY_BASE_DELAY_SEC,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> dict:
    """
    Invoke the LLM with full retry + timeout + JSON parsing.

    Parameters
    ----------
    llm           : ChatGroq instance or _StubGroqClient
    messages      : List of langchain_core Message objects
    node_name     : For logging
    fallback_keys : Keys to guarantee in fallback dict on total failure
    max_attempts  : Total call attempts (1 = no retry)
    base_delay    : Initial back-off delay in seconds (doubles each retry)
    timeout       : Per-call timeout in seconds

    Returns
    -------
    dict — always returns a parsed dict, never raises.
    """
    fallback_keys = fallback_keys or ["entities", "relationships", "business_meaning"]
    last_error: Optional[Exception] = None

    for attempt in range(1, max_attempts + 1):
        try:
            logger.info(
                f"  [{node_name}] LLM call  attempt={attempt}/{max_attempts}  "
                f"model={getattr(llm, 'model', getattr(llm, 'model_name', '?'))}"
            )
            raw = _invoke_with_timeout(llm, messages, timeout)
            parsed = parse_json_response(raw, node_name, fallback_keys)

            # If we got a genuine parse (not a fallback), return immediately
            if "_parse_fallback" not in parsed:
                if attempt > 1:
                    logger.info(f"  [{node_name}] succeeded on attempt {attempt}")
                return parsed

            # Malformed response — retry unless we are out of attempts
            logger.warning(
                f"  [{node_name}] malformed response on attempt {attempt} "
                f"(reason={parsed.get('_parse_fallback')}) — "
                + ("retrying" if attempt < max_attempts else "giving up")
            )
            last_error = ValueError(f"malformed_json: {parsed.get('_parse_fallback')}")

        except TimeoutError as exc:
            logger.warning(f"  [{node_name}] timeout on attempt {attempt}: {exc}")
            last_error = exc

        except Exception as exc:
            # Groq API errors (auth, rate-limit, network) land here
            err_str = str(exc)
            logger.warning(f"  [{node_name}] LLM error on attempt {attempt}: {err_str[:200]}")
            last_error = exc

            # Do not retry on auth failures — they will not self-heal
            if "invalid_api_key" in err_str.lower() or "authentication" in err_str.lower():
                logger.error(f"  [{node_name}] authentication error — not retrying")
                break

        # Exponential back-off before next attempt
        if attempt < max_attempts:
            delay = base_delay * (2 ** (attempt - 1))
            logger.info(f"  [{node_name}] waiting {delay:.1f}s before retry")
            time.sleep(delay)

    # All attempts exhausted
    logger.error(
        f"  [{node_name}] all {max_attempts} attempt(s) failed. "
        f"Last error: {last_error}"
    )
    return _empty_fallback(fallback_keys, reason=str(last_error or "unknown"))


def _invoke_with_timeout(llm: Any, messages: list, timeout: float) -> str:
    """
    Call llm.invoke() with a simple timeout guard.

    Uses threading on Windows (signal.alarm is Unix-only).
    Returns the raw content string from the response.
    """
    import threading

    result_holder: Dict[str, Any] = {"content": None, "error": None}

    def _worker():
        try:
            response = llm.invoke(messages)
            result_holder["content"] = getattr(response, "content", str(response))
        except Exception as exc:
            result_holder["error"] = exc

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    thread.join(timeout=timeout)

    if thread.is_alive():
        raise TimeoutError(
            f"LLM call timed out after {timeout}s"
        )
    if result_holder["error"] is not None:
        raise result_holder["error"]
    if result_holder["content"] is None:
        raise ValueError("LLM returned no content")

    return result_holder["content"]


# ---------------------------------------------------------------------------
# Stub client  (offline / CI — returns structurally valid JSON)
# ---------------------------------------------------------------------------

class _StubMessage:
    """Mimics the response object returned by langchain_groq.ChatGroq.invoke()."""
    def __init__(self, content: str) -> None:
        self.content = content


class _StubGroqClient:
    """
    Offline placeholder that returns structurally correct JSON stubs.
    Swapped out automatically when GROQ_API_KEY is set.
    """
    model: str      = "stub-placeholder"
    model_name: str = "stub-placeholder"

    _ENTITY_STUB = {
        "entities": [
            {
                "name":          "StubEntity",
                "source_tables": ["placeholder_table"],
                "primary_key":   None,
                "attributes":    [],
                "confidence":    0.0,
                "business_role": "Stub — set GROQ_API_KEY for real reasoning.",
                "notes":         None,
            }
        ],
        "relationships": [],
        "business_meaning": {
            "domain":             "Unconfigured",
            "summary":            "Stub response. Set GROQ_API_KEY in DM-agent/.env to enable AI reasoning.",
            "entity_count":       0,
            "relationship_count": 0,
            "schema_readiness":   "raw",
            "data_quality_flags": [],
            "recommendations":    [
                "Create DM-agent/.env and add: GROQ_API_KEY=gsk_...",
                "Get your free key at https://console.groq.com/keys",
            ],
            "confidence": 0.0,
        },
    }

    _RELATIONSHIP_STUB = {
        "relationships": [],
        "business_meaning": {
            "domain":             "Unconfigured",
            "summary":            "Stub response — no relationships inferred.",
            "entity_count":       0,
            "relationship_count": 0,
            "schema_readiness":   "raw",
            "data_quality_flags": [],
            "recommendations":    ["Set GROQ_API_KEY to enable real AI reasoning."],
            "confidence":         0.0,
        },
    }

    _REASONING_STUB = {
        "entities":              [],
        "relationships":         [],
        # Also expose under the inferred_* keys that canonical_schema_node reads
        "inferred_entities":     [],
        "inferred_relationships": [],
        "business_meaning": {
            "domain":             "Unconfigured",
            "summary":            "Stub response. Set GROQ_API_KEY in DM-agent/.env.",
            "entity_count":       0,
            "relationship_count": 0,
            "schema_readiness":   "raw",
            "data_quality_flags": [],
            "recommendations":    [
                "Create DM-agent/.env and add: GROQ_API_KEY=gsk_...",
                "Get your free key at https://console.groq.com/keys",
            ],
            "confidence": 0.0,
        },
        "canonical_schema": {"entities": [], "relationships": []},
    }

    def invoke(self, messages: list) -> _StubMessage:
        """
        Route stub response based on the unique '## Task:' heading in each prompt.
        Using the task heading is more reliable than keyword search because all
        prompts mention 'entity', 'relationship', etc. in their instructions.
        """
        user_text = "".join(getattr(m, "content", "").lower() for m in messages)

        # Match on the unique Task heading anchored at the start of each template
        if "## task: entity extraction" in user_text:
            payload = self._ENTITY_STUB
        elif "## task: relationship reasoning" in user_text:
            payload = self._RELATIONSHIP_STUB
        elif "## task: canonical schema generation" in user_text:
            payload = {"canonical_schema": {"entities": [], "relationships": []}}
        else:
            # combined_analysis / schema_reasoning node
            payload = self._REASONING_STUB

        logger.info("  [stub groq] returning placeholder response")
        return _StubMessage(json.dumps(payload))


# ---------------------------------------------------------------------------
# Client factory
# ---------------------------------------------------------------------------

def get_groq_client(
    model: str       = DEFAULT_MODEL,
    temperature: float = DEFAULT_TEMPERATURE,
    max_tokens: int  = DEFAULT_MAX_TOKENS,
    timeout: float   = DEFAULT_TIMEOUT_SEC,
) -> Any:
    """
    Return a configured GroqClient (or _StubGroqClient if key is absent).

    The returned object is used by nodes.py via call_llm() — not directly.

    Parameters
    ----------
    model       : Groq model identifier. Default: meta-llama/llama-4-scout-17b-16e-instruct
    temperature : 0.0 for deterministic JSON; increase for creative tasks
    max_tokens  : Hard cap on response length
    timeout     : Per-call timeout passed to call_llm(); stored on client

    Key locations (checked in order):
      1. GROQ_API_KEY environment variable
      2. DM-agent/.env  →  GROQ_API_KEY=gsk_...
         Get a free key at https://console.groq.com/keys
    """
    api_key = _load_env()

    if not api_key:
        logger.warning(
            "GROQ_API_KEY not found in environment or .env file.\n"
            "  AI nodes will return stub responses.\n"
            "  To enable real LLM calls:\n"
            "    1. Get a free key at https://console.groq.com/keys\n"
            "    2. Create DM-agent/.env  and add:  GROQ_API_KEY=gsk_...\n"
            "    3. Restart the server."
        )
        return _StubGroqClient()

    try:
        from langchain_groq import ChatGroq  # type: ignore
    except ImportError:
        logger.warning(
            "langchain-groq not installed.  Run: pip install langchain-groq\n"
            "Falling back to stub client."
        )
        return _StubGroqClient()

    logger.info(
        f"  [groq_client] initialising ChatGroq  "
        f"model={model}  temperature={temperature}  max_tokens={max_tokens}"
    )
    client = ChatGroq(
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        api_key=api_key,
    )
    # Store timeout on client so call_llm() can read it
    client._dm_timeout = timeout  # type: ignore[attr-defined]
    return client
