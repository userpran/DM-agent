"""
pipeline/workflow.py

Full DM-Agent pipeline orchestrator.

Workflow (sequential):
  Stage 1 — PARSE       : csv_parser / ddl_parser / mapping_query_parser
  Stage 2 — PROFILE     : profiling.profiler  (skipped for mapping query files)
  Stage 3 — SCHEMA MATCH: schema_matching.matcher  (skipped for single source)
  Stage 4 — AI PROCESS  : LangGraph StateGraph (4 nodes)
  Stage 5   — EDW GENERATION : edw_generator.build_warehouse_model
  Stage 5.5 — ER DIAGRAM     : er_diagram.generate_er_diagram (Mermaid ERD + lineage report)

Mapping query files (.sql / .psql / .ddl) that contain SELECT statements are
automatically detected and routed through the mapping pipeline instead of DDL.
Their column_lineage, joins, and expressions are forwarded to the AI layer.

Each stage:
  - Is independently timed and logged
  - Records input/output summaries in the execution trace
  - Saves intermediate state to disk
  - Fails gracefully — a stage failure is recorded, subsequent dependent
    stages are skipped, and the partial result is still saved and returned

Public API
----------
  run_full_workflow(files, run_id) -> WorkflowResult

Output
------
  output/ai_results/ai_<run_id>_<timestamp>.json   — full AI + trace output
  output/profiles/profile_<table>.json             — per-table profiling result

Response shape
--------------
  {
    "run_id":              str,
    "overall_status":      "success" | "partial" | "error",
    "stages_completed":    [str, ...],
    "parse_results":       [{...}, ...],
    "profiling_outputs":   [{...}, ...],
    "schema_matches":      {...} | null,
    "ai_output": {
        "entities":        [...],
        "relationships":   [...],
        "business_meaning": {...},
        "canonical_schema": {...},
        "status":          str,
        "errors":          [...]
    },
    "saved_ai_path":       str | null,
    "trace":               {...},      # full execution trace
    "elapsed_ms":          float
  }
"""

from __future__ import annotations
import os
from dotenv import load_dotenv
load_dotenv() # Looks for .env in your root folder automatically
from dataclasses import asdict
import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from edw_generator import build_warehouse_model
from er_diagram import generate_er_diagram

from pipeline.logger import get_logger
from pipeline.workflow_tracer import WorkflowTracer

logger = get_logger(__name__)

# Output directories
_REPO_ROOT = Path(__file__).resolve().parent.parent
AI_RESULTS_DIR: Path = _REPO_ROOT / "output" / "ai_results"
ER_OUTPUT_DIR:  Path = _REPO_ROOT / "output" / "er_diagrams"


# ---------------------------------------------------------------------------
# Intermediate state saver
# ---------------------------------------------------------------------------

def _save_intermediate(
    data: dict,
    stage: str,
    run_id: str,
    output_dir: Path,
) -> Optional[Path]:
    """
    Save intermediate pipeline state to disk after each stage.
    Files are named:  <stage>_<run_id>.json
    Failure is non-fatal — returns None and logs the error.
    """
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / f"{stage}_{run_id}.json"
        with path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, default=str, ensure_ascii=False)
        logger.debug(f"  [workflow] intermediate saved: {path.name}")
        return path
    except OSError as exc:
        logger.warning(f"  [workflow] could not save intermediate '{stage}': {exc}")
        return None


def _save_ai_results(
    payload: dict,
    run_id: str,
    output_dir: Path = AI_RESULTS_DIR,
) -> Optional[Path]:
    """
    Write the final AI result (entities + relationships + business_meaning +
    canonical_schema + trace) to output/ai_results/ai_<run_id>_<ts>.json.
    Returns the saved Path or None on failure.
    """
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = output_dir / f"ai_{run_id}_{ts}.json"
        with path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str, ensure_ascii=False)
        logger.info(f"  [workflow] AI results saved -> {path.name}  ({path.stat().st_size} bytes)")
        return path
    except OSError as exc:
        logger.error(f"  [workflow] failed to save AI results: {exc}")
        return None


# ---------------------------------------------------------------------------
# Stage helpers
# ---------------------------------------------------------------------------

