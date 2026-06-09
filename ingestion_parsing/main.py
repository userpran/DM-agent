#Command to run : uvicorn ingestion_parsing.main:app --reload

from typing import List

from fastapi import FastAPI, UploadFile, File
#import the two parsing modules for CSV metadata and SQL schemas
from ingestion_parsing.csv_parser import parse_csv
from ingestion_parsing.ddl_parser import parse_ddl

# Pipeline orchestration — parse + profile + schema match
from pipeline.runner import run_csv_pipeline, run_ddl_pipeline
from pipeline.match_runner import run_match_pipeline
from pipeline.logger import get_logger
from pipeline.responses import api_error

# AI processing layer (LangGraph)
from ai_processing.graph import run_ai_pipeline

app = FastAPI(title="DM-Agent API", version="0.3.1")

# Module-level logger — appears as 'ingestion_parsing.main' in log output
logger = get_logger(__name__)

# define a maximum file size limit to prevent backend crash from large uploads
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB

#Simple endpoint to confirm backend server is running.
@app.get("/health")
def health():
    logger.debug("Health check requested")
    return {"status": "ok"}

@app.post("/upload")
async def upload_file(file: UploadFile = File(...)):
    filename = file.filename.lower() if file.filename else ""

    #check if filename is valid (not empty or just whitespace)
    if not filename or filename.strip() == "":
        return api_error("No filename detected")

    # reject files that exceed the maximum size limit before reading them into memory
    if file.size and file.size > MAX_FILE_SIZE:
        return api_error("File too large. Maximum allowed size is 10MB.")

    content = await file.read() # Read uploaded file content into memory

    # Double-check after read in case Content-Length header was missing (causes file.size to give None)
    if len(content) > MAX_FILE_SIZE:
        return api_error("File too large. Maximum allowed size is 10MB.")

    logger.info(f"Upload request: '{file.filename}'  size={len(content)} bytes")

    # Route to the appropriate parser based on file extension
    if filename.endswith(".csv"):
        result = parse_csv(content)
    elif filename.endswith(".sql") or filename.endswith(".ddl"):
        result = parse_ddl(content.decode("utf-8"))
    else:
        return api_error(
            "Unsupported file type. Please upload a .csv, .sql, or .ddl file."
        )

    if "error" in result:
        return api_error(result["error"], stage="parse")

    # Omit full row payload from parse-only API responses
    if "rows" in result:
        result = {k: v for k, v in result.items() if k != "rows"}
    return result


# ─────────────────────────────────────────────────────────────────────────────
# /analyze  — parse + profile in one call
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/analyze")
async def analyze_file(file: UploadFile = File(...)):
    """
    Parse the uploaded file and immediately run column-level profiling.

    Returns structured JSON containing:
      - pipeline metadata (status, stages_completed, timing in logs)
      - parse_output  : raw parser output (columns, rows, dtypes)
      - profiling_output : full column profiles + table summary

    Supported file types: .csv  .sql  .ddl
    """
    filename = file.filename.lower() if file.filename else ""

    if not filename or filename.strip() == "":
        logger.warning("Analyze request received with no filename")
        return api_error("No filename detected")

    if file.size and file.size > MAX_FILE_SIZE:
        logger.warning(f"Analyze rejected — file too large: {file.size} bytes")
        return api_error("File too large. Maximum allowed size is 10MB.")

    content = await file.read()

    if len(content) > MAX_FILE_SIZE:
        logger.warning(f"Analyze rejected after read — file too large: {len(content)} bytes")
        return api_error("File too large. Maximum allowed size is 10MB.")

    logger.info(f"Analyze request: '{file.filename}'  size={len(content)} bytes")

    if filename.endswith(".csv"):
        return run_csv_pipeline(content, filename=file.filename)

    elif filename.endswith(".sql") or filename.endswith(".ddl"):
        return run_ddl_pipeline(content.decode("utf-8"), filename=file.filename)

    else:
        return api_error(
            "Unsupported file type. Please upload a .csv, .sql, or .ddl file."
        )


# ─────────────────────────────────────────────────────────────────────────────
# /match  — parse + profile + schema matching across multiple files (3.3 + 3.4)
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/match")
async def match_files(files: List[UploadFile] = File(...)):
    """
    Upload two or more files (.csv, .sql, .ddl). Each file is parsed and profiled,
    then schema matching finds overlapping tables/columns and merge suggestions.
    """
    if len(files) < 2:
        return api_error("At least two files are required for schema matching")

    payloads: List[tuple] = []

    for upload in files:
        filename = (upload.filename or "").lower()
        if not filename.strip():
            return api_error("One or more uploads have no filename")

        if upload.size and upload.size > MAX_FILE_SIZE:
            return api_error(f"File too large: {upload.filename}")

        content = await upload.read()
        if len(content) > MAX_FILE_SIZE:
            return api_error(f"File too large: {upload.filename}")

        if not (
            filename.endswith(".csv")
            or filename.endswith(".sql")
            or filename.endswith(".ddl")
        ):
            return api_error(
                f"Unsupported file type: {upload.filename}. Use .csv, .sql, or .ddl"
            )

        if filename.endswith(".csv"):
            payloads.append((content, upload.filename))
        else:
            payloads.append((content.decode("utf-8"), upload.filename))

    logger.info(f"Match request: {len(payloads)} file(s)")
    return run_match_pipeline(payloads)


