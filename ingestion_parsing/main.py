#Command to run : uvicorn ingestion_parsing.main:app --reload
from dotenv import load_dotenv
load_dotenv()
from typing import List, Optional
import json
from fastapi import FastAPI, UploadFile, File
#import the two parsing modules for CSV metadata and SQL schemas
from ingestion_parsing.csv_parser import parse_csv
from ingestion_parsing.ddl_parser import parse_ddl

# Pipeline orchestration — parse + profile + schema match
from pipeline.runner import run_csv_pipeline, run_ddl_pipeline
from pipeline.match_runner import run_match_pipeline
from pipeline.logger import get_logger
from pipeline.responses import api_error
from pipeline.ddl_generator import generate_ddl_from_edw, save_ddl
from pipeline.workflow import run_full_workflow
from pathlib import Path
from er_diagram.offline import render_from_json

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

    elif filename.endswith(".sql") or filename.endswith(".ddl") or filename.endswith(".psql"):
        return run_ddl_pipeline(content.decode("utf-8"), filename=file.filename)

    else:
        return api_error(
            "Unsupported file type. Please upload a .csv, .sql, or .ddl file."
        )


# ─────────────────────────────────────────────────────────────────────────────
# /match  — parse + profile + schema matching across multiple files (3.3 + 3.4)
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/match")
async def match_files(
    files: List[UploadFile] = File(...),
):
    raw_uploads = [f for f in files if f and f.filename]
    if len(raw_uploads) < 2:
        return api_error("At least two files are required for schema matching")

    payloads: List[tuple] = []

    for upload in raw_uploads:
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
            or filename.endswith(".psql")
        ):
            return api_error(
                f"Unsupported file type: {upload.filename}. Use .csv, .sql, .ddl, or .psql"
            )

        if filename.endswith(".csv"):
            payloads.append((content, upload.filename))
        else:
            payloads.append((content.decode("utf-8"), upload.filename))

    logger.info(f"Match request: {len(payloads)} file(s)")
    return run_match_pipeline(payloads)



@app.post("/generate-ddl")
async def generate_ddl_endpoint(file: UploadFile = File(...)):
    """
    Upload an EDW JSON file (.json) directly in Swagger UI.
    Generates PostgreSQL DDL and saves the .sql output file to disk.
    """
    if not file.filename.endswith(".json"):
        return api_error("Unsupported file type. Please upload a .json file.", stage="ddl_generation")

    try:
        await file.seek(0)  # Reset file cursor before reading!
        content = await file.read()
        payload = json.loads(content.decode("utf-8"))

        edw_model = (
            payload.get("edw_model")
            or payload.get("edw_result")
            or (payload.get("ai_results") or {}).get("edw_model")
            or payload
        )

        sql_script = generate_ddl_from_edw(edw_model)
        
        # Save output file
        saved_file_path = save_ddl(sql_script, "output/generated_edw_schema.sql")

        return {
            "status": "success",
            "stage": "ddl_generation",
            "uploaded_filename": file.filename,
            "saved_file_path": saved_file_path,
            "sql_ddl": sql_script
        }

    except Exception as exc:
        logger.error(f"DDL Generation failed: {exc}")
        return api_error(f"Could not generate DDL: {str(exc)}", stage="ddl_generation")
    

@app.post("/workflow")
async def run_workflow_endpoint(
    files: List[UploadFile] = File(..., description="Source files (.csv, .sql, .ddl, .psql)"),
):
    
    """
    Execute the complete DM-Agent pipeline:
    Parse -> Profile -> Schema Match -> AI Processing -> EDW Generation -> ER Diagram Generation.
    """
    raw_uploads = [f for f in files if f and f.filename]

    if len(raw_uploads) < 2:
        return api_error("At least two files are required for the full workflow")

    payloads: List[tuple] = []
    for upload in raw_uploads:
        filename = (upload.filename or "").lower()
        if not filename.strip():
            return api_error("One or more uploads have no filename")

        if upload.size and upload.size > MAX_FILE_SIZE:
            return api_error(f"File too large: {upload.filename}")

        content = await upload.read()
        if len(content) > MAX_FILE_SIZE:
            return api_error(f"File too large: {upload.filename}")

        if not filename.endswith((".csv", ".sql", ".ddl", ".psql")):
            return api_error(f"Unsupported file type: {upload.filename}")

        if filename.endswith(".csv"):
            payloads.append((content, upload.filename))
        else:
            payloads.append((content.decode("utf-8"), upload.filename))

    logger.info(f"Full workflow request: {len(payloads)} file(s)")
    return run_full_workflow(payloads)


@app.post("/generate-er")
async def generate_er_endpoint(file: UploadFile = File(...)):
    """
    Upload a saved ai_results JSON file to generate Mermaid ERD (.mmd) 
    and Markdown lineage reports (.md) offline.
    """
    if not file.filename.endswith(".json"):
        return api_error("Unsupported file type. Please upload a .json file.", stage="er_generation")

    try:
        content = await file.read()
        temp_json_path = Path(f"output/temp_{file.filename}")
        temp_json_path.parent.mkdir(parents=True, exist_ok=True)
        temp_json_path.write_bytes(content)

        result = render_from_json(temp_json_path)

        if temp_json_path.exists():
            temp_json_path.unlink()

        if result.error:
            return api_error(result.error, stage="er_generation")

        return {
            "status": "success",
            "stage": "er_generation",
            "run_id": result.run_id,
            "mmd_path": str(result.mmd_path) if result.mmd_path else None,
            "lineage_path": str(result.lineage_path) if result.lineage_path else None,
            "entity_count": result.entity_count,
            "relationship_count": result.relationship_count,
            "mermaid_text": result.mermaid_text
        }

    except Exception as exc:
        logger.error(f"ER Generation failed: {exc}")
        return api_error(f"Could not generate ER diagram: {str(exc)}", stage="er_generation")