def _detect_file_type(content: Union[bytes, str], filename: str) -> str:
    """
    Determine pipeline type for a file.  SQL-family files (.sql / .ddl / .psql)
    are inspected to decide whether they are DDL (CREATE TABLE) or a mapping
    query (SELECT / JOIN).

    Returns: "csv" | "ddl" | "mapping_query" | "unsupported"
    """
    lower = filename.lower()
    if lower.endswith(".csv"):
        return "csv"
    if lower.endswith((".sql", ".ddl", ".psql")):
        text = content if isinstance(content, str) else content.decode("utf-8", errors="replace")
        # Quick heuristic: if the file has a SELECT before any CREATE TABLE it's a mapping query
        clean = re.sub(r"--[^\n]*", " ", text)
        clean = re.sub(r"/\*.*?\*/", " ", clean, flags=re.DOTALL).upper().strip()
        has_select = bool(re.search(r"\bSELECT\b", clean))
        has_create = bool(re.search(r"\bCREATE\s+TABLE\b", clean))
        if has_select and not has_create:
            return "mapping_query"
        return "ddl"
    return "unsupported"


def _run_parse_stage(
    content: Union[bytes, str],
    filename: str,
    tracer: WorkflowTracer,
    run_id: str,
    inter_dir: Path,
) -> Optional[dict]:
    """
    Stage 1: Parse a single file.

    Routes to the appropriate parser:
      .csv            → csv_parser
      .sql/.ddl/.psql containing CREATE TABLE → ddl_parser
      .sql/.ddl/.psql containing SELECT       → mapping_query_parser

    Returns the raw parse output dict tagged with 'source_type', or None on failure.
    """
    from ingestion_parsing.csv_parser import parse_csv
    from ingestion_parsing.ddl_parser import parse_ddl
    from ingestion_parsing.mapping_query_parser import parse_mapping_query

    pipeline_type = _detect_file_type(content, filename)

    if pipeline_type == "unsupported":
        tracer.skip("parse", reason=f"Unsupported file type: {filename}")
        return None

    input_summary = {
        "filename":   filename,
        "type":       pipeline_type,
        "size_bytes": len(content),
    }

    with tracer.stage("parse", input_summary=input_summary) as st:
        if pipeline_type == "csv":
            if isinstance(content, str):
                content = content.encode("utf-8")
            parsed = parse_csv(content)

        elif pipeline_type == "mapping_query":
            text = content if isinstance(content, str) else content.decode("utf-8")
            parsed = parse_mapping_query(text)

        else:  # ddl
            text = content if isinstance(content, str) else content.decode("utf-8")
            parsed = parse_ddl(text)

        if "error" in parsed:
            st.end("error", error=parsed["error"])
            return None

        st.output_summary = {
            "source_type":   parsed.get("source_type", pipeline_type),
            "table_count":   parsed.get("table_count", len(parsed.get("tables", []))),
            "row_count":     parsed.get("row_count", 0),
            "column_count":  parsed.get("column_count", len(parsed.get("columns", []))),
            "lineage_count": len(parsed.get("column_lineage", [])),
        }
        tracer.note(f"Parsed {filename} ({pipeline_type}) successfully")

    # Save intermediate parse output
    _save_intermediate(parsed, f"parse_{filename.replace('.', '_')}", run_id, inter_dir)
    return parsed


