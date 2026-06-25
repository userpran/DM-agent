"""
ai_processing/prompts.py

All LLM prompt templates for the DM-Agent AI processing workflow.

Architecture
------------
Each prompt is encapsulated in a PromptTemplate dataclass that carries:
  - the raw template string with {placeholder} fields
  - a render() method that validates required keys and returns the filled string
  - a to_messages() method that returns the Groq-ready [system, user] message list
  - metadata: version, max_tokens budget, which node uses it

Output contract (universal)
---------------------------
Every prompt in this module instructs the LLM to return valid JSON only.
All prompts converge on the unified top-level shape the API layer surfaces:

    {
      "entities":        [...],   ← domain business objects
      "relationships":   [...],   ← FK / association links between entities
      "business_meaning": {...}   ← natural-language domain interpretation
    }

Each template is a sub-set or extension of that contract.

Groq chat model compatibility
------------------------------
- System message  : strict role + global rules
- User message    : task-specific instruction + parameterised context
- Temperature 0.0 is assumed at call-site for deterministic JSON output
- max_tokens caps are advisory and passed to the ChatGroq constructor

Versioning
----------
Version strings ("v1.0", "v1.1", …) let the API surface record which
prompt version produced a given AI output — append to metadata.
"""

from __future__ import annotations

import json
import textwrap
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# ===========================================================================
# PromptTemplate base class
# ===========================================================================

@dataclass
class PromptTemplate:
    """
    Reusable, versioned LLM prompt with parameter validation and
    Groq-compatible message serialisation.
    """
    name:        str
    version:     str
    template:    str
    system:      str
    required:    List[str] = field(default_factory=list)
    max_tokens:  int = 1024   # advisory cap passed to ChatGroq

    # ------------------------------------------------------------------
    def render(self, **kwargs: Any) -> str:
        """
        Fill {placeholders} in the template.
        Raises KeyError with a clear message if a required key is missing.
        """
        missing = [k for k in self.required if k not in kwargs]
        if missing:
            raise KeyError(
                f"PromptTemplate '{self.name}' v{self.version} is missing "
                f"required parameters: {missing}"
            )
        return self.template.format(**kwargs)

    # ------------------------------------------------------------------
    def to_messages(self, **kwargs: Any) -> List[Dict[str, str]]:
        """
        Return a list of Groq-compatible chat messages:
            [{"role": "system", "content": ...},
             {"role": "user",   "content": ...}]

        Usage with langchain_groq.ChatGroq:
            from langchain_core.messages import HumanMessage, SystemMessage
            msgs = [SystemMessage(content=m["content"]) if m["role"] == "system"
                    else HumanMessage(content=m["content"])
                    for m in template.to_messages(**context)]
            response = llm.invoke(msgs)
        """
        return [
            {"role": "system", "content": self.system},
            {"role": "user",   "content": self.render(**kwargs)},
        ]

    # ------------------------------------------------------------------
    def estimate_prompt_tokens(self, **kwargs: Any) -> int:
        """
        Rough token estimate (4 chars ≈ 1 token) for budget tracking.
        """
        total_chars = len(self.system) + len(self.render(**kwargs))
        return total_chars // 4

    # ------------------------------------------------------------------
    def __repr__(self) -> str:
        return f"PromptTemplate(name={self.name!r}, version={self.version!r})"


# ===========================================================================
# SHARED SYSTEM INSTRUCTION
# (all nodes share the same role framing and strict output rules)
# ===========================================================================

_SYSTEM_BASE = textwrap.dedent("""\
    You are DM-Agent, an expert enterprise data modelling assistant.
    You analyse structured database profiling metadata (table names, column
    names, inferred data types, null rates, PK candidates, sample values,
    and cross-source schema matches) to identify business domain entities,
    their relationships, and the overall semantic meaning of the data.

    STRICT OUTPUT RULES — violating any rule is considered a failure:
    1. Respond ONLY with a single, valid JSON object — no markdown fences
       (```json ... ```), no preamble, no trailing explanation.
    2. All keys specified in the Output Format section are REQUIRED.
       Use null for unknown values; never omit a key.
    3. Confidence scores are floats in [0.0, 1.0]. Use lower scores when
       evidence is ambiguous; never fabricate high confidence.
    4. Do NOT generate SQL, DDL, or any executable code at this stage.
    5. Keep all text values concise — max one paragraph per free-text field.
""")

SYSTEM_PROMPT: str = _SYSTEM_BASE   # public alias used by nodes.py


