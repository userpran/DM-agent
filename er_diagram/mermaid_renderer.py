"""
er_diagram/mermaid_renderer.py

Converts a WarehouseModel into a Mermaid ERD text string.

Design rules (v1)
-----------------
1.  Section order: DIMENSIONS (alphabetical) then FACT TABLES (alphabetical).
2.  Column format per Mermaid erDiagram spec:
        DataType  column_name  [PK|FK]
    Only one keyword marker per column (PK takes priority).
3.  Measure columns (from FactTable.measures) are annotated with
    a trailing Mermaid string label "measure" so they are distinct
    without breaking syntax.
4.  Relationship cardinality:
        one_to_one   → "||--||"
        one_to_many  → "||--o{"
        many_to_many → "}o--o{"
        other/unknown → "..--{o"   (dashed, unresolved)
5.  Low-confidence edges (confidence < LOW_CONFIDENCE_THRESHOLD):
        A %% LOW CONFIDENCE comment line is emitted directly above
        the relationship line.  Valid Mermaid syntax; does not affect
        rendering but is clearly visible in the source.
6.  Null / "None" join_column → replaced with "(via unknown)".
7.  Name sanitisation: spaces and characters outside [A-Za-z0-9_]
    are replaced with "_".  Leading digits get an "t_" prefix.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from edw_generator.models import (
    Column,
    DimensionTable,
    FactTable,
    Relationship,
    WarehouseModel,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

LOW_CONFIDENCE_THRESHOLD: float = 0.70

_CARDINALITY: Dict[str, str] = {
    "one_to_one":   "||--||",
    "one_to_many":  "||--o{",
    "many_to_many": "}o--o{",
}
_FALLBACK_CARDINALITY = "..--o{"   # dashed — unknown / unresolved

_INDENT = "    "   # 4-space indent inside entity blocks

# ---------------------------------------------------------------------------
# Name sanitisation
# ---------------------------------------------------------------------------

def _sanitise(name: str) -> str:
    """
    Make a name safe for Mermaid identifiers.

    Rules applied:
      - Strip surrounding whitespace
      - Replace any character not in [A-Za-z0-9_] with "_"
      - Collapse consecutive underscores to one
      - Prepend "t_" if the first character is a digit
    """
    if not name:
        return "unknown"
    clean = re.sub(r"[^A-Za-z0-9_]", "_", name.strip())
    clean = re.sub(r"_+", "_", clean)
    clean = clean.strip("_")
    if clean and clean[0].isdigit():
        clean = "t_" + clean
    return clean or "unknown"


def _sanitise_label(label: str) -> str:
    """
    Sanitise a Mermaid relationship label (the string after the colon).
    Mermaid labels are quoted strings — we only need to escape quotes.
    """
    if not label or label.lower() == "none":
        return "(via unknown)"
    return label.replace('"', "'")


def _normalise_via(via) -> str:
    if via is None:
        return ""
    v = str(via).strip()
    if v.lower() in ("none", "null", ""):
        return ""
    return v


# ---------------------------------------------------------------------------
# Column block rendering
# ---------------------------------------------------------------------------

def _render_column(col: Column, measures: List[str]) -> str:
    """
    Render a single column as one indented Mermaid entity attribute line.

    Format:  DataType  col_name  [PK|FK]  ["measure"]
    """
    dtype = _sanitise(col.data_type or "TEXT")
    cname = _sanitise(col.name or "unknown_col")

    # Key marker — PK takes priority over FK
    if col.is_primary_key:
        marker = " PK"
    elif col.is_foreign_key:
        marker = " FK"
    else:
        marker = ""

    # Measure annotation (Mermaid attribute label — quoted string)
    if col.name in measures:
        annotation = ' "measure"'
    else:
        annotation = ""

    return f"{_INDENT}{dtype} {cname}{marker}{annotation}"


def _render_entity_block(
    name: str,
    columns: List[Column],
    measures: List[str],
    prefix: str = "",
) -> List[str]:
    """
    Render one entity block (dimension or fact):

        %% [prefix] name
        SafeName {
            INT  id  PK
            TEXT name
        }
    """
    safe_name = _sanitise(name)
    lines: List[str] = []
    if prefix:
        lines.append(f"    %% {prefix}: {name}")
    lines.append(f"    {safe_name}" + " {")
    for col in columns:
        lines.append(_render_column(col, measures))
    lines.append("    }")
    return lines


# ---------------------------------------------------------------------------
# Relationship rendering
# ---------------------------------------------------------------------------

def _render_relationship(
    rel: Relationship,
    confidence: float,
) -> List[str]:
    """
    Render one relationship line, with an optional LOW CONFIDENCE comment.

    Example output (normal):
        Customer ||--o{ Loan : "cust_id"

    Example output (low confidence):
        %% LOW CONFIDENCE (0.60) — treat as provisional
        Customer }o--o{ Client : "(via unknown)"
    """
    lines: List[str] = []

    from_safe = _sanitise(rel.from_table)
    to_safe   = _sanitise(rel.to_table)
    cardinality = _CARDINALITY.get(rel.relationship_type, _FALLBACK_CARDINALITY)
    label = _sanitise_label(rel.join_column)

    if confidence < LOW_CONFIDENCE_THRESHOLD:
        lines.append(
            f"    %% LOW CONFIDENCE ({confidence:.2f}) — treat as provisional"
        )

    lines.append(f"    {from_safe} {cardinality} {to_safe} : \"{label}\"")
    return lines


# ---------------------------------------------------------------------------
# Main renderer
# ---------------------------------------------------------------------------

def render(
    model: WarehouseModel,
    confidence_map: Optional[Dict[Tuple[str, str, str], float]] = None,
) -> str:
    """
    Convert a WarehouseModel into a Mermaid erDiagram text string.

    Parameters
    ----------
    model           : WarehouseModel produced by edw_generator.
    confidence_map  : Optional dict keyed (from_entity, to_entity, via_column)
                      → float confidence.  Built from ai_output["relationships"].
                      Edges not found in the map default to confidence = 1.0.

    Returns
    -------
    str — valid Mermaid erDiagram syntax, ready to write to a .mmd file.
    """
    if confidence_map is None:
        confidence_map = {}

    lines: List[str] = [
        "%%{init: {'theme': 'default'}}%%",
        "erDiagram",
        "",
    ]

    # ── Dimensions ──────────────────────────────────────────────────────────
    if model.dimensions:
        lines.append("    %% ── DIMENSIONS ─────────────────────────────")
        for dim in sorted(model.dimensions, key=lambda d: d.name):
            lines.extend(
                _render_entity_block(
                    dim.name,
                    dim.columns,
                    measures=[],   # dimensions have no measures
                    prefix="DIM",
                )
            )
            lines.append("")

    # ── Fact tables ─────────────────────────────────────────────────────────
    if model.facts:
        lines.append("    %% ── FACT TABLES ─────────────────────────────")
        for fact in sorted(model.facts, key=lambda f: f.name):
            lines.extend(
                _render_entity_block(
                    fact.name,
                    fact.columns,
                    measures=fact.measures,
                    prefix="FACT",
                )
            )
            lines.append("")

    # ── Relationships ────────────────────────────────────────────────────────
    if model.relationships:
        lines.append("    %% ── RELATIONSHIPS ───────────────────────────")
        for rel in model.relationships:
            # Look up confidence; default to 1.0 (high — rendered normally)
            join_col = _normalise_via(rel.join_column)
            conf = confidence_map.get(
                (rel.from_table, rel.to_table, join_col),
                confidence_map.get(
                    (rel.from_table, rel.to_table, ""),
                    1.0,
                ),
            )
            lines.extend(_render_relationship(rel, confidence=conf))

    lines.append("")   # trailing newline
    return "\n".join(lines)
