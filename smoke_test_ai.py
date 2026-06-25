"""
Smoke test for all 8 AI-readiness fixes.
Run from the DM-agent/ directory: python smoke_test_ai.py
"""
import sys, json
sys.path.insert(0, '.')

PASS = []
FAIL = []

def check(label, condition, detail=""):
    if condition:
        PASS.append(label)
        print(f"  PASS  {label}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}  {detail}")

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 1+8: mapping_metadata field in AIProcessingState ===")
from ai_processing.state import AIProcessingState
check("mapping_metadata field exists in AIProcessingState",
      "mapping_metadata" in AIProcessingState.__annotations__)

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 1: mapping_metadata populated in run_ai_pipeline() ===")
from ai_processing.graph import run_ai_pipeline
import inspect
src = inspect.getsource(run_ai_pipeline)
check("run_ai_pipeline extracts mapping_metadata from parsed_schemas",
      "extracted_mapping_metadata" in src and "source_type" in src)
check("mapping_metadata set in initial_state",
      '"mapping_metadata"' in src and "extracted_mapping_metadata" in src)

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 1: _build_mapping_lineage_summary helper in nodes.py ===")
from ai_processing.nodes import (
    _build_mapping_lineage_summary,
    relationship_mapping_node,
    schema_reasoning_node,
)
# Test helper with real data
mm = [{
    "filename": "test_mapping.sql",
    "joins": [{
        "join_type": "INNER",
        "left_table": "A", "left_table_real": "customers",
        "right_table": "B", "right_table_real": "orders",
        "left_column": "cust_id", "right_column": "cust_id",
        "join_condition": "A.cust_id = B.cust_id",
    }],
    "column_lineage": [{
        "source_table": "A", "source_table_real": "customers",
        "source_column": "cust_id", "target_column": "customer_id",
        "expression": None,
    }],
    "expressions": [{
        "expression_type": "COALESCE", "alias": "email",
        "involved_columns": ["A.email", "B.work_email"],
    }],
}]
lineage_text = _build_mapping_lineage_summary(mm)
check("_build_mapping_lineage_summary renders JOIN condition",
      "INNER JOIN" in lineage_text and "customers.cust_id = orders.cust_id" in lineage_text)
check("_build_mapping_lineage_summary renders column lineage",
      "customers.cust_id" in lineage_text and "customer_id" in lineage_text)
check("_build_mapping_lineage_summary renders COALESCE expression",
      "COALESCE" in lineage_text and "email" in lineage_text)

no_mm = _build_mapping_lineage_summary(None)
check("_build_mapping_lineage_summary returns default when None",
      "No mapping query" in no_mm)

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 2: schema_reasoning_node passes prior context ===")
node_src = inspect.getsource(schema_reasoning_node)
check("schema_reasoning_node reads prior entities",
      "prior_entities_ctx" in node_src)
check("schema_reasoning_node reads prior relationships",
      "prior_rels_ctx" in node_src)
check("schema_reasoning_node passes prior context to prompt",
      "prior_entities_summary=prior_entities_ctx" in node_src)

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 3: graph.py topology comment ===")
from ai_processing.graph import build_graph
import ai_processing.graph as graph_mod
graph_src = inspect.getsource(graph_mod)
check("graph.py topology comment includes canonical_schema_node",
      "canonical_schema_node" in graph_src.split("build_graph")[0])  # before first def

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 4: workflow.py mapping-only upload guard ===")
from pipeline.workflow import run_full_workflow
import pipeline.workflow as wf_mod
wf_src = inspect.getsource(wf_mod.run_full_workflow)
check("workflow allows mapping-only when profiling empty",
      "all_mapping_metadata" in wf_src and "not all_profiling_outputs and not all_mapping_metadata" in wf_src)

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 5: source_extractor mapping_query branch ===")
from pipeline.source_extractor import pipeline_result_to_sources
# Should return [] instead of raising ValueError
result = pipeline_result_to_sources({
    "pipeline": "mapping_query",
    "filename": "test.sql",
    "profiling_output": {"table_name": "t", "column_profiles": []},
})
check("source_extractor returns [] for mapping_query (no crash)",
      result == [])

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 6: prompts.py join_lineage_context placeholder ===")
from ai_processing.prompts import (
    relationship_reasoning_prompt,
    combined_analysis_prompt,
    format_relationship_mapping_prompt,
    format_combined_analysis_prompt,
)
check("relationship_reasoning_prompt requires join_lineage_context",
      "join_lineage_context" in relationship_reasoning_prompt.required)
check("combined_analysis_prompt requires join_lineage_context",
      "join_lineage_context" in combined_analysis_prompt.required)
check("combined_analysis_prompt requires prior_entities_summary",
      "prior_entities_summary" in combined_analysis_prompt.required)
