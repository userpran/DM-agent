# From project root
#streamlit run app.py  
import streamlit as st
# import streamlit_mermaid removed – using native HTML rendering
import requests

API_BASE_URL = "http://127.0.0.1:8000"

st.title("DM-Agent Frontend")
st.write("Upload your database files (.csv, .sql, .ddl, .psql) to run the full workflow pipeline.")

# File uploader allowing multiple files
uploaded_files = st.file_uploader(
    "Choose database files", 
    type=["csv", "sql", "ddl", "psql"], 
    accept_multiple_files=True
)

with st.sidebar:
    st.header("System Status")
    try:
        h = requests.get(f"{API_BASE_URL}/health", timeout=2)
        if h.status_code == 200:
            st.success("Backend: Online")
        else:
            st.error("Backend: Error")
    except Exception:
        st.error("Backend: Offline : run uvicorn first")

if uploaded_files:
    if st.button("Run Full Workflow"):
        with st.spinner("Executing pipeline (Parse -> Profile -> Match -> AI -> EDW -> DDL -> ER)..."):
            # Build multipart form-data payload for /workflow
            files_payload = []
            for file in uploaded_files:
                files_payload.append(("files", (file.name, file.getvalue(), file.type or "application/octet-stream")))

            try:
                # Call the unified /workflow endpoint
                response = requests.post(f"{API_BASE_URL}/workflow", files=files_payload)
                
                if response.status_code == 200:
                    result = response.json()
                    st.session_state["pipeline_result"] = result
                    st.success(f"Workflow completed with status: {result.get('overall_status')}")
                else:
                    st.error(f"API Error ({response.status_code}): {response.text}")
            except Exception as exc:
                st.error(f"Connection failed: {exc}")

# Display results if available in session state
if "pipeline_result" in st.session_state:
    pipeline_result = st.session_state["pipeline_result"]
    
    st.subheader("Pipeline Execution Summary")
    st.json({
        "run_id": pipeline_result.get("run_id"),
        "overall_status": pipeline_result.get("overall_status"),
        "stages_completed": pipeline_result.get("stages_completed"),
        "elapsed_ms": pipeline_result.get("elapsed_ms")
    })

    tab1, tab2 = st.tabs(["Generated SQL DDL", "ER Diagram & Lineage"])

    # Tab 1 — Read DDL from the saved file path returned by the workflow
    with tab1:
        st.markdown("### Enterprise Data Warehouse DDL")
        
        # Look for saved path inside output summary or construct fallback search
        er_info = pipeline_result.get("er_diagram", {})
        run_id = pipeline_result.get("run_id")
        
        # Construct path matching your backend output pattern
        ddl_path = pipeline_result.get("ddl_path")
        if not ddl_path:
            st.warning("DDL path not returned by backend — pipeline may not have reached DDL stage.")
        else:
            try:
              with open(ddl_path, "r", encoding="utf-8") as f:
                 sql_script = f.read()
              st.code(sql_script, language="sql")
              st.download_button("Download DDL Script", sql_script, file_name=f"edw_schema_{run_id}.sql", mime="text/plain")
            except FileNotFoundError:
              st.warning(f"DDL file not found at: {ddl_path}")
        

    # Tab 2 — Read actual Mermaid (.mmd) file content
    with tab2:
        st.markdown("### Mermaid Entity Relationship Diagram")
        er_path = er_info.get("mmd_path")
        
        if er_path:
            try:
                # Read the Mermaid file, normalize line endings
                with open(er_path, "r", encoding="utf-8") as f:
                    mermaid_raw = f.read()
                mermaid_diagram_str = mermaid_raw.replace("\r", "")
                # Show raw Mermaid source for reference
                st.code(mermaid_diagram_str, language="mermaid")
                st.markdown("#### Diagram Render Preview")
                # Render using Mermaid.js via an HTML iframe component
                try:
                    from er_diagram.utils import render_mermaid_html
                    html = render_mermaid_html(mermaid_diagram_str)
                    st.components.v1.html(html, height=800, scrolling=True)
                except Exception as render_err:
                    st.warning(f"Mermaid rendering failed: {render_err}")
                    st.caption("You may need to install the `streamlit-mermaid` package or check the HTML renderer.")
            except FileNotFoundError:
                st.warning(f"Mermaid file not found at: {er_path}")
        else:
            st.info("No ER diagram path recorded in workflow output.")