# ===========================================================================
# TEMPLATE 1 — Entity Extraction
# ===========================================================================
# Node: entity_extraction_node
# Output contract: { "entities": [...] }
# ===========================================================================

_ENTITY_EXTRACTION_TEMPLATE = textwrap.dedent("""\
    ## Task: Entity Extraction

    Analyse the profiling metadata below and identify all distinct real-world
    domain entities (business objects) represented by the database tables.

    An "entity" is a coherent business concept: Customer, Order, Product, Invoice,
    Employee, etc.  Multiple physical tables may map to the same logical entity
    (denormalised copies, shards, staging vs production).

    ---
    ### Profiled Tables
    {table_summaries}

    ---
    ### Cross-Source Schema Match Results
    {schema_match_summary}

    ---
    ## Instructions

    For every entity you identify:
    - Inspect table names and column names for semantic meaning.
    - Use PK candidates to anchor entity identity.
    - Group tables that describe the same concept (e.g. "customers" and "cust"
      from different files are likely the same Customer entity).
    - Assign lower confidence when names are generic (e.g. "data", "records").

    ---
    ## Output Format

    Return exactly this JSON structure — no extra keys, no missing keys:

    {{
      "entities": [
        {{
          "name":          "PascalCase entity name, e.g. Customer",
          "source_tables": ["table_a", "table_b"],
          "primary_key":   "best PK column or null",
          "attributes":    ["col1", "col2", "col3"],
          "confidence":    0.95,
          "business_role": "one sentence: what this entity represents in the domain",
          "notes":         "caveats or ambiguities, or null"
        }}
      ]
    }}
""")

entity_extraction_prompt = PromptTemplate(
    name       = "entity_extraction",
    version    = "v1.1",
    template   = _ENTITY_EXTRACTION_TEMPLATE,
    system     = _SYSTEM_BASE,
    required   = ["table_summaries", "schema_match_summary"],
    max_tokens = 4096,
)


# ===========================================================================
# TEMPLATE 2 — Relationship Reasoning
# ===========================================================================
# Node: relationship_mapping_node
# Output contract: { "relationships": [...] }
# ===========================================================================

_RELATIONSHIP_REASONING_TEMPLATE = textwrap.dedent("""\
    ## Task: Relationship Reasoning

    Given the extracted entities, the underlying column-level profiling data,
    and any confirmed JOIN conditions from mapping query files, identify all
    relationships between entities.

    ---
    ### Extracted Entities
    {entities_summary}

    ---
    ### Column Detail (for FK pattern detection)
    {column_details}

    ---
    ### Confirmed JOIN Conditions & Column Lineage (from mapping query)
    {join_lineage_context}

    ---
    ## Instructions

    Evidence priority (highest → lowest):
    1. **Confirmed JOINs** — use the JOIN conditions above as ground truth for
       FK relationships. These have confidence >= 0.95.
    2. **Foreign key columns** — a column named "<entity>_id" or "<entity>_key"
       whose values (sample_values) are likely IDs from another entity's PK.
    3. **Bridge / junction tables** — a table whose columns are almost exclusively
       FK references to two or more other entities (many-to-many signal).
    4. **Self-references** — a column in an entity that references the same
       entity's PK (e.g. "manager_id" → Employee).
    5. **Implicit keys** — columns sharing a name with another entity's PK.

    Cardinality rules:
    - one_to_one   : PK in A references PK in B; both are unique.
    - one_to_many  : PK in A referenced by a non-unique FK column in B.
    - many_to_many : bridge table pattern; map as the bridge entity.

    ---
    ## Output Format

    Return exactly this JSON structure:

    {{
      "relationships": [
        {{
          "type":          "one_to_one | one_to_many | many_to_many",
          "from_entity":   "entity name (PK side)",
          "to_entity":     "entity name (FK side)",
          "via_column":    "the FK column carrying the join key",
          "via_table":     "the table that contains via_column, or null",
          "confidence":    0.88,
          "cardinality_evidence": "brief phrase explaining why this cardinality",
          "notes":         "caveats or null"
        }}
      ]
    }}
""")

relationship_reasoning_prompt = PromptTemplate(
    name       = "relationship_reasoning",
    version    = "v1.2",
    template   = _RELATIONSHIP_REASONING_TEMPLATE,
    system     = _SYSTEM_BASE,
    required   = ["entities_summary", "column_details", "join_lineage_context"],
    max_tokens = 4096,
)