def _run_profile_stage(
    parsed: dict,
    filename: str,
    pipeline_type: str,
    tracer: WorkflowTracer,
    run_id: str,
    inter_dir: Path,
) -> List[dict]:
    """
    Stage 2: Profile all tables from a parse output.
    Returns list of profiling result dicts (one per table).
    """
    from pipeline.adapter import csv_to_profiler_input, ddl_to_profiler_inputs
    from pipeline.persistence import save_profile
    from profiling.profiler import profile_table

    results: List[dict] = []

    with tracer.stage("profile", input_summary={"pipeline": pipeline_type, "filename": filename}) as st:
        # Adapt parse output to profiler input(s)
        if pipeline_type == "csv":
            table_name = filename.rsplit(".", 1)[0] if "." in filename else filename
            inputs = [csv_to_profiler_input(parsed, table_name=table_name)]
        else:
            inputs = ddl_to_profiler_inputs(parsed)

        success_count = 0
        error_count = 0

        for pi in inputs:
            tbl = pi["table_name"]
            try:
                result = profile_table(pi)
                saved = save_profile(result, table_name=tbl, source_file=filename, pipeline=pipeline_type)
                dumped = result.model_dump()
                dumped["status"] = "success"
                dumped["error"] = None
                dumped["_profile_meta"] = {
                    "source_file":    filename,
                    "pipeline":       pipeline_type,
                    "saved_path":     str(saved) if saved else None,
                }
                results.append(dumped)
                success_count += 1
                logger.info(f"  [workflow] profiled '{tbl}'  cols={len(result.column_profiles)}")
            except Exception as exc:
                logger.error(f"  [workflow] profile failed for '{tbl}': {exc}")
                tracer.note(f"Profile error: {tbl} — {exc}")
                error_count += 1

        st.output_summary = {
            "tables_profiled": success_count,
            "tables_failed":   error_count,
        }
        if success_count == 0:
            st.end("error", error=f"All {error_count} table(s) failed to profile")

    if results:
        _save_intermediate(
            {"profiling_outputs": results},
            f"profile_{filename.replace('.', '_')}", run_id, inter_dir
        )

    return results


def _run_schema_match_stage(
    all_profiling_outputs: List[dict],
    analyze_results: List[dict],
    tracer: WorkflowTracer,
    run_id: str,
    inter_dir: Path,
) -> Optional[dict]:
    """
    Stage 3: Schema matching across all sources.
    Skipped if < 2 sources were successfully profiled.
    Returns match result dict, or None if skipped/failed.
    """
    from pipeline.source_extractor import merge_pipeline_sources
    from schema_matching.matcher import match_schemas

    total_tables = len(all_profiling_outputs)

    if total_tables < 2:
        tracer.skip(
            "schema_match",
            reason=f"Only {total_tables} table(s) profiled — need >= 2 for matching",
        )
        logger.info(f"  [workflow] schema match skipped ({total_tables} table(s))")
        return None

    with tracer.stage("schema_match", input_summary={"source_count": len(analyze_results)}) as st:
        try:
            sources = merge_pipeline_sources(analyze_results)
            match_result = match_schemas(sources)
            matched = match_result.model_dump()

            st.output_summary = {
                "tables_matched":    matched.get("summary", {}).get("tables_matched", 0),
                "columns_matched":   matched.get("summary", {}).get("columns_matched", 0),
                "merge_suggestions": matched.get("summary", {}).get("merge_suggestions_count", 0),
            }
            tracer.note(f"Matched {len(sources)} sources")

        except Exception as exc:
            logger.error(f"  [workflow] schema match failed: {exc}")
            st.end("error", error=str(exc))
            return None

    _save_intermediate(matched, f"schema_match", run_id, inter_dir)
    return matched

def _summarise_for_ai(profiling_outputs: list, max_cols_per_table: int = 20) -> list:
    """Truncate profiling data to reduce token usage before sending to LLM."""
    summarised = []
    for po in profiling_outputs:
        cols = po.get("column_profiles", [])
        summarised.append({
            "table_name":    po.get("table_name"),
            "column_count":  po.get("table_summary", {}).get("column_count", 0),
            "pk_candidates": po.get("table_summary", {}).get("pk_candidates", []),
            "column_profiles": cols[:max_cols_per_table],
            "truncated":     len(cols) > max_cols_per_table
        })
    return summarised