# ─────────────────────────────────────────────────────────────────────────────
# /reason  — parse + profile + AI reasoning (entity extraction, relationships,
#            schema quality assessment) via LangGraph + Groq
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/reason")
async def reason_file(file: UploadFile = File(...)):
    """
    Upload a single .csv, .sql, or .ddl file.
    Runs the full parse → profile pipeline, then passes the profiling
    output through the LangGraph AI workflow:

      Stage 1 — entity_extraction_node     : identify domain entities
      Stage 2 — relationship_mapping_node  : map FK / association links
      Stage 3 — schema_reasoning_node      : quality flags + recommendations

    Returns:
      - pipeline metadata (parse + profile result)
      - ai_output: { inferred_entities, inferred_relationships,
                     reasoning_output, errors, metadata }

    Note: Set GROQ_API_KEY to enable real LLM calls.
          Without it the AI nodes return structured placeholder responses.
    """
    filename = file.filename.lower() if file.filename else ""

    if not filename or filename.strip() == "":
        logger.warning("Reason request received with no filename")
        return api_error("No filename detected")

    if file.size and file.size > MAX_FILE_SIZE:
        logger.warning(f"Reason rejected — file too large: {file.size} bytes")
        return api_error("File too large. Maximum allowed size is 10MB.")

    content = await file.read()

    if len(content) > MAX_FILE_SIZE:
        logger.warning(f"Reason rejected after read — file too large: {len(content)} bytes")
        return api_error("File too large. Maximum allowed size is 10MB.")

    logger.info(f"Reason request: '{file.filename}'  size={len(content)} bytes")

    # Step 1 — run normal pipeline to get profiling output
    if filename.endswith(".csv"):
        pipeline_result = run_csv_pipeline(content, filename=file.filename)
    elif filename.endswith(".sql") or filename.endswith(".ddl"):
        pipeline_result = run_ddl_pipeline(content.decode("utf-8"), filename=file.filename)
    else:
        return api_error(
            "Unsupported file type. Please upload a .csv, .sql, or .ddl file."
        )

    if pipeline_result.get("status") == "error":
        return {**pipeline_result, "ai_output": None}

    # Step 2 — extract profiling_output list for the AI layer
    raw_profiling = pipeline_result.get("profiling_output")
    if isinstance(raw_profiling, dict):          # CSV: single table dict
        profiling_list = [raw_profiling]
    elif isinstance(raw_profiling, list):        # DDL: list of table dicts
        profiling_list = [t for t in raw_profiling if t.get("status") == "success"]
    else:
        profiling_list = []

    # Step 3 — run AI processing graph
    ai_output = run_ai_pipeline(
        profiling_outputs=profiling_list,
        schema_matches=None,          # single-file reason has no cross-file matches
        parsed_schemas=[pipeline_result.get("parse_output") or {}],
    )

    return {
        **pipeline_result,
        "ai_output": ai_output,
    }


# -----------------------------------------------------------------------------
# /workflow  — full pipeline: Parse -> Profile -> Schema Match -> AI Processing
# -----------------------------------------------------------------------------

# Import at module level to surface import errors early
from pipeline.workflow import run_full_workflow  # noqa: E402

@app.post("/workflow")
async def run_workflow(files: List[UploadFile] = File(...)):
    """
    **Full DM-Agent Pipeline** — upload one or more files (.csv, .sql, .ddl).

    Executes all four stages sequentially:

    ```
    Stage 1 — PARSE         : extract column names, types, sample rows
    Stage 2 — PROFILE       : null rates, PK candidates, type distributions
    Stage 3 — SCHEMA MATCH  : cross-file fuzzy matching (skipped if 1 file)
    Stage 4 — AI PROCESSING : LangGraph graph (4 nodes)
                                entity_extraction_node
                              → relationship_mapping_node
                              → schema_reasoning_node
                              → canonical_schema_node
    ```

    **Returns:**
    - `entities`        — domain business objects identified by AI
    - `relationships`   — FK/association links between entities
    - `business_meaning`— domain label, summary, quality flags, recommendations
    - `canonical_schema`— normalised, source-agnostic target schema blueprint
    - `trace`           — full execution trace with per-stage timing
    - `saved_ai_path`   — path to saved JSON in output/ai_results/

    **Requires:** `GROQ_API_KEY` in `.env` for real AI reasoning.
    Without it, structured stub responses are returned.
    """
    if not files:
        return api_error("No files provided")

    payloads = []
    for upload in files:
        filename = (upload.filename or "").lower()
        if not filename.strip():
            return api_error("One or more uploads have no filename")

        if upload.size and upload.size > MAX_FILE_SIZE:
            return api_error(f"File too large: {upload.filename}")

        content = await upload.read()
        if len(content) > MAX_FILE_SIZE:
            return api_error(f"File too large after read: {upload.filename}")

        if not (filename.endswith(".csv") or filename.endswith(".sql") or filename.endswith(".ddl")):
            return api_error(f"Unsupported file type: {upload.filename}. Use .csv, .sql, or .ddl")

        if filename.endswith(".csv"):
            payloads.append((content, upload.filename))
        else:
            payloads.append((content.decode("utf-8"), upload.filename))

    logger.info(f"Workflow request: {len(payloads)} file(s) — {[p[1] for p in payloads]}")
    return run_full_workflow(payloads)


