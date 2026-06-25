"""
ai_processing/state.py

TypedDict that flows through every LangGraph node.

Fields are cumulative — each node reads what it needs and adds its own
output without overwriting upstream data.

Data origins
------------
  parsed_schemas     ←  ingestion_parsing  (csv_parser / ddl_parser output)
  profiling_outputs  ←  profiling.profiler  (ProfilingResult.model_dump() per table)
  schema_matches     ←  schema_matching.matcher  (SchemaMatchingResult.model_dump())

  inferred_entities       ←  entity_extraction_node  (filled by Stage 1 LLM call)
  inferred_relationships  ←  relationship_mapping_node  (filled by Stage 2 LLM call)
  reasoning_output        ←  schema_reasoning_node  (filled by Stage 3 LLM call)

  errors   ←  any node that catches an exception appends here
  metadata ←  node timing, model used, token counts, etc.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from typing_extensions import TypedDict


# ---------------------------------------------------------------------------
# Sub-structures (plain dicts — keep state JSON-serialisable at all times)
# ---------------------------------------------------------------------------

class ParsedSchema(TypedDict, total=False):
    """
    One entry per uploaded file.  Mirrors the direct output of csv_parser /
    ddl_parser before profiling runs.
    """
    source_type: str          # "csv" | "ddl"
    filename:    str
    table_count: int          # DDL: N tables; CSV: always 1
    tables:      List[dict]   # DDL tables list  OR  CSV columns list


class ProfilingOutput(TypedDict, total=False):
    """
    One entry per profiled table.  Mirrors ProfilingResult.model_dump().
    """
    table_name:      str
    column_profiles: List[dict]   # List[ColumnProfile.model_dump()]
    table_summary:   dict         # TableSummary.model_dump()
    schema_only:     bool         # True when profiled from DDL with no row data


class SchemaMatch(TypedDict, total=False):
    """
    Mirrors SchemaMatchingResult.model_dump() produced by schema_matching.matcher.
    """
    source_count:         int
    table_entity_matches: List[dict]
    unmatched_tables:     List[dict]
    unmatched_columns:    List[dict]
    merge_suggestions:    List[dict]
    summary:              dict


class InferredEntity(TypedDict, total=False):
    """
    One domain entity identified by entity_extraction_node.
    Example: { "name": "Customer", "source_tables": ["customers", "cust"],
               "primary_key": "customer_id", "confidence": 0.91 }
    """
    name:          str
    source_tables: List[str]        # table names that represent this entity
    primary_key:   Optional[str]    # best PK candidate identified
    attributes:    List[str]        # list of column names that belong here
    confidence:    float            # 0.0–1.0 LLM self-assessment
    notes:         Optional[str]    # free-text reasoning from LLM


class InferredRelationship(TypedDict, total=False):
    """
    One relationship identified by relationship_mapping_node.
    Example: { "type": "one_to_many", "from_entity": "Customer",
               "to_entity": "Order", "via_column": "customer_id" }
    """
    type:          str              # "one_to_one" | "one_to_many" | "many_to_many"
    from_entity:   str              # entity name (matches InferredEntity.name)
    to_entity:     str
    via_column:    str              # join key column name
    confidence:    float
    notes:         Optional[str]


class ReasoningOutput(TypedDict, total=False):
    """
    High-level schema reasoning produced by schema_reasoning_node.
    Describes the overall model, quality flags, and recommendations.
    """
    domain_summary:      str        # paragraph describing what this data represents
    entity_count:        int
    relationship_count:  int
    data_quality_flags:  List[str]  # e.g. ["high_null: email", "no_pk: logs"]
    recommendations:     List[str]  # e.g. ["normalise customers table", "add FK constraint"]
    schema_readiness:    str        # "raw" | "partially_clean" | "ready_for_modelling"
    notes:               Optional[str]


class CanonicalSchemaAttribute(TypedDict, total=False):
    """
    One column in the canonical (normalised, source-agnostic) schema.
    Produced by canonical_schema_node using canonical_schema_prompt.
    """
    name:             str    # normalised column name
    canonical_type:   str    # from the fixed vocab: integer|bigint|float|decimal|
                             # text|varchar|boolean|date|datetime|uuid|json|binary
    nullable:         bool
    is_foreign_key:   bool
    references:       Optional[str]   # "EntityName.column" or null


class CanonicalSchemaEntity(TypedDict, total=False):
    """
    One normalised entity in the canonical schema.
    May be the product of merging multiple source tables.
    """
    canonical_name:          str
    source_tables:           List[str]
    primary_key:             str              # column name or "surrogate"
    attributes:              List[CanonicalSchemaAttribute]
    normalisation_actions:   List[str]        # e.g. "merged customers + cust"
    notes:                   Optional[str]


class CanonicalSchema(TypedDict, total=False):
    """
    The full normalised target schema produced by canonical_schema_node.
    Consumed by the SQL-generation layer (future).
    """
    entities:      List[CanonicalSchemaEntity]
    relationships: List[dict]   # same shape as InferredRelationship


class BusinessMeaning(TypedDict, total=False):
    """
    Semantic interpretation of the dataset produced by the combined analysis
    prompt.  This is the top-level "business_meaning" key the API surfaces.
    """
    domain:              str        # e.g. "E-Commerce Order Management"
    summary:             str        # 2-4 sentence description
    entity_count:        int
    relationship_count:  int
    schema_readiness:    str        # "raw" | "partially_clean" | "ready_for_modelling"
    data_quality_flags:  List[str]
    recommendations:     List[str]
    confidence:          float      # 0.0-1.0 overall confidence in the analysis


class NodeError(TypedDict):
    """Structured error appended by any node that catches an exception."""
    node:    str
    message: str
    detail:  Optional[str]


class NodeMetadata(TypedDict, total=False):
    """Lightweight execution metadata appended by each node."""
    node:         str
    elapsed_ms:   float
    model:        str           # e.g. "llama-3.3-70b-versatile"
    prompt_tokens:  Optional[int]
    output_tokens:  Optional[int]


# ---------------------------------------------------------------------------
# Main graph state — every key is Optional so nodes can run independently
# ---------------------------------------------------------------------------

class AIProcessingState(TypedDict, total=False):
    """
    Shared mutable state that flows through the LangGraph graph.

    Upstream pipeline data (read-only for AI nodes)
    ------------------------------------------------
    parsed_schemas     : raw parser output for every uploaded file
    profiling_outputs  : per-table profiling statistics
    schema_matches     : fuzzy-match results across tables/files
    mapping_metadata   : column lineage + join graph + expressions from
                         mapping query files (SELECT/JOIN SQL).  Each entry
                         is one mapping file's enriched parse output.

    AI node outputs (written sequentially by each node)
    ---------------------------------------------------
    inferred_entities       : domain entities extracted by the LLM
    inferred_relationships  : relationships between entities
    reasoning_output        : top-level schema reasoning & recommendations
    canonical_schema        : normalised, source-agnostic target schema
    business_meaning        : unified domain interpretation (API top-level)

    Housekeeping
    ------------
    errors   : list of NodeError — accumulated, never cleared
    metadata : list of NodeMetadata — one entry per node execution
    """

    # ── Upstream pipeline data ──────────────────────────────────────────────
    parsed_schemas:    List[ParsedSchema]
    profiling_outputs: List[ProfilingOutput]
    schema_matches:    Optional[SchemaMatch]

    # ── Mapping query metadata (from mapping_query_parser) ──────────────────
    # Each entry corresponds to one mapping SQL file and contains:
    #   filename, tables, joins (with join_type + join_condition),
    #   column_lineage (source_table → target_column), expressions
    #   (COALESCE/CASE), and alias_map.
    # This is the primary signal for relationship reasoning when a mapping
    # query file is provided alongside DDL/CSV files.
    mapping_metadata:  Optional[List[dict]]

    # ── AI reasoning outputs ────────────────────────────────────────────────
    inferred_entities:       List[InferredEntity]
    inferred_relationships:  List[InferredRelationship]
    reasoning_output:        Optional[ReasoningOutput]
    canonical_schema:        Optional[CanonicalSchema]   # Node 4 output
    business_meaning:        Optional[BusinessMeaning]   # unified API field

    # ── Housekeeping ────────────────────────────────────────────────────────
    errors:   List[NodeError]
    metadata: List[NodeMetadata]
