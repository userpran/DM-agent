"""
ai_processing/nodes.py

LangGraph node functions for the AI processing workflow.

Each node:
  1. Reads relevant fields from AIProcessingState.
  2. Builds a context string from profiling / matching data.
  3. Calls the Groq LLM via the placeholder client.
  4. Parses the JSON response into typed dicts.
  5. Returns a state-patch dict (only the keys it writes).

Node sequence:  entity_extraction → relationship_mapping → schema_reasoning

Error handling
--------------
Nodes never raise — if an LLM call or JSON parse fails, they append to
state["errors"] and return safe empty/null defaults so the graph can
continue to the next node.

Groq placeholder
----------------
The module imports `groq_client` from ai_processing.groq_client.  That
module checks for the GROQ_API_KEY environment variable and returns either
a real langchain_groq.ChatGroq or a placeholder that logs and returns
canned stub responses.  No code outside groq_client.py needs to change
when the real key is added.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from pipeline.logger import get_logger
from ai_processing.state import (
    AIProcessingState,
    BusinessMeaning,
    CanonicalSchema,
    CanonicalSchemaAttribute,
    CanonicalSchemaEntity,
    InferredEntity,
    InferredRelationship,
    NodeError,
    NodeMetadata,
    ReasoningOutput,
)
from ai_processing.prompts import (
    SYSTEM_PROMPT,
    format_entity_extraction_prompt,
    format_relationship_mapping_prompt,
    format_schema_reasoning_prompt,
    format_combined_analysis_prompt,
    get_prompt,
)

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# LLM client accessor — module-level singleton (created once per process)
# ---------------------------------------------------------------------------

_LLM_CLIENT = None  # initialised lazily on first call


def _get_llm():
    """
    Return the configured LLM client (real ChatGroq or stub).
    Cached as a module-level singleton so .env is read and ChatGroq is
    constructed only once per process, not once per node invocation.
    All retry/timeout/key-loading logic lives in groq_client.py.
    """
    global _LLM_CLIENT
    if _LLM_CLIENT is None:
        from ai_processing.groq_client import get_groq_client
        _LLM_CLIENT = get_groq_client()
    return _LLM_CLIENT


# ---------------------------------------------------------------------------
# Context-building helpers
# ---------------------------------------------------------------------------

def _build_table_summaries(profiling_outputs: List[dict]) -> str:
    """
    Render profiling outputs into a compact, LLM-readable text block.
    One section per table.
    """
    if not profiling_outputs:
        return "No profiling data available."

    lines: List[str] = []
    for po in profiling_outputs:
        table = po.get("table_name", "unknown")
        summary = po.get("table_summary", {})
        profiles = po.get("column_profiles", [])

        lines.append(f"### Table: {table}")
        lines.append(f"  Rows: {summary.get('row_count', 'N/A')}  |  "
                     f"Columns: {summary.get('column_count', len(profiles))}  |  "
                     f"Schema-only: {summary.get('schema_only', False)}")
        lines.append(f"  PK candidates : {summary.get('pk_candidates', [])}")
        lines.append(f"  High-null cols: {summary.get('high_null_columns', [])}")
        lines.append(f"  Numeric cols  : {summary.get('numeric_columns', [])}")
        lines.append(f"  Text cols     : {summary.get('text_columns', [])}")
        lines.append(f"  Date cols     : {summary.get('date_columns', [])}")
        lines.append("  Column detail:")

        for cp in profiles:
            col = cp.get("column_name", "?")
            dtype = cp.get("inferred_data_type", "?")
            null_pct = cp.get("null_percentage", 0.0)
            is_pk = cp.get("possible_primary_key", False)
            samples = cp.get("sample_values", [])[:3]
            lines.append(
                f"    - {col:<30} type={dtype:<12} "
                f"null={null_pct:.1f}%  pk={is_pk}  samples={samples}"
            )
        lines.append("")

    return "\n".join(lines)


def _is_key_column(col_name: str, is_pk: bool, pk_candidates: List[str], table_name: str, mapping_metadata: Optional[List[dict]] = None) -> bool:
    """Check if a column is relevant to primary keys, foreign keys, or relationship joins."""
    col_lower = col_name.lower()
    if is_pk or col_name in pk_candidates:
        return True
    # Look for id/key endings and standalone id/key
    if col_lower == "id" or col_lower == "key" or col_lower.endswith("_id") or col_lower.endswith("_key") or col_lower.endswith("id") or col_lower.endswith("key"):
        return True
    if mapping_metadata:
        for mm in mapping_metadata:
            for j in mm.get("joins", []):
                ltable = j.get("left_table_real") or j.get("left_table")
                rtable = j.get("right_table_real") or j.get("right_table")
                lcol = j.get("left_column")
                rcol = j.get("right_column")
                if (ltable == table_name and lcol == col_name) or (rtable == table_name and rcol == col_name):
                    return True
            for entry in mm.get("column_lineage", []):
                src_tbl = entry.get("source_table_real") or entry.get("source_table")
                src_col = entry.get("source_column")
                tgt_col = entry.get("target_column")
                if (src_tbl == table_name and src_col == col_name) or tgt_col == col_name:
                    return True
    return False


def _build_compact_table_summaries(profiling_outputs: List[dict]) -> str:
    """
    Render profiling outputs into an extremely compact, LLM-readable text block.
    Omit null rates and sample values, showing only comma-separated column names/types
    to preserve metadata while drastically saving tokens.
    """
    if not profiling_outputs:
        return "No profiling data available."

    lines: List[str] = []
    for po in profiling_outputs:
        table = po.get("table_name", "unknown")
        summary = po.get("table_summary", {})
        profiles = po.get("column_profiles", [])

        lines.append(f"### Table: {table}")
        lines.append(f"  Rows: {summary.get('row_count', 'N/A')}  |  "
                     f"Columns: {summary.get('column_count', len(profiles))}  |  "
                     f"Schema-only: {summary.get('schema_only', False)}")
        lines.append(f"  PK candidates : {summary.get('pk_candidates', [])}")
        
        col_list = []
        for cp in profiles:
            col = cp.get("column_name", "?")
            dtype = cp.get("inferred_data_type", "?")
            col_list.append(f"{col} ({dtype})")
            
        lines.append(f"  Columns: {', '.join(col_list)}")
        lines.append("")

    return "\n".join(lines)


def _build_table_summaries_with_keys(profiling_outputs: List[dict], mapping_metadata: Optional[List[dict]] = None) -> str:
    """
    Render profiling outputs with full details only for key/join columns, and a compact
    list for other columns. This targets relationship mapping node context optimization.
    """
    if not profiling_outputs:
        return "No profiling data available."

    lines: List[str] = []
    for po in profiling_outputs:
        table = po.get("table_name", "unknown")
        summary = po.get("table_summary", {})
        profiles = po.get("column_profiles", [])
        pk_candidates = summary.get("pk_candidates", [])

        lines.append(f"### Table: {table}")
        lines.append(f"  Rows: {summary.get('row_count', 'N/A')}  |  "
                     f"Columns: {summary.get('column_count', len(profiles))}")
        lines.append(f"  PK candidates : {pk_candidates}")
        lines.append("  Key Column details:")

        normal_cols = []
        key_count = 0
        for cp in profiles:
            col = cp.get("column_name", "?")
            dtype = cp.get("inferred_data_type", "?")
            is_pk = cp.get("possible_primary_key", False)
            null_pct = cp.get("null_percentage", 0.0)
            samples = cp.get("sample_values", [])[:3]

            if _is_key_column(col, is_pk, pk_candidates, table, mapping_metadata):
                lines.append(
                    f"    - {col:<30} type={dtype:<12} "
                    f"null={null_pct:.1f}%  pk={is_pk}  samples={samples}"
                )
                key_count += 1
            else:
                normal_cols.append(f"{col} ({dtype})")
        
        if key_count == 0:
            lines.append("    (No explicit key columns found)")
            
        if normal_cols:
            lines.append(f"  Other Columns: {', '.join(normal_cols)}")
        lines.append("")

    return "\n".join(lines)


def _build_schema_match_summary(schema_matches: Optional[dict]) -> str:
    """Render schema match results into a compact LLM-readable text block."""
    if not schema_matches:
        return "No schema matching was performed."

    summary = schema_matches.get("summary", {})
    matches = schema_matches.get("table_entity_matches", [])
    suggestions = schema_matches.get("merge_suggestions", [])

    lines = [
        f"Tables matched across sources : {summary.get('tables_matched', 0)}",
        f"Columns matched               : {summary.get('columns_matched', 0)}",
        f"Merge suggestions             : {summary.get('merge_suggestions_count', 0)}",
        "",
        "Matched table clusters:",
    ]
    for m in matches:
        names = m.get("table_names", [])
        conf = m.get("confidence", 0.0)
        canonical = m.get("canonical_table_name", "?")
        lines.append(f"  [{canonical}]  confidence={conf:.2f}  sources={names}")

    if suggestions:
        lines.append("\nMerge suggestions (top 5):")
        for s in suggestions[:5]:
            lines.append(
                f"  {s.get('entity_type','?').upper()} '{s.get('canonical_name','?')}' "
                f"← {[x.get('original_name','?') for x in s.get('merged_from', [])]}  "
                f"conf={s.get('confidence', 0.0):.2f}"
            )

    return "\n".join(lines)


def _build_entities_summary(entities: List[InferredEntity]) -> str:
    """Render extracted entities list into a compact LLM-readable text block."""
    if not entities:
        return "No entities have been extracted yet."
    lines = []
    for e in entities:
        lines.append(
            f"  [{e.get('name','?')}]  "
            f"pk={e.get('primary_key')}  "
            f"tables={e.get('source_tables', [])}  "
            f"attrs={e.get('attributes', [])}  "
            f"conf={e.get('confidence', 0.0):.2f}"
        )
    return "\n".join(lines)


def _build_relationships_summary(relationships: List[InferredRelationship]) -> str:
    """Render relationships list into a compact LLM-readable text block."""
    if not relationships:
        return "No relationships have been identified yet."
    lines = []
    for r in relationships:
        lines.append(
            f"  {r.get('from_entity','?')} --[{r.get('type','?')}]--> "
            f"{r.get('to_entity','?')}  via={r.get('via_column','?')}  "
            f"conf={r.get('confidence', 0.0):.2f}"
        )
    return "\n".join(lines)


def _build_quality_signals(profiling_outputs: List[dict]) -> str:
    """Distil data quality flags from profiling outputs into a readable list."""
    signals: List[str] = []
    for po in profiling_outputs:
        table = po.get("table_name", "unknown")
        summary = po.get("table_summary", {})

        for col in summary.get("high_null_columns", []):
            signals.append(f"high_null_rate: {col} in {table}")
        for col in summary.get("empty_columns", []):
            signals.append(f"all_null_column: {col} in {table}")
        for col in summary.get("mixed_type_columns", []):
            signals.append(f"mixed_types: {col} in {table}")
        for col in summary.get("constant_columns", []):
            signals.append(f"constant_value: {col} in {table}")
        if not summary.get("pk_candidates"):
            signals.append(f"no_primary_key: {table}")

    return "\n".join(signals) if signals else "No significant quality issues detected."


def _build_mapping_lineage_summary(mapping_metadata: Optional[List[dict]]) -> str:
    """
    Render mapping query metadata (joins, column lineage, expressions) into a
    compact, LLM-readable text block.  Returns a default message when no
    mapping metadata is available.

    This is the primary source of confirmed FK / join evidence for the
    relationship_mapping_node and schema_reasoning_node.
    """
    if not mapping_metadata:
        return "No mapping query provided — infer relationships from column names."

    lines: List[str] = []
    for mm in mapping_metadata:
        fname = mm.get("filename", "mapping_query")
        lines.append(f"### Mapping File: {fname}")

        # ── JOIN conditions ───────────────────────────────────────────────
        joins = mm.get("joins", [])
        if joins:
            lines.append("  JOIN conditions (ground-truth FK relationships):")
            for j in joins:
                jtype  = j.get("join_type", "JOIN")
                ltable = j.get("left_table_real") or j.get("left_table", "?")
                rtable = j.get("right_table_real") or j.get("right_table", "?")
                cond   = j.get("join_condition", "?")
                lcol   = j.get("left_column", "?")
                rcol   = j.get("right_column", "?")
                lines.append(
                    f"    {jtype} JOIN  {ltable}.{lcol} = {rtable}.{rcol}  "
                    f"(condition: {cond})"
                )
        else:
            lines.append("  No JOIN conditions found.")

        # ── Column lineage ────────────────────────────────────────────────
        lineage = mm.get("column_lineage", [])
        if lineage:
            lines.append("  Column lineage (source -> target):")
            for entry in lineage:
                src_tbl = entry.get("source_table_real") or entry.get("source_table") or "?"
                src_col = entry.get("source_column") or "(expression)"
                tgt_col = entry.get("target_column", "?")
                expr    = entry.get("expression")
                if expr:
                    lines.append(f"    EXPR  {expr[:80]}  -> {tgt_col}")
                else:
                    lines.append(f"    {src_tbl}.{src_col}  ->  {tgt_col}")
        else:
            lines.append("  No column lineage found.")

        # ── Complex expressions ───────────────────────────────────────────
        expressions = mm.get("expressions", [])
        if expressions:
            lines.append("  Complex expressions (COALESCE / CASE / functions):")
            for ex in expressions:
                etype = ex.get("expression_type", "EXPR")
                alias = ex.get("alias", "?")
                cols  = ex.get("involved_columns", [])
                lines.append(f"    {etype}  alias={alias}  inputs={cols}")

        lines.append("")

    return "\n".join(lines)


def _call_llm(
    llm: Any,
    user_prompt: str,
    node_name: str,
    fallback_keys: Optional[List[str]] = None,
) -> dict:
    """
    Build Groq-compatible messages, then call the production call_llm()
    from groq_client which handles retry, timeout, and JSON parsing.

    Returns a parsed dict — never raises.
    """
    from ai_processing.groq_client import call_llm as _groq_call_llm
    try:
        from langchain_core.messages import HumanMessage, SystemMessage  # type: ignore
        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(content=user_prompt),
        ]
    except ImportError:
        # langchain_core absent — stub path, pass raw dicts
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user",   "content": user_prompt},
        ]

    # Calculate estimated tokens: 4 characters per token
    total_chars = len(SYSTEM_PROMPT) + len(user_prompt)
    estimated_tokens = total_chars // 4
    logger.info(
        f"=== [LLM Prompt Token Log] Node: {node_name} | "
        f"System chars: {len(SYSTEM_PROMPT)} | User chars: {len(user_prompt)} | "
        f"Total chars: {total_chars} | Est. Tokens: ~{estimated_tokens} ==="
    )

    timeout = getattr(llm, "_dm_timeout", 30)
    return _groq_call_llm(
        llm,
        messages,
        node_name=node_name,
        fallback_keys=fallback_keys or ["entities", "relationships", "business_meaning"],
        timeout=timeout,
    )


def _parse_json(raw: str, node_name: str) -> dict:
    """
    Thin shim kept for any code that still calls _parse_json directly.
    Delegates to the production parse_json_response() in groq_client.
    """
    from ai_processing.groq_client import parse_json_response
    return parse_json_response(raw, node_name)


def _append_error(state: AIProcessingState, node: str, message: str,
                  detail: Optional[str] = None) -> None:
    errors: List[NodeError] = list(state.get("errors", []))
    errors.append({"node": node, "message": message, "detail": detail})
    state["errors"] = errors


def _append_metadata(state: AIProcessingState, meta: NodeMetadata) -> None:
    md: List[NodeMetadata] = list(state.get("metadata", []))
    md.append(meta)
    state["metadata"] = md


# ---------------------------------------------------------------------------
# NODE 1 — Entity Extraction
# ---------------------------------------------------------------------------

def entity_extraction_node(state: AIProcessingState) -> dict:
    """
    LangGraph node — Stage 1.

    Reads  : profiling_outputs, schema_matches
    Writes : inferred_entities
    """
    NODE = "entity_extraction_node"
    logger.info(f"  [{NODE}] starting")
    t_start = time.time()

    profiling_outputs: List[dict] = state.get("profiling_outputs", [])
    schema_matches: Optional[dict] = state.get("schema_matches")

    if not profiling_outputs:
        msg = "No profiling_outputs in state — cannot extract entities"
        logger.warning(f"  [{NODE}] {msg}")
        _append_error(state, NODE, msg)
        return {"inferred_entities": [], "errors": state.get("errors", [])}

    # Build context strings
    table_ctx = _build_compact_table_summaries(profiling_outputs)
    match_ctx = _build_schema_match_summary(schema_matches)

    # Format prompt
    prompt = format_entity_extraction_prompt(
        table_summaries=table_ctx,
        schema_match_summary=match_ctx,
    )
    logger.info(f"  [{NODE}] prompt built  ({len(prompt)} chars)")

    # LLM call — returns parsed dict with retry + timeout (see groq_client.py)
    llm = _get_llm()
    entities: List[InferredEntity] = []
    parsed = _call_llm(
        llm, prompt, NODE,
        fallback_keys=["entities", "relationships", "business_meaning"],
    )
    raw_entities = parsed.get("entities", [])
    for raw_e in raw_entities:
        try:
            entities.append(
                InferredEntity(
                    name=str(raw_e.get("name", "Unknown")),
                    source_tables=list(raw_e.get("source_tables", [])),
                    primary_key=raw_e.get("primary_key"),
                    attributes=list(raw_e.get("attributes", [])),
                    confidence=float(raw_e.get("confidence", 0.5)),
                    notes=raw_e.get("notes"),
                )
            )
        except (TypeError, ValueError) as exc:
            logger.warning(f"  [{NODE}] skipping malformed entity entry: {exc}")

    if parsed.get("_parse_fallback"):
        _append_error(state, NODE, "malformed LLM response", parsed["_parse_fallback"])
    logger.info(f"  [{NODE}] extracted {len(entities)} entities")

    elapsed = round((time.time() - t_start) * 1000, 1)
    model_name = getattr(llm, "model", getattr(llm, "model_name", "unknown"))
    _append_metadata(
        state,
        NodeMetadata(node=NODE, elapsed_ms=elapsed, model=str(model_name)),
    )

    return {
        "inferred_entities": entities,
        "errors":            state.get("errors", []),
        "metadata":          state.get("metadata", []),
    }


# ---------------------------------------------------------------------------
# NODE 2 — Relationship Mapping
# ---------------------------------------------------------------------------

def relationship_mapping_node(state: AIProcessingState) -> dict:
    """
    LangGraph node — Stage 2.

    Reads  : inferred_entities, profiling_outputs, mapping_metadata
    Writes : inferred_relationships

    Uses confirmed JOIN conditions from mapping_metadata (when present)
    as ground-truth FK evidence.  Falls back to column-name pattern
    matching when no mapping query was supplied.
    """
    NODE = "relationship_mapping_node"
    logger.info(f"  [{NODE}] starting")
    t_start = time.time()

    entities: List[InferredEntity] = state.get("inferred_entities", [])
    profiling_outputs: List[dict] = state.get("profiling_outputs", [])
    mapping_metadata: Optional[List[dict]] = state.get("mapping_metadata")

    if not entities:
        msg = "No inferred_entities in state — skipping relationship mapping"
        logger.warning(f"  [{NODE}] {msg}")
        _append_error(state, NODE, msg)
        return {"inferred_relationships": [], "errors": state.get("errors", [])}

    # Build context strings
    entity_ctx   = _build_entities_summary(entities)
    column_ctx   = _build_table_summaries_with_keys(profiling_outputs, mapping_metadata)
    lineage_ctx  = _build_mapping_lineage_summary(mapping_metadata)

    if mapping_metadata:
        logger.info(
            f"  [{NODE}] mapping_metadata available: "
            f"{len(mapping_metadata)} file(s)  "
            f"joins={sum(len(m.get('joins', [])) for m in mapping_metadata)}"
        )

    # Format prompt
    prompt = format_relationship_mapping_prompt(
        entities_summary=entity_ctx,
        column_details=column_ctx,
        join_lineage_context=lineage_ctx,
    )
    logger.info(f"  [{NODE}] prompt built  ({len(prompt)} chars)")

    # LLM call
    llm = _get_llm()
    relationships: List[InferredRelationship] = []
    parsed = _call_llm(
        llm, prompt, NODE,
        fallback_keys=["relationships", "business_meaning"],
    )
    raw_rels = parsed.get("relationships", [])
    for raw_r in raw_rels:
        try:
            relationships.append(
                InferredRelationship(
                    type=str(raw_r.get("type", "one_to_many")),
                    from_entity=str(raw_r.get("from_entity", "?")),
                    to_entity=str(raw_r.get("to_entity", "?")),
                    via_column=str(raw_r.get("via_column", "?")),
                    confidence=float(raw_r.get("confidence", 0.5)),
                    notes=raw_r.get("notes"),
                )
            )
        except (TypeError, ValueError) as exc:
            logger.warning(f"  [{NODE}] skipping malformed relationship entry: {exc}")

    if parsed.get("_parse_fallback"):
        _append_error(state, NODE, "malformed LLM response", parsed["_parse_fallback"])
    logger.info(f"  [{NODE}] found {len(relationships)} relationships")

    elapsed = round((time.time() - t_start) * 1000, 1)
    model_name = getattr(llm, "model", getattr(llm, "model_name", "unknown"))
    _append_metadata(
        state,
        NodeMetadata(node=NODE, elapsed_ms=elapsed, model=str(model_name)),
    )

    return {
        "inferred_relationships": relationships,
        "errors":                 state.get("errors", []),
        "metadata":               state.get("metadata", []),
    }


# ---------------------------------------------------------------------------
# NODE 3 — Schema Reasoning
# ---------------------------------------------------------------------------

def schema_reasoning_node(state: AIProcessingState) -> dict:
    """
    LangGraph node -- Stage 3.

    Uses the combined_analysis_prompt to produce all three API sections
    in a single LLM call:
      - entities       (refined from Stage 1 + 2 context)
      - relationships  (refined from Stage 2 context)
      - business_meaning  (domain label, summary, quality flags, recommendations)

    Reads  : inferred_entities, inferred_relationships, profiling_outputs,
             schema_matches, mapping_metadata
    Writes : reasoning_output, business_meaning

    Key fix (Issue 2): prior entity and relationship outputs from Nodes 1 and 2
    are now explicitly passed into the prompt so Node 3 can refine them rather
    than starting from scratch.
    """
    NODE = "schema_reasoning_node"
    logger.info(f"  [{NODE}] starting")
    t_start = time.time()

    entities: List[InferredEntity] = state.get("inferred_entities", [])
    relationships: List[InferredRelationship] = state.get("inferred_relationships", [])
    profiling_outputs: List[dict] = state.get("profiling_outputs", [])
    schema_matches: Optional[dict] = state.get("schema_matches")
    mapping_metadata: Optional[List[dict]] = state.get("mapping_metadata")

    # Build context strings
    table_ctx    = _build_compact_table_summaries(profiling_outputs)
    match_ctx    = _build_schema_match_summary(schema_matches)
    quality_ctx  = _build_quality_signals(profiling_outputs)
    lineage_ctx  = _build_mapping_lineage_summary(mapping_metadata)

    # Pass prior node outputs as explicit context so Node 3 can refine them
    prior_entities_ctx = (
        _build_entities_summary(entities)
        if entities
        else "No prior entity analysis available."
    )
    prior_rels_ctx = (
        _build_relationships_summary(relationships)
        if relationships
        else "No prior relationship analysis available."
    )

    # Use the unified combined_analysis_prompt for a richer single-call output
    prompt = format_combined_analysis_prompt(
        table_summaries=table_ctx,
        schema_match_summary=match_ctx,
        quality_signals=quality_ctx,
        join_lineage_context=lineage_ctx,
        prior_entities_summary=prior_entities_ctx,
        prior_relationships_summary=prior_rels_ctx,
    )
    logger.info(f"  [{NODE}] prompt built  ({len(prompt)} chars)")

    llm = _get_llm()
    reasoning: Optional[ReasoningOutput] = None
    business_meaning: Optional[BusinessMeaning] = None

    parsed = _call_llm(
        llm, prompt, NODE,
        fallback_keys=["entities", "relationships", "business_meaning"],
    )

    if parsed and not parsed.get("_parse_fallback"):
        # Extract business_meaning (unified API contract)
        bm_raw = parsed.get("business_meaning") or {}
        if bm_raw:
            try:
                business_meaning = BusinessMeaning(
                    domain=str(bm_raw.get("domain", "")),
                    summary=str(bm_raw.get("summary", "")),
                    entity_count=int(bm_raw.get("entity_count", len(entities))),
                    relationship_count=int(bm_raw.get("relationship_count", len(relationships))),
                    schema_readiness=str(bm_raw.get("schema_readiness", "raw")),
                    data_quality_flags=list(bm_raw.get("data_quality_flags", [])),
                    recommendations=list(bm_raw.get("recommendations", [])),
                    confidence=float(bm_raw.get("confidence", 0.5)),
                )
            except (TypeError, ValueError) as exc:
                logger.warning(f"  [{NODE}] business_meaning coercion failed: {exc}")

        # Backfill reasoning_output for backwards compatibility
        try:
            reasoning = ReasoningOutput(
                domain_summary=bm_raw.get("summary", "") if bm_raw else "",
                entity_count=int(bm_raw.get("entity_count", len(entities))) if bm_raw else len(entities),
                relationship_count=int(bm_raw.get("relationship_count", len(relationships))) if bm_raw else len(relationships),
                data_quality_flags=list(bm_raw.get("data_quality_flags", [])) if bm_raw else [],
                recommendations=list(bm_raw.get("recommendations", [])) if bm_raw else [],
                schema_readiness=str(bm_raw.get("schema_readiness", "raw")) if bm_raw else "raw",
                notes=None,
            )
        except (TypeError, ValueError) as exc:
            logger.warning(f"  [{NODE}] reasoning_output coercion failed: {exc}")

        logger.info(
            f"  [{NODE}] reasoning complete  "
            f"domain={business_meaning.get('domain') if business_meaning else '?'}  "
            f"readiness={reasoning.get('schema_readiness') if reasoning else '?'}  "
            f"flags={len(reasoning.get('data_quality_flags', [])) if reasoning else 0}  "
            f"recs={len(reasoning.get('recommendations', [])) if reasoning else 0}"
        )
    else:
        reason = parsed.get("_parse_fallback", "empty_response")
        logger.warning(f"  [{NODE}] malformed/empty response (reason={reason}) -- reasoning_output null")
        _append_error(state, NODE, "malformed LLM response", reason)

    elapsed = round((time.time() - t_start) * 1000, 1)
    model_name = getattr(getattr(llm, "model_name", None) or llm, "model", "unknown")
    _append_metadata(
        state,
        NodeMetadata(node=NODE, elapsed_ms=elapsed, model=str(model_name)),
    )

    return {
        "reasoning_output": reasoning,
        "business_meaning": business_meaning,
        "errors":           state.get("errors", []),
        "metadata":         state.get("metadata", []),
    }


# ---------------------------------------------------------------------------
# NODE 4 -- Canonical Schema Generation
# ---------------------------------------------------------------------------

def canonical_schema_node(state: AIProcessingState) -> dict:
    """
    LangGraph node -- Stage 4.

    Takes the entities and relationships produced by Stages 1-3 and generates
    a normalised, source-agnostic canonical schema blueprint.  This is the
    artefact the future SQL-generation layer will consume.

    Reads  : inferred_entities, inferred_relationships, profiling_outputs
    Writes : canonical_schema
    """
    NODE = "canonical_schema_node"
    logger.info(f"  [{NODE}] starting")
    t_start = time.time()

    entities: List[InferredEntity] = state.get("inferred_entities", [])
    relationships: List[InferredRelationship] = state.get("inferred_relationships", [])
    profiling_outputs: List[dict] = state.get("profiling_outputs", [])

    if not entities:
        msg = "No inferred_entities in state -- skipping canonical schema generation"
        logger.warning(f"  [{NODE}] {msg}")
        _append_error(state, NODE, msg)
        return {"canonical_schema": None, "errors": state.get("errors", [])}

    # Build context strings
    entity_ctx   = _build_entities_summary(entities)
    rel_ctx      = _build_relationships_summary(relationships)
    quality_ctx  = _build_quality_signals(profiling_outputs)

    # Render via the canonical_schema PromptTemplate
    tmpl = get_prompt("canonical_schema")
    prompt = tmpl.render(
        entities_summary=entity_ctx,
        relationships_summary=rel_ctx,
        quality_signals=quality_ctx,
    )
    logger.info(f"  [{NODE}] prompt built  ({len(prompt)} chars)")

    llm = _get_llm()
    canonical_schema: Optional[CanonicalSchema] = None

    parsed = _call_llm(
        llm, prompt, NODE,
        fallback_keys=["canonical_schema", "entities", "relationships"],
    )

    if parsed.get("_parse_fallback"):
        logger.warning(f"  [{NODE}] malformed LLM response (reason={parsed['_parse_fallback']})")
        _append_error(state, NODE, "malformed LLM response", parsed["_parse_fallback"])
    else:
        raw_cs = parsed.get("canonical_schema") or {}
        if raw_cs:
            try:
                # Coerce entities list
                canon_entities: List[CanonicalSchemaEntity] = []
                for re in raw_cs.get("entities", []):
                    attrs: List[CanonicalSchemaAttribute] = [
                        CanonicalSchemaAttribute(
                            name=str(a.get("name", "?")),
                            canonical_type=str(a.get("canonical_type", "text")),
                            nullable=bool(a.get("nullable", True)),
                            is_foreign_key=bool(a.get("is_foreign_key", False)),
                            references=a.get("references"),
                        )
                        for a in re.get("attributes", [])
                    ]
                    canon_entities.append(
                        CanonicalSchemaEntity(
                            canonical_name=str(re.get("canonical_name", "?")),
                            source_tables=list(re.get("source_tables", [])),
                            primary_key=str(re.get("primary_key", "surrogate")),
                            attributes=attrs,
                            normalisation_actions=list(re.get("normalisation_actions", [])),
                            notes=re.get("notes"),
                        )
                    )

                canonical_schema = CanonicalSchema(
                    entities=canon_entities,
                    relationships=list(raw_cs.get("relationships", [])),
                )
                logger.info(
                    f"  [{NODE}] canonical schema ready  "
                    f"entities={len(canon_entities)}  "
                    f"relationships={len(canonical_schema.get('relationships', []))}"
                )
            except (TypeError, ValueError) as exc:
                logger.warning(f"  [{NODE}] canonical_schema coercion failed: {exc}")
                _append_error(state, NODE, "canonical_schema coercion failed", str(exc))
        else:
            logger.warning(f"  [{NODE}] empty canonical_schema in LLM response")

    elapsed = round((time.time() - t_start) * 1000, 1)
    model_name = getattr(getattr(llm, "model_name", None) or llm, "model", "unknown")
    _append_metadata(
        state,
        NodeMetadata(node=NODE, elapsed_ms=elapsed, model=str(model_name)),
    )

    return {
        "canonical_schema": canonical_schema,
        "errors":           state.get("errors", []),
        "metadata":         state.get("metadata", []),
    }
