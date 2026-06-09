"""
pipeline/workflow_tracer.py

Lightweight execution tracer for the full DM-Agent workflow.

Records per-stage timing, input/output sizes, status, and errors
as a structured trace that is saved alongside AI results.

Usage
-----
    tracer = WorkflowTracer(run_id="abc123")
    with tracer.stage("parse"):
        result = parse_csv(...)
    trace = tracer.build()   # returns a dict, JSON-serialisable
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Generator, List, Optional


# ---------------------------------------------------------------------------
# StageTrace — one entry per pipeline stage
# ---------------------------------------------------------------------------

class StageTrace:
    """Mutable record for one pipeline stage."""

    def __init__(self, name: str) -> None:
        self.name: str = name
        self.status: str = "pending"        # pending | running | success | error | skipped
        self.started_at: str = ""
        self.ended_at: str = ""
        self.elapsed_ms: float = 0.0
        self.input_summary: Dict[str, Any] = {}
        self.output_summary: Dict[str, Any] = {}
        self.error: Optional[str] = None
        self.notes: List[str] = []
        self._t0: float = 0.0

    # ------------------------------------------------------------------ start
    def start(self) -> None:
        self.status = "running"
        self._t0 = time.time()
        self.started_at = datetime.now(timezone.utc).isoformat()

    # ------------------------------------------------------------------ end
    def end(self, status: str = "success", error: Optional[str] = None) -> None:
        self.status = status
        self.error = error
        self.ended_at = datetime.now(timezone.utc).isoformat()
        self.elapsed_ms = round((time.time() - self._t0) * 1000, 1)

    # ------------------------------------------------------------------ to_dict
    def to_dict(self) -> dict:
        return {
            "stage":          self.name,
            "status":         self.status,
            "started_at":     self.started_at,
            "ended_at":       self.ended_at,
            "elapsed_ms":     self.elapsed_ms,
            "input_summary":  self.input_summary,
            "output_summary": self.output_summary,
            "error":          self.error,
            "notes":          self.notes,
        }


# ---------------------------------------------------------------------------
# WorkflowTracer — collects all stages for one run
# ---------------------------------------------------------------------------

class WorkflowTracer:
    """
    Collects execution traces across all pipeline stages for a single run.

    Thread-safety: one tracer per request — not shared across threads.
    """

    def __init__(self, run_id: Optional[str] = None, source_files: Optional[List[str]] = None) -> None:
        self.run_id: str = run_id or str(uuid.uuid4())[:8]
        self.source_files: List[str] = source_files or []
        self.started_at: str = datetime.now(timezone.utc).isoformat()
        self.ended_at: str = ""
        self.total_elapsed_ms: float = 0.0
        self._stages: List[StageTrace] = []
        self._current: Optional[StageTrace] = None
        self._t0: float = time.time()

    # ---------------------------------------------------------------- stage context manager
    @contextmanager
    def stage(
        self,
        name: str,
        input_summary: Optional[Dict[str, Any]] = None,
    ) -> Generator[StageTrace, None, None]:
        """
        Context manager that records timing and status for one stage.

        Usage::
            with tracer.stage("parse", input_summary={"filename": "foo.csv"}) as s:
                result = parse_csv(...)
                s.output_summary = {"rows": result["row_count"]}

        If an exception escapes the block, the stage is marked 'error'
        and the exception is re-raised.
        """
        st = StageTrace(name)
        st.input_summary = input_summary or {}
        self._stages.append(st)
        self._current = st
        st.start()
        try:
            yield st
            if st.status == "running":   # not explicitly ended inside block
                st.end("success")
        except Exception as exc:
            st.end("error", error=str(exc))
            raise
        finally:
            self._current = None

    # ---------------------------------------------------------------- skip
    def skip(self, name: str, reason: str = "") -> StageTrace:
        """Record a stage that was skipped (e.g. schema matching with 1 file)."""
        st = StageTrace(name)
        st.status = "skipped"
        if reason:
            st.notes.append(reason)
        self._stages.append(st)
        return st

    # ---------------------------------------------------------------- note
    def note(self, text: str) -> None:
        """Append a free-text note to the most recent stage."""
        if self._stages:
            self._stages[-1].notes.append(text)

    # ---------------------------------------------------------------- build
    def build(self, overall_status: str = "success") -> dict:
        """Return the complete trace as a JSON-serialisable dict."""
        self.ended_at = datetime.now(timezone.utc).isoformat()
        self.total_elapsed_ms = round((time.time() - self._t0) * 1000, 1)
        return {
            "run_id":            self.run_id,
            "source_files":      self.source_files,
            "overall_status":    overall_status,
            "started_at":        self.started_at,
            "ended_at":          self.ended_at,
            "total_elapsed_ms":  self.total_elapsed_ms,
            "stages":            [s.to_dict() for s in self._stages],
            "stage_count":       len(self._stages),
            "errors":            [
                s.to_dict() for s in self._stages if s.status == "error"
            ],
        }

    # ---------------------------------------------------------------- graph_flow
    @staticmethod
    def graph_flow() -> str:
        """
        Return a human-readable ASCII diagram of the full workflow graph.
        Used for documentation and /workflow/flow API endpoint.
        """
        return (
            "DM-Agent Full Workflow\n"
            "======================\n"
            "\n"
            "  [INPUT]  CSV / DDL / SQL files\n"
            "      |\n"
            "      v\n"
            "  [STAGE 1] PARSE\n"
            "      |  csv_parser  or  ddl_parser\n"
            "      |  Output: column names, types, sample rows\n"
            "      |\n"
            "      v\n"
            "  [STAGE 2] PROFILE\n"
            "      |  profiling.profiler.profile_table()\n"
            "      |  Output: null rates, PK candidates, type distributions\n"
            "      |  Saved : output/profiles/profile_<table>.json\n"
            "      |\n"
            "      v\n"
            "  [STAGE 3] SCHEMA MATCH  (only when >= 2 sources)\n"
            "      |  schema_matching.matcher.match_schemas()\n"
            "      |  Output: fuzzy table/column matches, merge suggestions\n"
            "      |  Skipped: when only 1 file/table is provided\n"
            "      |\n"
            "      v\n"
            "  [STAGE 4] AI PROCESSING  [LangGraph StateGraph]\n"
            "      |\n"
            "      |   [START]\n"
            "      |      |\n"
            "      |      v\n"
            "      |   entity_extraction_node\n"
            "      |      |  Prompt: entity_extraction v1.1\n"
            "      |      |  LLM: llama-3.1-8b-instant (Groq)\n"
            "      |      |  Output: inferred_entities []\n"
            "      |      |\n"
            "      |      v\n"
            "      |   relationship_mapping_node\n"
            "      |      |  Prompt: relationship_reasoning v1.1\n"
            "      |      |  Output: inferred_relationships []\n"
            "      |      |\n"
            "      |      v\n"
            "      |   schema_reasoning_node\n"
            "      |      |  Prompt: combined_analysis v1.1\n"
            "      |      |  Output: business_meaning {}\n"
            "      |      |\n"
            "      |      v\n"
            "      |   canonical_schema_node\n"
            "      |      |  Prompt: canonical_schema_generation v1.0\n"
            "      |      |  Output: canonical_schema {}\n"
            "      |      |\n"
            "      |   [END]\n"
            "      |\n"
            "      v\n"
            "  [OUTPUT]  output/ai_results/ai_<run_id>_<timestamp>.json\n"
            "            {\n"
            "              'entities':        [...],\n"
            "              'relationships':   [...],\n"
            "              'business_meaning': {...},\n"
            "              'canonical_schema': {...}\n"
            "            }\n"
        )
