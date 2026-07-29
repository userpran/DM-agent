"""
er_diagram/er_generator.py

Stage 5.5 orchestrator — ER Diagram Generator.

Accepts a live WarehouseModel + the raw ai_output dict and writes two files:

    output/er_diagrams/<run_id>/er_<run_id>.mmd      — Mermaid ERD text
    output/er_diagrams/<run_id>/lineage_<run_id>.md   — Source lineage report

Returns an ERDiagramResult dataclass.  Never raises — all errors are caught,
logged, and surfaced in the result's error field so the pipeline can continue.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Tuple

from edw_generator.models import WarehouseModel
from er_diagram import mermaid_renderer, lineage_report

logger = logging.getLogger(__name__)

# Default output root (resolved relative to this file's repo root)
_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_OUTPUT_DIR = _REPO_ROOT / "output" / "er_diagrams"


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------

@dataclass
class ERDiagramResult:
    """
    Outcome of one ER diagram generation run.

    All path fields are None when that output could not be written.
    mermaid_text is always populated when the render succeeded,
    even if the file write failed, so callers can still consume the string.
    """
    run_id: str

    mmd_path: Optional[Path] = None
    lineage_path: Optional[Path] = None

    mermaid_text: Optional[str] = None

    entity_count: int = 0
    relationship_count: int = 0

    # Error message if something went wrong (non-fatal)
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Confidence map builder
# ---------------------------------------------------------------------------

def _normalise_via(via) -> str:
    if via is None:
        return ""
    v = str(via).strip()
    if v.lower() in ("none", "null", ""):
        return ""
    return v


def _build_confidence_map(
    ai_output: dict,
) -> Dict[Tuple[str, str, str], float]:
    """
    Build a (from_entity, to_entity, via_column) → confidence lookup from the
    raw ai_output relationships list.

    The WarehouseModel.Relationship does not carry confidence (it was stripped
    during EDW generation).  We reconstruct the map here and pass it to both
    renderers so they share a single source of truth.
    """
    cmap: Dict[Tuple[str, str, str], float] = {}
    for rel in ai_output.get("relationships", []):
        from_e = rel.get("from_entity", "")
        to_e   = rel.get("to_entity", "")
        via    = _normalise_via(rel.get("via_column"))
        conf   = float(rel.get("confidence", 1.0))
        cmap[(from_e, to_e, via)] = conf
        # Also index without via_column so fuzzy lookup works
        if (from_e, to_e, "") not in cmap:
            cmap[(from_e, to_e, "")] = conf
    return cmap


# ---------------------------------------------------------------------------
# File writers (non-fatal)
# ---------------------------------------------------------------------------

def _write_file(path: Path, content: str) -> Optional[Path]:
    """Write text to path; return path on success, None on failure."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        logger.info(f"  [er_diagram] written: {path.name}  ({path.stat().st_size} bytes)")
        return path
    except OSError as exc:
        logger.error(f"  [er_diagram] failed to write {path.name}: {exc}")
        return None


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def generate_er_diagram(
    warehouse_model: Optional[WarehouseModel],
    ai_output: dict,
    run_id: str,
    output_dir: Optional[Path] = None,
) -> ERDiagramResult:
    """
    Generate Mermaid ERD and lineage report from a WarehouseModel.

    Parameters
    ----------
    warehouse_model : WarehouseModel from edw_generator.  If None (e.g. the
                      EDW stage was skipped), returns an empty result with an
                      error message.
    ai_output       : Raw AI stage output dict — used for confidence scores,
                      business meaning, domain, data quality flags.
    run_id          : Pipeline run identifier, used in filenames.
    output_dir      : Root directory for er_diagrams output.
                      Defaults to output/er_diagrams/ under the repo root.

    Returns
    -------
    ERDiagramResult — paths to written files, mermaid text, entity/rel counts.
    """
    result = ERDiagramResult(run_id=run_id)

    # Guard: nothing to render
    if warehouse_model is None:
        logger.warning("  [er_diagram] warehouse_model is None — skipping ER generation")
        result.error = "warehouse_model unavailable"
        return result

    out_dir = (output_dir or _DEFAULT_OUTPUT_DIR) / run_id

    try:
        # ── Build confidence map once, shared by both renderers ───────────
        confidence_map = _build_confidence_map(ai_output)

        # ── Mermaid ERD ───────────────────────────────────────────────────
        logger.info("  [er_diagram] rendering Mermaid ERD …")
        mmd_text = mermaid_renderer.render(
            model=warehouse_model,
            confidence_map=confidence_map,
        )
        result.mermaid_text = mmd_text

        mmd_path = _write_file(
            out_dir / f"er_{run_id}.mmd",
            mmd_text,
        )
        result.mmd_path = mmd_path

        # ── Lineage report ────────────────────────────────────────────────
        logger.info("  [er_diagram] rendering lineage report …")
        lineage_text = lineage_report.render(
            model=warehouse_model,
            ai_output=ai_output,
            run_id=run_id,
            confidence_map=confidence_map,
        )
        lineage_path = _write_file(
            out_dir / f"lineage_{run_id}.md",
            lineage_text,
        )
        result.lineage_path = lineage_path

        # ── Counts ────────────────────────────────────────────────────────
        result.entity_count = (
            len(warehouse_model.dimensions) + len(warehouse_model.facts)
        )
        result.relationship_count = len(warehouse_model.relationships)

        logger.info(
            f"  [er_diagram] done — "
            f"entities={result.entity_count}  "
            f"relationships={result.relationship_count}"
        )

    except Exception as exc:  # pylint: disable=broad-except
        logger.exception(f"  [er_diagram] unexpected error: {exc}")
        result.error = str(exc)

    return result