@app.get("/workflow/flow")
def get_workflow_flow():
    """
    Returns the graph flow diagram and file structure explanation
    for the full DM-Agent pipeline.
    """
    from pipeline.workflow_tracer import WorkflowTracer
    return {
        "graph_flow": WorkflowTracer.graph_flow(),
        "nodes": [
            {
                "stage": 1,
                "name": "PARSE",
                "module": "ingestion_parsing.csv_parser / ddl_parser",
                "description": "Extracts column names, data types, and sample rows from uploaded files.",
                "output": "parse_output dict with columns, row_count, table_count",
            },
            {
                "stage": 2,
                "name": "PROFILE",
                "module": "profiling.profiler.profile_table()",
                "description": "Computes null rates, uniqueness, PK candidates, and type distributions per column.",
                "output": "ProfilingResult saved to output/profiles/profile_<table>.json",
            },
            {
                "stage": 3,
                "name": "SCHEMA MATCH",
                "module": "schema_matching.matcher.match_schemas()",
                "description": "Fuzzy matches tables and columns across files. Skipped for single-file input.",
                "output": "SchemaMatchingResult with merge suggestions",
            },
            {
                "stage": 4,
                "name": "AI PROCESSING",
                "module": "ai_processing.graph (LangGraph StateGraph)",
                "description": "4-node sequential LangGraph workflow powered by llama-3.1-8b-instant via Groq.",
                "nodes": [
                    {"node": "entity_extraction_node",    "prompt": "entity_extraction v1.1",          "writes": "inferred_entities"},
                    {"node": "relationship_mapping_node", "prompt": "relationship_reasoning v1.1",      "writes": "inferred_relationships"},
                    {"node": "schema_reasoning_node",     "prompt": "combined_analysis v1.1",           "writes": "business_meaning, reasoning_output"},
                    {"node": "canonical_schema_node",     "prompt": "canonical_schema_generation v1.0", "writes": "canonical_schema"},
                ],
                "output": "entities, relationships, business_meaning, canonical_schema",
            },
        ],
        "file_structure": {
            "output/": {
                "profiles/": "profile_<table>.json — per-table profiling results (Stage 2)",
                "ai_results/": {
                    "ai_<run_id>_<timestamp>.json": "Full AI output + execution trace (Stage 4)",
                    "intermediate/": {
                        "parse_<file>_<run_id>.json":        "Stage 1 snapshot",
                        "profile_<file>_<run_id>.json":      "Stage 2 snapshot",
                        "schema_match_<run_id>.json":        "Stage 3 snapshot",
                    },
                },
            },
            "ai_processing/": {
                "state.py":       "AIProcessingState TypedDict — shared state across all 4 LangGraph nodes",
                "graph.py":       "build_graph() — compiles the StateGraph; run_ai_pipeline() entry point",
                "nodes.py":       "4 node functions — each reads state, calls LLM, writes output back",
                "prompts.py":     "4 PromptTemplate objects + PROMPT_REGISTRY + format_* helpers",
                "groq_client.py": "get_groq_client() factory; call_llm() with retry+timeout+JSON parsing",
            },
            "pipeline/": {
                "workflow.py":        "run_full_workflow() — 4-stage orchestrator (THIS FILE IS THE ENTRY POINT)",
                "workflow_tracer.py": "WorkflowTracer — per-stage timing + execution trace builder",
                "runner.py":          "run_csv_pipeline() / run_ddl_pipeline() — Stages 1+2 helpers",
                "match_runner.py":    "run_match_pipeline() — Stage 3 standalone helper",
                "persistence.py":     "save_profile() / load_profile() — disk I/O for profiling outputs",
                "adapter.py":         "csv_to_profiler_input() / ddl_to_profiler_inputs() — data shape adapters",
                "logger.py":          "get_logger() — unified logging across all modules",
            },
        },
    }

