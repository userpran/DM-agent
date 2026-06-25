"""
ai_processing/graph.py

Assembles and compiles the LangGraph StateGraph for AI schema processing.

Graph topology (sequential)
---------------------------

    [START]
       │
       ▼
  entity_extraction_node       ← Stage 1: identify domain entities
       │
       ▼
  relationship_mapping_node    ← Stage 2: map FK/association relationships
                                          (uses confirmed JOIN conditions
                                           from mapping_metadata when present)
       │
       ▼
  schema_reasoning_node        ← Stage 3: quality assessment + recommendations
                                          (refines Stage 1+2 outputs via
                                           prior_entities/relationships context)
       │
       ▼
  canonical_schema_node        ← Stage 4: normalised, source-agnostic schema blueprint
       │
       ▼
    [END]

Public API
----------
  build_graph()  → CompiledGraph   (call once; graph is reusable)
  run_ai_pipeline(profiling_outputs, schema_matches, parsed_schemas) → dict

The graph is compiled lazily on first import via the module-level singleton
`AI_GRAPH` to avoid repeated compilation overhead.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from langgraph.graph import StateGraph, START, END  # type: ignore

from pipeline.logger import get_logger
from ai_processing.state import AIProcessingState
from ai_processing.nodes import (
    entity_extraction_node,
    relationship_mapping_node,
    schema_reasoning_node,
    canonical_schema_node,
)

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Graph builder
# ---------------------------------------------------------------------------

def build_graph() -> Any:
    """
    Construct and compile the AI processing StateGraph.

    Returns a compiled LangGraph graph that can be invoked with:
        graph.invoke(initial_state)

    Node order:
      entity_extraction -> relationship_mapping -> schema_reasoning
                        -> canonical_schema
    """
    logger.info("  [graph] building AI processing StateGraph")

    builder: StateGraph = StateGraph(AIProcessingState)

    # -- Register nodes -----------------------------------------------------
    builder.add_node("entity_extraction",    entity_extraction_node)
    builder.add_node("relationship_mapping", relationship_mapping_node)
    builder.add_node("schema_reasoning",     schema_reasoning_node)
    builder.add_node("canonical_schema",     canonical_schema_node)

    # -- Connect edges (sequential) -----------------------------------------
    builder.add_edge(START,                  "entity_extraction")
    builder.add_edge("entity_extraction",    "relationship_mapping")
    builder.add_edge("relationship_mapping", "schema_reasoning")
    builder.add_edge("schema_reasoning",     "canonical_schema")
    builder.add_edge("canonical_schema",     END)

    compiled = builder.compile()
    logger.info("  [graph] graph compiled successfully")
    return compiled


# ---------------------------------------------------------------------------
# Module-level singleton  (compiled once, reused across requests)
# ---------------------------------------------------------------------------

try:
    AI_GRAPH = build_graph()
except Exception as _exc:  # pragma: no cover
    logger.error(f"  [graph] failed to compile graph: {_exc}")
    AI_GRAPH = None


# ---------------------------------------------------------------------------
# High-level pipeline runner
# ---------------------------------------------------------------------------

def run_ai_pipeline(
    profiling_outputs: List[dict],
    schema_matches: Optional[dict] = None,
    parsed_schemas: Optional[List[dict]] = None,
) -> dict:
    """
    Entry point for the AI processing layer.

    Accepts the same data shapes produced by the upstream pipeline:
      - profiling_outputs : list of ProfilingResult.model_dump() dicts
      - schema_matches    : SchemaMatchingResult.model_dump() or None
      - parsed_schemas    : list of raw parser output dicts (optional)

    Returns a dict suitable for JSON serialisation:
      {
        "status":                 "success" | "error",
        "stages_completed":       [...],
        "inferred_entities":      [...],
        "inferred_relationships": [...],
        "reasoning_output":       {...} | null,
        "errors":                 [...],
        "metadata":               [...],
      }
    """
    if AI_GRAPH is None:
        return {
            "status":                 "error",
            "stages_completed":       [],
            "inferred_entities":      [],
            "inferred_relationships": [],
            "reasoning_output":       None,
            "errors": [
                {"node": "graph", "message": "LangGraph graph failed to compile",
                 "detail": "Check that langgraph is installed: pip install langgraph"}
            ],
            "metadata": [],
        }

    # ── Extract mapping_metadata from parsed_schemas ────────────────────────
    # Mapping query files land in parsed_schemas with source_type = "mapping_query".
    # Pull them out into their own list so AI nodes can access join/lineage data
    # directly from state rather than digging through parsed_schemas.
    extracted_mapping_metadata: List[dict] = [
        s for s in (parsed_schemas or [])
        if s.get("source_type") == "mapping_query"
    ]

    # ── Build initial state ─────────────────────────────────────────────────
    initial_state: AIProcessingState = {
        "parsed_schemas":    parsed_schemas or [],
        "profiling_outputs": profiling_outputs,
        "schema_matches":    schema_matches,
        # Mapping metadata — populated from parsed_schemas above
        "mapping_metadata":  extracted_mapping_metadata if extracted_mapping_metadata else None,
        # Outputs -- start empty; each node fills its section
        "inferred_entities":       [],
        "inferred_relationships":  [],
        "reasoning_output":        None,
        "canonical_schema":        None,
        "business_meaning":        None,
        # Housekeeping
        "errors":   [],
        "metadata": [],
    }

    logger.info("AI PIPELINE START")
    logger.info(
        f"  Input: {len(profiling_outputs)} profiling output(s), "
        f"schema_matches={'yes' if schema_matches else 'no'}  "
        f"mapping_metadata={len(extracted_mapping_metadata)} file(s)"
    )

    # ── Invoke graph ────────────────────────────────────────────────────────
    try:
        final_state: AIProcessingState = AI_GRAPH.invoke(initial_state)
    except Exception as exc:
        logger.error(f"  [graph] invoke failed: {exc}")
        return {
            "status":                 "error",
            "stages_completed":       [],
            "inferred_entities":      [],
            "inferred_relationships": [],
            "reasoning_output":       None,
            "errors": [{"node": "graph", "message": str(exc), "detail": None}],
            "metadata": [],
        }

    # ── Determine success / partial / error status ──────────────────────────
    errors = final_state.get("errors", [])
    entities = final_state.get("inferred_entities", [])
    relationships = final_state.get("inferred_relationships", [])
    reasoning = final_state.get("reasoning_output")
    business_meaning = final_state.get("business_meaning")
    canonical_schema = final_state.get("canonical_schema")
    metadata = final_state.get("metadata", [])

    stages_completed = [m["node"] for m in metadata if "node" in m]

    if not errors:
        status = "success"
    elif entities or relationships or reasoning:
        status = "partial"
    else:
        status = "error"

    total_ms = sum(m.get("elapsed_ms", 0) for m in metadata)
    logger.info(
        f"AI PIPELINE DONE  status={status}  "
        f"entities={len(entities)}  relationships={len(relationships)}  "
        f"total={total_ms:.1f}ms"
    )

    return {
        "status":                 status,
        "stages_completed":       stages_completed,
        # Per-node AI outputs
        "inferred_entities":      entities,
        "inferred_relationships": relationships,
        "reasoning_output":       reasoning,
        "canonical_schema":       canonical_schema,
        # Unified API contract: {entities, relationships, business_meaning}
        "entities":               entities,
        "relationships":          relationships,
        "business_meaning":       business_meaning,
        # Housekeeping
        "errors":                 errors,
        "metadata":               metadata,
    }