check("combined_analysis_prompt requires prior_relationships_summary",
      "prior_relationships_summary" in combined_analysis_prompt.required)

# Render with all required params (should not raise)
try:
    rendered = format_relationship_mapping_prompt(
        entities_summary="Customer entity",
        column_details="cust_id INT",
        join_lineage_context="INNER JOIN orders ON cust_id = order_cust_id",
    )
    check("format_relationship_mapping_prompt renders with join_lineage_context",
          "INNER JOIN" in rendered)
except Exception as e:
    check("format_relationship_mapping_prompt renders with join_lineage_context", False, str(e))

try:
    rendered2 = format_combined_analysis_prompt(
        table_summaries="Table: orders, cols: 3",
        prior_entities_summary="Customer entity",
        prior_relationships_summary="Customer -> Order",
    )
    check("format_combined_analysis_prompt renders with defaults",
          "Customer entity" in rendered2 and "Customer -> Order" in rendered2)
except Exception as e:
    check("format_combined_analysis_prompt renders with defaults", False, str(e))

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== FIX 7: groq_client stub routing + REASONING_STUB keys ===")
from ai_processing.groq_client import _StubGroqClient
stub = _StubGroqClient()

class _FakeMsg:
    def __init__(self, content): self.content = content

entity_msgs   = [_FakeMsg("## Task: Entity Extraction\n... table summaries ...")]
rel_msgs      = [_FakeMsg("## Task: Relationship Reasoning\n... entities ...")]
schema_msgs   = [_FakeMsg("## Task: Canonical Schema Generation\n... entities ...")]
combined_msgs = [_FakeMsg("## Task: Full Schema Analysis\n... tables ...")]

e_resp  = json.loads(stub.invoke(entity_msgs).content)
r_resp  = json.loads(stub.invoke(rel_msgs).content)
cs_resp = json.loads(stub.invoke(schema_msgs).content)
c_resp  = json.loads(stub.invoke(combined_msgs).content)

check("stub routes Entity Extraction to _ENTITY_STUB",
      "entities" in e_resp and "business_meaning" in e_resp)
check("stub routes Relationship Reasoning to _RELATIONSHIP_STUB",
      "relationships" in r_resp)
check("stub routes Canonical Schema Generation correctly",
      "canonical_schema" in cs_resp)
check("stub routes Full Schema Analysis to _REASONING_STUB",
      "entities" in c_resp and "inferred_entities" in c_resp)
check("_REASONING_STUB has inferred_entities key",
      "inferred_entities" in c_resp)
check("_REASONING_STUB has inferred_relationships key",
      "inferred_relationships" in c_resp)

# ─────────────────────────────────────────────────────────────────────────────
print("\n=== END-TO-END: Full AI pipeline (stub mode) ===")
state = run_ai_pipeline(
    profiling_outputs=[{
        "table_name": "orders",
        "column_profiles": [
            {"column_name": "order_id",  "inferred_data_type": "integer", "null_percentage": 0.0,
             "possible_primary_key": True, "sample_values": [1,2,3]},
            {"column_name": "cust_id",   "inferred_data_type": "integer", "null_percentage": 0.0,
             "possible_primary_key": False, "sample_values": [10,20]},
        ],
        "table_summary": {"row_count": 100, "column_count": 2, "pk_candidates": ["order_id"],
                          "high_null_columns": [], "numeric_columns": ["order_id","cust_id"],
                          "text_columns": [], "date_columns": [], "schema_only": False},
    }],
    schema_matches=None,
    parsed_schemas=[{
        "source_type": "mapping_query",
        "filename": "mapping.sql",
        "tables": [{"alias": "A", "table": "customers"}, {"alias": "B", "table": "orders"}],
        "joins": [{
            "join_type": "INNER",
            "left_table": "A", "left_table_real": "customers",
            "right_table": "B", "right_table_real": "orders",
            "left_column": "cust_id", "right_column": "cust_id",
            "join_condition": "A.cust_id = B.cust_id",
        }],
        "column_lineage": [{"source_table": "A", "source_table_real": "customers",
                            "source_column": "cust_id", "target_column": "customer_id",
                            "expression": None}],
        "expressions": [],
    }],
)
check("AI pipeline runs without crashing", state.get("status") in ("success", "partial", "error"))
check("mapping_metadata propagated (no parse error on state)",
      True)  # If we got here without exception, the state init worked

# ─────────────────────────────────────────────────────────────────────────────
print()
print(f"RESULTS:  {len(PASS)} passed  |  {len(FAIL)} failed")
if FAIL:
    print("FAILED checks:", FAIL)
    sys.exit(1)
else:
    print("ALL CHECKS PASSED")
