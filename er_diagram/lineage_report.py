"""
er_diagram/lineage_report.py

Produces a Markdown lineage report from a WarehouseModel + ai_output dict.

The report documents:
  - For each Dimension: source tables, normalisation actions, notes
  - For each Fact: source tables, measures, normalisation actions, notes
  - Relationships table with confidence scores;
    confidence < LOW_CONFIDENCE_THRESHOLD is flagged with ⚠

This is intentionally a separate document from the Mermaid ERD —
source-table lineage would clutter the diagram.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from edw_generator.models import WarehouseModel

# Same threshold as mermaid_renderer so annotations are consistent.
LOW_CONFIDENCE_THRESHOLD: float = 0.70

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _source_list(source_tables: List[str]) -> str:
    """Format source tables as inline code list."""
    if not source_tables:
        return "_none recorded_"
    return ", ".join(f"`{t}`" for t in source_tables)


def _confidence_flag(conf: float) -> str:
    """Return ⚠ for low-confidence values, empty string otherwise."""
    return " ⚠" if conf < LOW_CONFIDENCE_THRESHOLD else ""


def _normalise_via(via) -> str:
    if via is None:
        return ""
    v = str(via).strip()
    if v.lower() in ("none", "null", ""):
        return ""
    return v


# ---------------------------------------------------------------------------
# Section renderers
# ---------------------------------------------------------------------------

def _render_dimensions_section(model: WarehouseModel) -> List[str]:
    lines: List[str] = ["## Dimension Tables", ""]
    if not model.dimensions:
        lines += ["_No dimension tables generated._", ""]
        return lines

    for dim in sorted(model.dimensions, key=lambda d: d.name):
        lines.append(f"### {dim.name}")
        lines.append(f"- **Source tables:** {_source_list(dim.source_tables)}")

        pk_cols = [c.name for c in dim.columns if c.is_primary_key]
        if pk_cols:
            lines.append(f"- **Primary key:** `{'`, `'.join(pk_cols)}`")

        fk_cols = [
            f"`{c.name}` → `{c.references}`"
            for c in dim.columns
            if c.is_foreign_key and c.references
        ]
        if fk_cols:
            lines.append(f"- **Foreign keys:** {', '.join(fk_cols)}")

        if dim.notes:
            lines.append(f"- **Notes:** {dim.notes}")

        lines.append("")

    return lines


def _render_facts_section(model: WarehouseModel) -> List[str]:
    lines: List[str] = ["## Fact Tables", ""]
    if not model.facts:
        lines += ["_No fact tables generated._", ""]
        return lines

    for fact in sorted(model.facts, key=lambda f: f.name):
        lines.append(f"### {fact.name}")
        lines.append(f"- **Source tables:** {_source_list(fact.source_tables)}")

        pk_cols = [c.name for c in fact.columns if c.is_primary_key]
        if pk_cols:
            lines.append(f"- **Primary key:** `{'`, `'.join(pk_cols)}`")

        fk_cols = [
            f"`{c.name}` → `{c.references}`"
            for c in fact.columns
            if c.is_foreign_key and c.references
        ]
        if fk_cols:
            lines.append(f"- **Foreign keys:** {', '.join(fk_cols)}")

        if fact.measures:
            lines.append(
                f"- **Measures (KPIs):** `{'`, `'.join(fact.measures)}`"
            )

        if fact.notes:
            lines.append(f"- **Notes:** {fact.notes}")

        lines.append("")

    return lines


def _render_relationships_section(
    model: WarehouseModel,
    confidence_map: Dict[Tuple[str, str, str], float],
) -> List[str]:
    lines: List[str] = ["## Relationships", ""]

    if not model.relationships:
        lines += ["_No relationships recorded._", ""]
        return lines

    # Table header
    lines += [
        "| From | To | Via Column | Type | Confidence |",
        "|------|-----|------------|------|------------|",
    ]

    for rel in model.relationships:
        join_col = _normalise_via(rel.join_column)
        conf = confidence_map.get(
            (rel.from_table, rel.to_table, join_col),
            confidence_map.get(
                (rel.from_table, rel.to_table, ""),
                1.0,
            ),
        )
        flag = _confidence_flag(conf)
        via = join_col if join_col and join_col.lower() != "none" else "_(unknown)_"
        lines.append(
            f"| {rel.from_table} | {rel.to_table} | {via} "
            f"| {rel.relationship_type} | {conf:.2f}{flag} |"
        )

    lines.append("")

    # Legend if any low-confidence relationships exist
    low_conf_exists = any(
        confidence_map.get(
            (r.from_table, r.to_table, r.join_column or ""),
            confidence_map.get((r.from_table, r.to_table, ""), 1.0),
        ) < LOW_CONFIDENCE_THRESHOLD
        for r in model.relationships
    )
    if low_conf_exists:
        lines += [
            f"> ⚠ = Confidence below {LOW_CONFIDENCE_THRESHOLD:.0%} — "
            "treat as provisional; validate against source system.",
            "",
        ]

    return lines


def _render_data_quality_section(ai_output: dict) -> List[str]:
    """Emit data quality flags and recommendations from the AI output."""
    bm = ai_output.get("business_meaning") or {}
    flags = bm.get("data_quality_flags") or []
    recs  = bm.get("recommendations") or []

    if not flags and not recs:
        return []

    lines: List[str] = ["## Data Quality Flags & Recommendations", ""]

    if flags:
        lines.append("### Flags")
        for f in flags:
            lines.append(f"- {f}")
        lines.append("")

    if recs:
        lines.append("### Recommendations")
        for r in recs:
            lines.append(f"- {r}")
        lines.append("")

    return lines


# ---------------------------------------------------------------------------
# Main renderer
# ---------------------------------------------------------------------------

def render(
    model: WarehouseModel,
    ai_output: dict,
    run_id: str,
    confidence_map: Optional[Dict[Tuple[str, str, float], float]] = None,
) -> str:
    """
    Build the full lineage report as a Markdown string.

    Parameters
    ----------
    model           : WarehouseModel from the EDW generator.
    ai_output       : The raw ai_output dict from the AI stage.
                      Used for domain name, business meaning, data quality flags.
    run_id          : Pipeline run identifier (shown in the report header).
    confidence_map  : Pre-built confidence lookup (from_table, to_table, via)
                      → float.  Built once in er_generator.py and shared with
                      the Mermaid renderer.

    Returns
    -------
    str — Markdown report text.
    """
    if confidence_map is None:
        confidence_map = {}

    bm      = ai_output.get("business_meaning") or {}
    domain  = bm.get("domain", "Unknown Domain")
    summary = bm.get("summary", "")
    readiness = bm.get("schema_readiness", "unknown")
    overall_conf = bm.get("confidence")

    lines: List[str] = [
        f"# EDW Lineage Report",
        f"",
        f"| Field | Value |",
        f"|-------|-------|",
        f"| **Run ID** | `{run_id}` |",
        f"| **Domain** | {domain} |",
        f"| **Schema Readiness** | {readiness} |",
    ]

    if overall_conf is not None:
        lines.append(f"| **AI Confidence** | {overall_conf:.0%} |")

    dim_count  = len(model.dimensions)
    fact_count = len(model.facts)
    rel_count  = len(model.relationships)
    lines += [
        f"| **Dimensions** | {dim_count} |",
        f"| **Fact Tables** | {fact_count} |",
        f"| **Relationships** | {rel_count} |",
        "",
    ]

    if summary:
        lines += [
            "## Business Summary",
            "",
            summary,
            "",
        ]

    lines += _render_dimensions_section(model)
    lines += _render_facts_section(model)
    lines += _render_relationships_section(model, confidence_map)
    lines += _render_data_quality_section(ai_output)

    lines += [
        "---",
        "_Generated by DM-Agent ER Diagram Generator._",
    ]

    return "\n".join(lines)