def _run_ai_stage(
    profiling_outputs: List[dict],
    schema_matches: Optional[dict],
    parsed_schemas: List[dict],
    tracer: WorkflowTracer,
    run_id: str,
    inter_dir: Path,
) -> dict:
    """
    Stage 4: LangGraph AI processing (4 nodes sequential).
    Always returns a dict — never raises.
    """
    from ai_processing.graph import run_ai_pipeline

    
    node_names = [
        "entity_extraction_node",
        "relationship_mapping_node",
        "schema_reasoning_node",
        "canonical_schema_node",
    ]

    with tracer.stage("ai_processing", input_summary={
        "profiling_outputs": len(profiling_outputs),
        "schema_matches": schema_matches is not None,
        "nodes": node_names,
    }) as st:

        logger.info("  [workflow] starting LangGraph AI pipeline")
        logger.info(f"  [workflow] graph: {' -> '.join(node_names)}")


        summarised_profiling = _summarise_for_ai(profiling_outputs, max_cols_per_table=10)
        logger.debug(f"  [workflow] profiling truncated for AI: {len(profiling_outputs)} table(s), max 20 cols each")  

        ai_result = run_ai_pipeline(
         profiling_outputs=summarised_profiling, 
         schema_matches=schema_matches,
         parsed_schemas=parsed_schemas,
    )

        ai_status = ai_result.get("status", "error")
        entities  = ai_result.get("entities", [])
        rels      = ai_result.get("relationships", [])
        ai_errors = ai_result.get("errors", [])
        metadata  = ai_result.get("metadata", [])

        st.output_summary = {
            "status":            ai_status,
            "entities_found":    len(entities),
            "relationships_found": len(rels),
            "nodes_completed":   ai_result.get("stages_completed", []),
            "ai_errors":         len(ai_errors),
            "total_llm_ms":      sum(m.get("elapsed_ms", 0) for m in metadata),
        }

        if ai_status == "error" and not entities and not rels:
            st.end("error", error=f"{len(ai_errors)} AI node error(s)")
        elif ai_errors:
            st.end("success")   # partial is still recorded as success at stage level
            tracer.note(f"AI completed with {len(ai_errors)} node warning(s)")

        # Log node-by-node execution trace
        for m in metadata:
            node = m.get("node", "?")
            elapsed = m.get("elapsed_ms", 0)
            model = m.get("model", "?")
            logger.info(f"  [workflow]   node={node:<35} elapsed={elapsed:.1f}ms  model={model}")

    return ai_result

# ---------------------------------------------------------------------------
# Stage 5 — EDW MODEL GENERATION
# ---------------------------------------------------------------------------

def _run_edw_stage(
    ai_output: dict,
    tracer: WorkflowTracer,
    run_id: str,
    inter_dir: Path,
):
    """
    Stage 5: Enterprise Data Warehouse Model Generation.

    Converts the Canonical Schema produced by the AI stage into a
    WarehouseModel. The WarehouseModel is saved as an intermediate
    artifact and returned for downstream stages.
    """

    with tracer.stage(
        "edw_generation",
        input_summary={
            "canonical_schema_available": bool(
                ai_output.get("canonical_schema")
            ),
        },
    ) as st:

        logger.info("  [workflow] starting EDW model generation")

        canonical_schema = ai_output.get("canonical_schema")

        if not canonical_schema:
            logger.warning(
                "  [workflow] canonical schema unavailable - skipping EDW generation"
            )

            st.output_summary = {
                "dimensions": 0,
                "facts": 0,
                "relationships": 0,
            }

            return None

        warehouse_model = build_warehouse_model(
            canonical_schema,
            fallback_relationships=ai_output.get("relationships"),
        )
        
        warehouse_model_dict = asdict(
            warehouse_model
        )
        
        _save_intermediate(
            warehouse_model_dict,
            "warehouse_model",
            run_id,
            inter_dir,
        )

        st.output_summary = {
            "dimensions": len(warehouse_model.dimensions),
            "facts": len(warehouse_model.facts),
            "relationships": len(warehouse_model.relationships),
        }

        logger.info(
            f"  [workflow] EDW generation complete: "
            f"(dimensions={len(warehouse_model.dimensions)}, "
            f"facts={len(warehouse_model.facts)}, "
            f"relationships={len(warehouse_model.relationships)})"
        )

        return warehouse_model


# ---------------------------------------------------------------------------
# Stage 5.2 — DDL SCRIPT GENERATION
# ---------------------------------------------------------------------------

