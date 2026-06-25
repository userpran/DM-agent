"""
pipeline/mapping_pipeline.py

Mapping Query Pipeline
======================

Dedicated pipeline for SQL SELECT/JOIN mapping query files.

Unlike the CSV/DDL pipelines (which parse + profile), mapping queries
need only metadata extraction — no profiling step is needed because
these files describe *transformations*, not raw data.

Stages
------
  1. PARSE    — ingestion_parsing.mapping_query_parser.parse_mapping_query()
  2. ENRICH   — resolve aliases to real table names, annotate lineage with
                actual table names where possible
  3. PERSIST  — save JSON to output/mapping_metadata/

Public API
----------
  run_mapping_pipeline(content: str, filename: str) -> dict

Response shape
--------------
{
    "pipeline":          "mapping_query",
    "filename":          str,
    "status":            "success" | "error",
    "stages_completed":  [str, ...],
    "error":             null | {"stage": str, "message": str},
    "parse_output":      {
        "source_type":      "mapping_query",
        "statement_count":  int,
        "tables":           [...],
        "joins":            [...],
        "columns":          [...],
        "column_lineage":   [...],   ← for schema matching + AI
        "expressions":      [...]    ← for AI reasoning
    },
    "saved_metadata_path": str | null
}
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from ingestion_parsing.mapping_query_parser import parse_mapping_query
from pipeline.logger import get_logger

logger = get_logger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent
MAPPING_META_DIR: Path = _REPO_ROOT / "output" / "mapping_metadata"


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _error_response(filename: str, stage: str, message: str) -> dict:
    return {
        "pipeline":            "mapping_query",
        "filename":            filename,
        "status":              "error",
        "stages_completed":    [],
        "error":               {"stage": stage, "message": message},
        "parse_output":        None,
        "saved_metadata_path": None,
    }


def _save_metadata(data: dict, filename: str) -> Optional[Path]:
    """Persist parsed mapping metadata to output/mapping_metadata/."""
    try:
        MAPPING_META_DIR.mkdir(parents=True, exist_ok=True)
        stem = Path(filename).stem
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = MAPPING_META_DIR / f"mapping_{stem}_{ts}.json"
        with path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, default=str, ensure_ascii=False)
        logger.info(f"  [mapping_pipeline] saved -> {path.name}  ({path.stat().st_size} bytes)")
        return path
    except OSError as exc:
        logger.warning(f"  [mapping_pipeline] could not save metadata: {exc}")
        return None


def _resolve_aliases(parse_output: dict) -> dict:
    """
    Post-processing: annotate column_lineage entries with the real table names
    by resolving aliases through the tables list.

    E.g. if alias 'A' maps to 'source_customers', then lineage entries with
    source_table='A' get an additional 'source_table_real': 'source_customers'.
    """
    alias_to_table = {
        t["alias"]: t["table"]
        for t in parse_output.get("tables", [])
        if t.get("alias") and t.get("table")
    }

    enriched_lineage = []
    for entry in parse_output.get("column_lineage", []):
        e = dict(entry)
        src_alias = e.get("source_table")
        e["source_table_real"] = alias_to_table.get(src_alias) if src_alias else None
        enriched_lineage.append(e)

    enriched_joins = []
    for j in parse_output.get("joins", []):
        jc = dict(j)
        lt = jc.get("left_table")
        rt = jc.get("right_table")
        jc["left_table_real"]  = alias_to_table.get(lt)  if lt else None
        jc["right_table_real"] = alias_to_table.get(rt) if rt else None
        enriched_joins.append(jc)

    return {
        **parse_output,
        "column_lineage": enriched_lineage,
        "joins":          enriched_joins,
        # Convenience: flat alias map for downstream consumers
        "alias_map":      alias_to_table,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Public pipeline entry point
# ─────────────────────────────────────────────────────────────────────────────

def run_mapping_pipeline(content: str, filename: str = "mapping.sql") -> dict:
    """
    Parse a SQL SELECT/JOIN mapping query and produce metadata for downstream stages.

    Parameters
    ----------
    content  : Raw SQL text of the mapping query file.
    filename : Original filename (used for logging and output naming).

    Returns
    -------
    Pipeline result dict.  parse_output contains tables, joins, columns,
    column_lineage, and expressions — all compatible with the AI Processing
    layer's state schema.
    """
    pipeline_start = time.time()
    stages_done: List[str] = []

    logger.info(f"--- MAPPING PIPELINE START ---  file='{filename}'")

    # ── Stage 1: Parse ────────────────────────────────────────────────────────
    t = time.time()
    logger.info("  [1/2] PARSE — running mapping_query_parser")

    try:
        parsed = parse_mapping_query(content)
    except Exception as exc:
        logger.error(f"  [1/2] PARSE — unexpected exception: {exc}")
        return _error_response(filename, "parse", str(exc))

    if "error" in parsed:
        logger.error(f"  [1/2] PARSE — failed: {parsed['error']}")
        return _error_response(filename, "parse", parsed["error"])

    logger.info(
        f"  [1/2] PARSE — OK  "
        f"tables={len(parsed.get('tables', []))}  "
        f"joins={len(parsed.get('joins', []))}  "
        f"columns={len(parsed.get('columns', []))}  "
        f"lineage={len(parsed.get('column_lineage', []))}  "
        f"expressions={len(parsed.get('expressions', []))}  "
        f"({(time.time() - t) * 1000:.1f}ms)"
    )
    stages_done.append("parse")

    # ── Stage 2: Enrich (alias resolution) ───────────────────────────────────
    t = time.time()
    logger.info("  [2/2] ENRICH — resolving aliases to real table names")

    try:
        enriched = _resolve_aliases(parsed)
    except Exception as exc:
        logger.warning(f"  [2/2] ENRICH — failed (non-fatal): {exc}")
        enriched = parsed   # fall back to raw parse output

    logger.info(
        f"  [2/2] ENRICH — OK  "
        f"alias_map={enriched.get('alias_map', {})}  "
        f"({(time.time() - t) * 1000:.1f}ms)"
    )
    stages_done.append("enrich")

    # ── Persist ───────────────────────────────────────────────────────────────
    saved_path = _save_metadata(enriched, filename)
    if saved_path:
        stages_done.append("persist")

    total_ms = (time.time() - pipeline_start) * 1000
    logger.info(f"--- MAPPING PIPELINE DONE ---  total={total_ms:.1f}ms  stages={stages_done}")

    return {
        "pipeline":            "mapping_query",
        "filename":            filename,
        "status":              "success",
        "stages_completed":    stages_done,
        "error":               None,
        "parse_output":        enriched,
        "saved_metadata_path": str(saved_path) if saved_path else None,
    }
