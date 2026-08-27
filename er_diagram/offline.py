"""
er_diagram/offline.py

Offline / batch wrapper for the ER Diagram Generator.

Loads a saved ai_results/*.json file, reconstructs a WarehouseModel from the
"warehouse_model" key (stored as asdict() by workflow.py), and calls
er_generator.generate_er_diagram().

Usage
-----
    from er_diagram import render_from_json
    result = render_from_json("output/ai_results/ai_86c3493e_20260611T164146Z.json")
    print(result.mmd_path)

CLI
---
    python -m er_diagram.offline output/ai_results/ai_86c3493e_20260611T164146Z.json
"""

from __future__ import annotations

import json
import logging
from dataclasses import fields
from pathlib import Path
from typing import Optional

from edw_generator.models import (
    Column,
    DimensionTable,
    FactTable,
    Relationship,
    WarehouseModel,
)
from er_diagram.er_generator import ERDiagramResult, generate_er_diagram
from edw_generator.edw_generator import build_warehouse_model, supplement_warehouse_relationships

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# WarehouseModel reconstruction from dict
# ---------------------------------------------------------------------------

def _column_from_dict(d: dict) -> Column:
    return Column(
        name=d.get("name", ""),
        data_type=d.get("data_type", "TEXT"),
        canonical_type=d.get("canonical_type"),
        nullable=d.get("nullable", True),
        is_primary_key=d.get("is_primary_key", False),
        is_foreign_key=d.get("is_foreign_key", False),
        references=d.get("references"),
    )


def _dimension_from_dict(d: dict) -> DimensionTable:
    return DimensionTable(
        name=d.get("name", "UnknownDimension"),
        columns=[_column_from_dict(c) for c in d.get("columns", [])],
        source_tables=d.get("source_tables", []),
        notes=d.get("notes"),
    )


def _fact_from_dict(d: dict) -> FactTable:
    return FactTable(
        name=d.get("name", "UnknownFact"),
        columns=[_column_from_dict(c) for c in d.get("columns", [])],
        source_tables=d.get("source_tables", []),
        measures=d.get("measures", []),
        notes=d.get("notes"),
    )


def _relationship_from_dict(d: dict) -> Relationship:
    return Relationship(
        from_table=d.get("from_table", ""),
        to_table=d.get("to_table", ""),
        join_column=d.get("join_column", ""),
        relationship_type=d.get("relationship_type", "unknown"),
    )


def _reconstruct_warehouse_model(wm_dict: dict) -> WarehouseModel:
    """
    Reconstruct a WarehouseModel dataclass from the asdict() representation
    stored inside a saved ai_results JSON file.
    """
    return WarehouseModel(
        dimensions=[_dimension_from_dict(d) for d in wm_dict.get("dimensions", [])],
        facts=[_fact_from_dict(f) for f in wm_dict.get("facts", [])],
        relationships=[_relationship_from_dict(r) for r in wm_dict.get("relationships", [])],
    )


# ---------------------------------------------------------------------------
# Public wrapper
# ---------------------------------------------------------------------------

def render_from_json(
    json_path: str | Path,
    output_dir: Optional[Path] = None,
) -> ERDiagramResult:
    """
    Load a saved ai_results JSON and render ER diagram files from it.

    Parameters
    ----------
    json_path   : Path to the saved ai_results JSON (e.g.
                  "output/ai_results/ai_86c3493e_20260611T164146Z.json").
    output_dir  : Optional override for the er_diagrams output root.

    Returns
    -------
    ERDiagramResult
    """
    json_path = Path(json_path)

    if not json_path.exists():
        logger.error(f"[offline] JSON file not found: {json_path}")
        return ERDiagramResult(
            run_id="unknown",
            error=f"File not found: {json_path}",
        )

    try:
        with json_path.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error(f"[offline] failed to load JSON: {exc}")
        return ERDiagramResult(
            run_id="unknown",
            error=f"JSON load error: {exc}",
        )

    # Extract run_id from _meta or derive from filename
    run_id = data.get("_meta", {}).get("run_id") or json_path.stem.split("_")[1]

    # Reconstruct WarehouseModel
    wm_dict = data.get("warehouse_model")
    fallback_relationships = data.get("relationships", [])
    if wm_dict:
        try:
            warehouse_model = _reconstruct_warehouse_model(wm_dict)
            supplement_warehouse_relationships(
                warehouse_model,
                fallback_relationships=fallback_relationships,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.error(f"[offline] WarehouseModel reconstruction failed: {exc}")
            return ERDiagramResult(
                run_id=run_id,
                error=f"WarehouseModel reconstruction error: {exc}",
            )
    else:
        # Fallback to build_warehouse_model using canonical_schema (backward compatibility)
        logger.info(
            f"[offline] 'warehouse_model' key missing from {json_path.name}. "
            "Falling back to building from 'canonical_schema'."
        )
        canonical_schema = data.get("canonical_schema")
        if not canonical_schema:
            return ERDiagramResult(
                run_id=run_id,
                error="'warehouse_model' and 'canonical_schema' keys not found in JSON.",
            )
        try:
            warehouse_model = build_warehouse_model(
                canonical_schema,
                fallback_relationships=fallback_relationships,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.error(f"[offline] Failed to build WarehouseModel from canonical_schema: {exc}")
            return ERDiagramResult(
                run_id=run_id,
                error=f"Failed to build WarehouseModel from canonical_schema: {exc}",
            )

    # Build a minimal ai_output from the JSON (for confidence + business meaning)
    ai_output = {
        "relationships":    data.get("relationships", []),
        "business_meaning": data.get("business_meaning"),
        "entities":         data.get("entities", []),
    }

    logger.info(
        f"[offline] rendering from {json_path.name}  "
        f"run_id={run_id}  "
        f"dims={len(warehouse_model.dimensions)}  "
        f"facts={len(warehouse_model.facts)}  "
        f"rels={len(warehouse_model.relationships)}"
    )

    return generate_er_diagram(
        warehouse_model=warehouse_model,
        ai_output=ai_output,
        run_id=run_id,
        output_dir=output_dir,
    )


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    parser = argparse.ArgumentParser(
        description="Offline ER diagram renderer — generates .mmd and lineage.md "
                    "from a saved ai_results JSON file."
    )
    parser.add_argument(
        "json_path",
        help="Path to the ai_results JSON file "
             "(e.g. output/ai_results/ai_86c3493e_20260611T164146Z.json)",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Optional output directory root (default: output/er_diagrams/)",
    )
    args = parser.parse_args()

    result = render_from_json(
        json_path=args.json_path,
        output_dir=Path(args.output_dir) if args.output_dir else None,
    )

    if result.error:
        print(f"\nERROR: {result.error}", file=sys.stderr)
        sys.exit(1)

    print(f"\nER Diagram generated successfully!")
    print(f"  Mermaid ERD : {result.mmd_path}")
    print(f"  Lineage     : {result.lineage_path}")
    print(f"  Entities    : {result.entity_count}")
    print(f"  Relationships: {result.relationship_count}")