def _run_ddl_stage(
    warehouse_model,
    tracer: WorkflowTracer,
    run_id: str,
):
    with tracer.stage(
        "ddl_generation",
        input_summary={
            "warehouse_model_available": warehouse_model is not None,
        },
    ) as st:
        logger.info("  [STAGE 5.2] DDL SCRIPT GENERATION")
        if warehouse_model is None:
            st.output_summary = {"saved_file_path": None}
            return None

        try:
            from pipeline.ddl_generator import generate_ddl_from_edw, save_ddl
            wm_dict = asdict(warehouse_model)

            # Map the keys to match what ddl_generator expects
            payload_for_ddl = {
                "dimension_tables": wm_dict.get("dimensions", []),
                "fact_tables": wm_dict.get("facts", []),
                "relationships": wm_dict.get("relationships", [])
            }
            
            sql_script = generate_ddl_from_edw(payload_for_ddl)
            saved_file_path = save_ddl(
             sql_script,
             f"output/ddl/generated_edw_schema_{run_id}.sql" 
            )
            
            st.output_summary = {"saved_file_path": saved_file_path}
            logger.info(f"  [workflow] DDL generated and saved to {saved_file_path}")
            return saved_file_path
        except Exception as ddl_err:
            logger.error(f"  [workflow] DDL generation warning: {ddl_err}")
            st.end("error", error=str(ddl_err))
            return None

# ---------------------------------------------------------------------------
# Stage 5.5 — ER DIAGRAM GENERATION
# ---------------------------------------------------------------------------

def _run_er_stage(
    warehouse_model,
    ai_output: dict,
    tracer: "WorkflowTracer",
    run_id: str,
    output_dir: Path,
):
    """
    Stage 5.5: ER Diagram Generation.

    Calls the er_diagram module to produce:
      - output/er_diagrams/<run_id>/er_<run_id>.mmd   (Mermaid ERD)
      - output/er_diagrams/<run_id>/lineage_<run_id>.md (lineage report)

    This stage is fully non-fatal: any error is captured in the returned
    ERDiagramResult.error field and never propagates to the caller.
    """
    with tracer.stage(
        "er_diagram",
        input_summary={
            "warehouse_model_available": warehouse_model is not None,
            "dimensions": len(warehouse_model.dimensions) if warehouse_model else 0,
            "facts":      len(warehouse_model.facts)      if warehouse_model else 0,
        },
    ) as st:
        logger.info("  [STAGE 5.5] ER DIAGRAM GENERATION")

        er_result = generate_er_diagram(
            warehouse_model=warehouse_model,
            ai_output=ai_output,
            run_id=run_id,
            output_dir=output_dir,
        )

        if er_result.error:
            logger.warning(
                f"  [workflow] ER diagram generation warning: {er_result.error}"
            )

        st.output_summary = {
            "mmd_path":          str(er_result.mmd_path) if er_result.mmd_path else None,
            "lineage_path":      str(er_result.lineage_path) if er_result.lineage_path else None,
            "entity_count":      er_result.entity_count,
            "relationship_count": er_result.relationship_count,
            "error":             er_result.error,
        }

        logger.info(
            f"  [workflow] ER diagram complete: "
            f"entities={er_result.entity_count}  "
            f"relationships={er_result.relationship_count}  "
            f"mmd={er_result.mmd_path.name if er_result.mmd_path else 'n/a'}"
        )

        return er_result


# ---------------------------------------------------------------------------
# Main workflow orchestrator
# ---------------------------------------------------------------------------