# ===========================================================================
# TEMPLATE 3 — Canonical Schema Generation
# ===========================================================================
# Node: canonical_schema_node (new Node 4)
# Output contract: { "canonical_schema": { "entities": [...], "relationships": [...] } }
#
# Purpose: produce a clean, normalised, source-agnostic target schema
# description.  This is the blueprint a SQL-generation layer will consume.
# ===========================================================================

_CANONICAL_SCHEMA_TEMPLATE = textwrap.dedent("""\
    ## Task: Canonical Schema Generation

    You are given the entities and relationships inferred from multiple raw
    data sources.  Your task is to produce a single, clean, normalised
    canonical schema — a source-agnostic target model that a downstream
    SQL generation layer can use to emit CREATE TABLE statements.

    ---
    ### Inferred Entities
    {entities_summary}

    ---
    ### Inferred Relationships
    {relationships_summary}

    ---
    ### Data Quality Signals
    {quality_signals}

    ---
    ## Instructions

    Normalisation rules to apply:
    1. Merge entities that represent the same concept (use the highest-confidence
       canonical name, prefer DDL-sourced names over CSV-derived names).
    2. Deduplicate attributes — if two entities share an attribute list,
       keep it only in the entity it logically belongs to.
    3. Choose the best primary key per entity.  If none exists, mark
       "suggested_pk" as "surrogate" and explain in notes.
    4. Assign canonical data types from this fixed vocabulary only:
       integer | bigint | float | decimal | text | varchar | boolean |
       date | datetime | uuid | json | binary
    5. Mark attributes that are likely foreign keys in their canonical entity.
    6. Flag normalisation actions you took (e.g. "merged customers + cust").

    ---
    ## Output Format

    {{
      "canonical_schema": {{
        "entities": [
          {{
            "canonical_name":  "PascalCase entity name",
            "source_tables":   ["original_table_a", "original_table_b"],
            "primary_key":     "column_name or 'surrogate'",
            "attributes": [
              {{
                "name":         "column_name",
                "canonical_type": "integer",
                "nullable":     true,
                "is_foreign_key": false,
                "references":   "EntityName.column or null"
              }}
            ],
            "normalisation_actions": ["merged from X and Y", "..."],
            "notes": "null or brief comment"
          }}
        ],
        "relationships": [
          {{
            "type":          "one_to_many",
            "from_entity":   "EntityName",
            "to_entity":     "EntityName",
            "via_column":    "column_name",
            "confidence":    0.9
          }}
        ]
      }}
    }}
""")

canonical_schema_prompt = PromptTemplate(
    name       = "canonical_schema_generation",
    version    = "v1.0",
    template   = _CANONICAL_SCHEMA_TEMPLATE,
    system     = _SYSTEM_BASE,
    required   = ["entities_summary", "relationships_summary", "quality_signals"],
    max_tokens = 4096,
)


# ===========================================================================
# TEMPLATE 4 — Unified Combined Prompt
# ===========================================================================
# Used when the caller wants a single LLM call that returns all three
# top-level sections simultaneously:
#   { "entities": [], "relationships": [], "business_meaning": {...} }
#
# This is the unified output contract the API surfaces.
# ===========================================================================

_COMBINED_ANALYSIS_TEMPLATE = textwrap.dedent("""\
    ## Task: Full Schema Analysis

    Perform a complete analysis of the database profiling metadata below.
    In a single response, produce:
      1. All domain entities
      2. All relationships between entities
      3. The overall business meaning of the dataset

    ---
    ### Profiled Tables
    {table_summaries}

    ---
    ### Cross-Source Schema Matches (if available)
    {schema_match_summary}

    ---
    ### Data Quality Signals (from profiling)
    {quality_signals}

    ---
    ### Confirmed JOIN Conditions & Column Lineage (from mapping query)
    {join_lineage_context}

    ---
    ### Previously Inferred Entities & Relationships (from earlier analysis stages)
    {prior_entities_summary}

    {prior_relationships_summary}

    ---
    ## Instructions

    Entity extraction:
    - Identify every distinct real-world business object.
    - Group tables/columns that describe the same concept.
    - Refine and confirm the previously inferred entities above if they are provided.

    Relationship reasoning:
    - Treat confirmed JOIN conditions as ground truth (confidence >= 0.95).
    - Look for FK patterns, bridge tables, and self-references in column data.
    - Assign cardinality (one_to_one, one_to_many, many_to_many).
    - Refine and confirm the previously inferred relationships above if provided.

    Business meaning:
    - Summarise what domain this data comes from (e.g. "e-commerce order management").
    - Describe the overall data quality level.
    - Provide 2-5 concrete recommendations.

    ---
    ## Output Format

    Return exactly this JSON object — no extra keys, no missing keys:

    {{
      "entities": [
        {{
          "name":          "PascalCase",
          "source_tables": ["table_name"],
          "primary_key":   "column or null",
          "attributes":    ["col1", "col2"],
          "confidence":    0.9,
          "business_role": "one sentence description",
          "notes":         "null or caveats"
        }}
      ],
      "relationships": [
        {{
          "type":                 "one_to_many",
          "from_entity":          "EntityA",
          "to_entity":            "EntityB",
          "via_column":           "fk_column",
          "via_table":            "table_name or null",
          "confidence":           0.85,
          "cardinality_evidence": "brief reason",
          "notes":                "null or caveats"
        }}
      ],
      "business_meaning": {{
        "domain":            "short domain label, e.g. 'E-Commerce Order Management'",
        "summary":           "2-4 sentence description of what this data represents",
        "entity_count":      3,
        "relationship_count": 2,
        "schema_readiness":  "raw | partially_clean | ready_for_modelling",
        "data_quality_flags": [
          "high_null_rate: email in Customer",
          "no_primary_key: audit_logs"
        ],
        "recommendations": [
          "Normalise address into a separate Address entity",
          "Add surrogate PK to audit_logs"
        ],
        "confidence":        0.82
      }}
    }}
""")

