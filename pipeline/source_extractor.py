"""
pipeline/source_extractor.py

Convert single-file pipeline outputs into SchemaSource dicts for schema matching.
"""

from __future__ import annotations

from typing import Any, Dict, List

from pipeline.logger import get_logger

logger = get_logger(__name__)


def _columns_from_profiles(column_profiles: List[dict]) -> List[dict]:
    if not isinstance(column_profiles, list):
        logger.warning(f"column_profiles is not a list: {type(column_profiles).__name__}")
        return []

    columns = []
    for cp in column_profiles:
        if not isinstance(cp, dict):
            logger.warning(f"Skipping invalid column profile entry (not a dict): {cp!r}")
            continue
        col_name = cp.get("column_name")
        if not col_name:
            logger.warning(f"Skipping column profile with missing 'column_name': {cp!r}")
            continue
        columns.append({
            "name": col_name,
            "inferred_data_type": cp.get("inferred_data_type", "unknown"),
            "raw_type": cp.get("raw_type", "unknown"),
            "possible_primary_key": cp.get("possible_primary_key", False),
            "sample_values": cp.get("sample_values", []) or [],
        })
    return columns


def pipeline_result_to_sources(
    pipeline_result: dict,
    *,
    file_index: int = 0,
) -> List[dict]:
    """
    Extract one or more SchemaSource-compatible dicts from a CSV or DDL pipeline result.

    Raises ValueError when the pipeline did not produce profiling output.
    """
    if not isinstance(pipeline_result, dict):
        logger.warning(f"pipeline_result is not a dict: {type(pipeline_result).__name__} ({pipeline_result!r})")
        return []

    filename = pipeline_result.get("filename", f"source_{file_index}")
    pipeline = pipeline_result.get("pipeline", "unknown")
    profiling = pipeline_result.get("profiling_output")

    if profiling is None:
        raise ValueError(
            f"No profiling_output in pipeline result for '{filename}' "
            f"(status={pipeline_result.get('status')})"
        )

    sources: List[dict] = []

    if pipeline == "csv":
        if not isinstance(profiling, dict):
            logger.error(f"Expected dict for CSV profiling_output, got {type(profiling).__name__} for file '{filename}'")
            return []
        table_name = profiling.get("table_name", filename.rsplit(".", 1)[0])
        columns = _columns_from_profiles(profiling.get("column_profiles", []))
        summary = profiling.get("table_summary") or {}
        schema_only = False
        if isinstance(summary, dict):
            schema_only = summary.get("schema_only", False)
        else:
            logger.warning(f"table_summary in CSV profile for '{filename}' is not a dict: {summary!r}")
        sources.append(
            {
                "source_id": f"{file_index}:{filename}::{table_name}",
                "filename": filename,
                "table_name": table_name,
                "schema_only": schema_only,
                "columns": columns,
            }
        )
        return sources

    if pipeline == "ddl":
        if not isinstance(profiling, list):
            logger.warning(
                f"Expected list for DDL profiling_output, got {type(profiling).__name__} for file '{filename}'. "
                f"Value: {profiling!r}"
            )
            # Try to recover: if it's a dict, treat as a single-element list
            if isinstance(profiling, dict):
                profiling = [profiling]
            else:
                return []

        for tbl_idx, tbl in enumerate(profiling):
            if not isinstance(tbl, dict):
                logger.warning(f"Skipping invalid table profile entry (not a dict) in '{filename}': {tbl!r}")
                continue
            status = tbl.get("status", "success")
            if status != "success":
                logger.info(f"Skipping table '{tbl.get('table_name')}' with status '{status}' in '{filename}'")
                continue
            table_name = tbl.get("table_name", f"table_{tbl_idx}")
            columns = _columns_from_profiles(tbl.get("column_profiles", []))
            summary = tbl.get("table_summary") or {}
            schema_only = True
            if isinstance(summary, dict):
                schema_only = summary.get("schema_only", True)
            else:
                logger.warning(f"table_summary in '{filename}' table '{table_name}' is not a dict: {summary!r}")
            sources.append(
                {
                    "source_id": f"{file_index}:{filename}::{table_name}",
                    "filename": filename,
                    "table_name": table_name,
                    "schema_only": schema_only,
                    "columns": columns,
                }
            )
        return sources

    if pipeline == "mapping_query":
        # Mapping query files describe transformations, not raw tables.
        # They are intentionally excluded from schema matching (which operates
        # on profiled table structures).  Return an empty list so schema
        # matching is simply skipped for this file type rather than crashing.
        return []

    raise ValueError(f"Unsupported pipeline type: {pipeline}")


def merge_pipeline_sources(pipeline_results: List[dict]) -> List[dict]:
    """Flatten multiple pipeline results into a single list of SchemaSource dicts."""
    all_sources: List[dict] = []
    if not isinstance(pipeline_results, list):
        logger.warning(f"pipeline_results is not a list: {type(pipeline_results).__name__}")
        return []
    for idx, result in enumerate(pipeline_results):
        all_sources.extend(pipeline_result_to_sources(result, file_index=idx))
    return all_sources