def run_full_workflow(
    files: List[Tuple[Union[bytes, str], str]],
    run_id: Optional[str] = None,
) -> dict:
    """
    Execute the complete DM-Agent pipeline:
      Parse -> Profile -> Schema Match -> AI Processing -> EDW Generation

    Parameters
    ----------
    files   : List of (content, filename) tuples. Supports .csv, .sql, .ddl.
    run_id  : Optional string ID (auto-generated if not provided).

    Returns
    -------
    JSON-serialisable dict with all stage outputs, execution trace, and paths
    to saved files.

    Saved files
    -----------
    output/ai_results/ai_<run_id>_<ts>.json         — final AI output + trace
    output/ai_results/intermediate/<stage>_<run_id>.json — per-stage snapshots
    output/profiles/profile_<table>.json             — profiling (via persistence.py)
    """
    if not files:
        return {
            "run_id": run_id or "none",
            "overall_status": "error",
            "error": "No files provided",
            "stages_completed": [],
        }

    run_id = run_id or str(uuid.uuid4())[:8]
    filenames = [fn for _, fn in files]
    inter_dir = AI_RESULTS_DIR / "intermediate"

    tracer = WorkflowTracer(run_id=run_id, source_files=filenames)
    t_total = time.time()

    logger.info(f"WORKFLOW START  run_id={run_id}  files={filenames}")
    logger.info("  " + "=" * 60)
    logger.info(
        "  Graph: PARSE -> PROFILE -> SCHEMA_MATCH -> AI_PROCESSING -> EDW_GENERATION"
    )
    logger.info("  " + "=" * 60)

    # Accumulate across all files
    all_parse_results: List[dict] = []
    all_profiling_outputs: List[dict] = []
    all_parsed_schemas: List[dict] = []
    all_mapping_metadata: List[dict] = []  # mapping query outputs (lineage + expressions)
    analyze_results: List[dict] = []       # for source_extractor compatibility

    # =========================================================================
    # STAGES 1 + 2 — Parse and (where applicable) Profile each file
    # =========================================================================
    for content, filename in files:
        pipeline_type = _detect_file_type(content, filename)

        logger.info(f"  [STAGE 1+2] {filename}  type={pipeline_type}")

        # --- Parse ---
        parsed = _run_parse_stage(content, filename, tracer, run_id, inter_dir)
        if parsed is None:
            logger.warning(f"  [workflow] parse failed for '{filename}' — skipping")
            continue

        all_parse_results.append(parsed)

        # ── Mapping query branch: enrich + collect, skip profiling ────────────
        if pipeline_type == "mapping_query" or parsed.get("source_type") == "mapping_query":
            from pipeline.mapping_pipeline import _resolve_aliases
            enriched = _resolve_aliases(parsed)
            all_mapping_metadata.append({
                "filename":       filename,
                "source_type":    "mapping_query",
                "tables":         enriched.get("tables", []),
                "joins":          enriched.get("joins", []),
                "columns":        enriched.get("columns", []),
                "column_lineage": enriched.get("column_lineage", []),
                "expressions":    enriched.get("expressions", []),
                "alias_map":      enriched.get("alias_map", {}),
            })
            _save_intermediate(
                enriched,
                f"mapping_{filename.replace('.', '_')}",
                run_id, inter_dir
            )
            logger.info(
                f"  [workflow] mapping metadata collected from '{filename}'  "
                f"lineage={len(enriched.get('column_lineage', []))}  "
                f"expressions={len(enriched.get('expressions', []))}"
            )
            # Collect for AI parsed_schemas context (as mapping_query type)
            all_parsed_schemas.append({
                "source_type": "mapping_query",
                "filename":    filename,
                "table_count": len(enriched.get("tables", [])),
                "tables":      enriched.get("tables", []),
                "column_lineage": enriched.get("column_lineage", []),
                "expressions":    enriched.get("expressions", []),
            })
            continue  # no profiling for mapping queries

        # ── CSV / DDL branch: profile as before ───────────────────────────────
        # Collect for AI parsed_schemas context
        all_parsed_schemas.append({
            "source_type": pipeline_type,
            "filename":    filename,
            "table_count": parsed.get("table_count", 1),
            "tables":      parsed.get("tables", parsed.get("columns", [])),
        })

        # --- Profile ---
        profiling_results = _run_profile_stage(
            parsed, filename, pipeline_type, tracer, run_id, inter_dir
        )
        all_profiling_outputs.extend(profiling_results)

        # Build analyze_result shape expected by source_extractor
        if pipeline_type == "csv":
            profiling_out = profiling_results[0] if profiling_results else {}
        else:
            profiling_out = profiling_results
        analyze_results.append({
            "pipeline":          pipeline_type,
            "filename":          filename,
            "status":            "success" if profiling_results else "error",
            "stages_completed":  ["parse", "adapt", "profile"],
            "parse_output":      {k: v for k, v in parsed.items() if k != "rows"},
            "profiling_output":  profiling_out,
        })

    # ── Guard: need at least profiling data OR mapping metadata to proceed ───
    if not all_profiling_outputs and not all_mapping_metadata:
        trace = tracer.build(overall_status="error")
        return {
            "run_id":            run_id,
            "overall_status":    "error",
            "error":             (
                "No tables were successfully profiled and no mapping query metadata "
                "was extracted. Please upload at least one .csv, .sql, or .ddl file "
                "containing a CREATE TABLE statement, or a .sql file containing a "
                "SELECT/JOIN mapping query."
            ),
            "stages_completed":  ["parse"],
            "parse_results":     all_parse_results,
            "profiling_outputs": [],
            "mapping_metadata":  None,
            "schema_matches":    None,
            "ai_output":         None,
            "saved_ai_path":     None,
            "trace":             trace,
            "elapsed_ms":        round((time.time() - t_total) * 1000, 1),
        }

    if all_profiling_outputs:
        logger.info(f"  [workflow] {len(all_profiling_outputs)} table(s) profiled")
    else:
        logger.info(
            "  [workflow] 0 tables profiled — proceeding with mapping metadata only "
            f"({len(all_mapping_metadata)} mapping file(s))"
        )

    # =========================================================================
    # STAGE 3 — Schema Matching
    # =========================================================================
    logger.info("  [STAGE 3] SCHEMA MATCH")
    schema_matches = _run_schema_match_stage(
        all_profiling_outputs, analyze_results, tracer, run_id, inter_dir
    )

    # =========================================================================
    # STAGE 4 — AI Processing via LangGraph
    # =========================================================================
    logger.info("  [STAGE 4] AI PROCESSING (LangGraph)")
    if all_mapping_metadata:
        logger.info(
            f"  [workflow] forwarding mapping metadata to AI layer: "
            f"{len(all_mapping_metadata)} mapping file(s)  "
            f"total_lineage={sum(len(m.get('column_lineage', [])) for m in all_mapping_metadata)}"
        )

    # Inject mapping_metadata into parsed_schemas so AI nodes can access lineage
    ai_parsed_schemas = list(all_parsed_schemas)  # copy to avoid mutation
    for mm in all_mapping_metadata:
        # If not already represented in parsed_schemas, add it
        if not any(
            s.get("filename") == mm["filename"] and s.get("source_type") == "mapping_query"
            for s in ai_parsed_schemas
        ):
            ai_parsed_schemas.append(mm)

    ai_output = _run_ai_stage(
        profiling_outputs=all_profiling_outputs,
        schema_matches=schema_matches,
        parsed_schemas=ai_parsed_schemas,
        tracer=tracer,
        run_id=run_id,
        inter_dir=inter_dir,
    )
    # ---------------------------------------------------------------------------
    # Fallback: if AI processing failed to produce a canonical schema, synthesize a
    # minimal schema from profiling outputs so that EDW and DDL stages can proceed.
    # ---------------------------------------------------------------------------
    if not ai_output.get("canonical_schema"):
        logger.warning(
            "AI pipeline did not produce a canonical schema – falling back to a simple generated schema."
        )
        fallback_dimensions = []
        for po in all_profiling_outputs:
            tbl_name = po.get("table_name") or po.get("source_file", "unknown")
            cols = []
            for col in po.get("column_profiles", []):
                col_name = col.get("name")
                col_type = col.get("inferred_type", "string")
                cols.append({"name": col_name, "type": col_type})
            fallback_dimensions.append({"name": tbl_name, "attributes": cols})
        ai_output["canonical_schema"] = {
            "dimensions": fallback_dimensions,
            "facts": [],
            "relationships": [],
        }
        # Mark status as partial to reflect degraded output.
        if ai_output.get("status") != "success":
            ai_output["status"] = "partial"
        else:
            ai_output["status"] = "partial"
    
    
    # =========================================================================
    # STAGE 5 — EDW MODEL GENERATION
    # =========================================================================
    # Call EDW generation without the unsupported 'parsed_schemas' argument.
    warehouse_model = _run_edw_stage(
        ai_output=ai_output,
        tracer=tracer,
        run_id=run_id,
        inter_dir=inter_dir,
    )

    # =========================================================================
    # STAGE 5.2 — DDL GENERATION
    # =========================================================================
    _run_ddl_stage(
     warehouse_model=warehouse_model,
     tracer=tracer,
     run_id=run_id,        # pass it through
)

    # =========================================================================
    # STAGE 5.5 — ER DIAGRAM GENERATION
    # =========================================================================
    er_result = _run_er_stage(
        warehouse_model=warehouse_model,
        ai_output=ai_output,
        tracer=tracer,
        run_id=run_id,
        output_dir=ER_OUTPUT_DIR,
    )

    # =========================================================================
    # Determine overall status
    # =========================================================================
    stage_statuses = {s.status for s in tracer._stages}
    if "error" in stage_statuses:
        overall = "partial"
    else:
        overall = "success"

    if ai_output.get("status") == "error" and not ai_output.get("entities"):
        overall = "partial"

    # =========================================================================
    # Build and save final AI result file
    # =========================================================================
    stages_completed = [
        s.name for s in tracer._stages
        if s.status in ("success", "skipped")
    ]
    trace = tracer.build(overall_status=overall)

    ai_save_payload = {
        "_meta": {
            "run_id":         run_id,
            "saved_at":       datetime.now(timezone.utc).isoformat(),
            "source_files":   filenames,
            "overall_status": overall,
            "schema_version": "1.1",
        },
        # Unified output contract
        "entities":         ai_output.get("entities", []),
        "relationships":    ai_output.get("relationships", []),
        "business_meaning": ai_output.get("business_meaning"),
        "canonical_schema": ai_output.get("canonical_schema"),
        "warehouse_model": (
    asdict(warehouse_model)
    if warehouse_model is not None
    else None
),
        # Supporting data
        "profiling_summary": [
            {
                "table_name":   po.get("table_name"),
                "column_count": po.get("table_summary", {}).get("column_count", 0),
                "row_count":    po.get("table_summary", {}).get("row_count", 0),
                "pk_candidates": po.get("table_summary", {}).get("pk_candidates", []),
            }
            for po in all_profiling_outputs
        ],
        "schema_match_summary": schema_matches.get("summary") if schema_matches else None,
        # Mapping query metadata (column lineage + join graph + expressions)
        "mapping_metadata": all_mapping_metadata if all_mapping_metadata else None,
        # Housekeeping
        "ai_errors":   ai_output.get("errors", []),
        "ai_metadata": ai_output.get("metadata", []),
        "trace":       trace,
    }

    saved_ai_path = _save_ai_results(ai_save_payload, run_id)

    total_ms = round((time.time() - t_total) * 1000, 1)
    logger.info(f"WORKFLOW DONE  run_id={run_id}  status={overall}  elapsed={total_ms:.1f}ms")
    logger.info(f"  Saved: {saved_ai_path.name if saved_ai_path else 'FAILED'}")

    return {
        "run_id":            run_id,
        "overall_status":    overall,
        "stages_completed":  stages_completed,
        "parse_results":     all_parse_results,
        "profiling_outputs": all_profiling_outputs,
        "mapping_metadata":  all_mapping_metadata if all_mapping_metadata else None,
        "schema_matches":    schema_matches,
        "ai_output":         ai_output,
        "warehouse_model":   asdict(warehouse_model) if warehouse_model is not None else None,
        "ddl_path": str(_REPO_ROOT / "output" / "ddl" / f"generated_edw_schema_{run_id}.sql"),
        "er_diagram": {
            "mmd_path":          str(er_result.mmd_path)     if er_result and er_result.mmd_path     else None,
            "lineage_path":      str(er_result.lineage_path) if er_result and er_result.lineage_path else None,
            "entity_count":      er_result.entity_count      if er_result else 0,
            "relationship_count": er_result.relationship_count if er_result else 0,
            "error":             er_result.error             if er_result else "stage not run",
        },
        "saved_ai_path":     str(saved_ai_path) if saved_ai_path else None,
        "trace":             trace,
        "elapsed_ms":        total_ms,
    }