combined_analysis_prompt = PromptTemplate(
    name       = "combined_analysis",
    version    = "v1.2",
    template   = _COMBINED_ANALYSIS_TEMPLATE,
    system     = _SYSTEM_BASE,
    required   = [
        "table_summaries", "schema_match_summary", "quality_signals",
        "join_lineage_context", "prior_entities_summary", "prior_relationships_summary",
    ],
    max_tokens = 4096,
)


# ===========================================================================
# PROMPT REGISTRY
# (single lookup dict — nodes reference prompts by key, never by import name)
# ===========================================================================

PROMPT_REGISTRY: Dict[str, PromptTemplate] = {
    "entity_extraction":         entity_extraction_prompt,
    "relationship_reasoning":    relationship_reasoning_prompt,
    "canonical_schema":          canonical_schema_prompt,
    "combined_analysis":         combined_analysis_prompt,
}


def get_prompt(name: str) -> PromptTemplate:
    """
    Retrieve a prompt template by name.
    Raises KeyError with available names if not found.
    """
    if name not in PROMPT_REGISTRY:
        available = list(PROMPT_REGISTRY.keys())
        raise KeyError(
            f"Prompt '{name}' not found. Available: {available}"
        )
    return PROMPT_REGISTRY[name]


# ===========================================================================
# Legacy format functions — kept for backwards compatibility with nodes.py
# ===========================================================================

def format_entity_extraction_prompt(
    table_summaries: str,
    schema_match_summary: str = "No schema matching was performed.",
) -> str:
    """Render the entity extraction prompt with concrete data."""
    return entity_extraction_prompt.render(
        table_summaries=table_summaries,
        schema_match_summary=schema_match_summary,
    )


def format_relationship_mapping_prompt(
    entities_summary: str,
    column_details: str,
    join_lineage_context: str = "No mapping query provided — infer relationships from column names.",
) -> str:
    """Render the relationship reasoning prompt with concrete data."""
    return relationship_reasoning_prompt.render(
        entities_summary=entities_summary,
        column_details=column_details,
        join_lineage_context=join_lineage_context,
    )


def format_schema_reasoning_prompt(
    entities_summary: str,
    relationships_summary: str,
    quality_signals: str,
) -> str:
    """Render the canonical schema generation prompt with concrete data."""
    return canonical_schema_prompt.render(
        entities_summary=entities_summary,
        relationships_summary=relationships_summary,
        quality_signals=quality_signals,
    )


def format_combined_analysis_prompt(
    table_summaries: str,
    schema_match_summary: str = "No schema matching was performed.",
    quality_signals: str = "No quality signals available.",
    join_lineage_context: str = "No mapping query provided — infer relationships from column names.",
    prior_entities_summary: str = "No prior entity analysis available.",
    prior_relationships_summary: str = "No prior relationship analysis available.",
) -> str:
    """Render the unified combined analysis prompt with concrete data."""
    return combined_analysis_prompt.render(
        table_summaries=table_summaries,
        schema_match_summary=schema_match_summary,
        quality_signals=quality_signals,
        join_lineage_context=join_lineage_context,
        prior_entities_summary=prior_entities_summary,
        prior_relationships_summary=prior_relationships_summary,
    )
