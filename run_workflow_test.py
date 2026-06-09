"""
run_workflow_test.py

A quick demo/test runner script to verify the entire DM-Agent pipeline (Stages 1-4)
without starting the FastAPI server. 

To run:
    python run_workflow_test.py
"""

import os
import json
from pipeline.workflow import run_full_workflow

# 1. Define dummy datasets (1 customer table, 1 orders table)
CUSTOMERS_CSV = (
    "customer_id,name,email,signup_date\n"
    "1,Alice Smith,alice@example.com,2023-01-15\n"
    "2,Bob Jones,bob@example.com,2023-02-10\n"
    "3,Carol White,carol@example.com,2023-03-05\n"
    "4,Dave Brown,dave@example.com,2023-04-01\n"
)

ORDERS_CSV = (
    "order_id,cust_id,item_name,price,order_date\n"
    "101,1,Mechanical Keyboard,120.50,2023-01-20\n"
    "102,1,Ergonomic Mouse,55.00,2023-01-21\n"
    "103,2,4K Monitor,450.00,2023-02-15\n"
    "104,3,Noise Cancelling Headphones,250.00,2023-03-10\n"
)

def main():
    print("=" * 70)
    print("              DM-Agent Pipeline Orchestration Test")
    print("=" * 70)

    # Check for API key
    from ai_processing.groq_client import _load_env
    api_key = _load_env()
    if not api_key:
        print("[WARNING] GROQ_API_KEY was not found in environment or .env file.")
        print("          Running in STUB MODE (will output dummy responses).")
        print("          Add 'GROQ_API_KEY=gsk_...' to DM-agent/.env to enable real LLMs.\n")
    else:
        print(f"[INFO] GROQ_API_KEY found: {api_key[:10]}... (Real API calls will execute)\n")

    # 2. Package inputs
    files = [
        (CUSTOMERS_CSV, "customers.csv"),
        (ORDERS_CSV, "orders.csv")
    ]

    print("Executing full 4-stage pipeline...")
    print("  - Stage 1: Parse CSVs")
    print("  - Stage 2: Profile columns & calculate statistics")
    print("  - Stage 3: Match schemas across tables")
    print("  - Stage 4: Run AI LangGraph workflow (llama-3.1-8b-instant)")
    print("-" * 70)

    # 3. Execute
    result = run_full_workflow(files)

    # 4. Display Results
    print("\n" + "=" * 70)
    print("                               RESULTS")
    print("=" * 70)
    print(f"Run ID:          {result['run_id']}")
    print(f"Overall Status:  {result['overall_status']}")
    print(f"Elapsed Time:    {result['elapsed_ms']} ms")
    print(f"Stages Passed:   {result['stages_completed']}")
    print(f"Results Saved:   {result['saved_ai_path']}")
    print("-" * 70)

    # Pretty print the AI outputs
    ai_out = result.get("ai_output", {})
    if ai_out:
        print("\n[AI Inference Output]")
        business_meaning = ai_out.get("business_meaning")
        if business_meaning:
            print(f"  Domain:             {business_meaning.get('domain')}")
            print(f"  Summary:            {business_meaning.get('summary')}")
            print(f"  Schema Readiness:   {business_meaning.get('schema_readiness')}")
            print(f"  Quality Flags:      {business_meaning.get('data_quality_flags')}")
            print(f"  Recommendations:    {business_meaning.get('recommendations')}")
        
        entities = ai_out.get("entities", [])
        print(f"\n  Inferred Entities ({len(entities)}):")
        for ent in entities:
            print(f"    - {ent.get('name')} (derived from {ent.get('source_tables')})")
            print(f"      Business Role: {ent.get('business_role')}")
            print(f"            Attributes: {ent.get('attributes', [])}")

        relationships = ai_out.get("relationships", [])
        print(f"\n  Inferred Relationships ({len(relationships)}):")
        for rel in relationships:
            print(f"    - {rel.get('from_entity')} -> {rel.get('to_entity')} (via {rel.get('via_column')}) [{rel.get('type')}]")
            print(f"      Confidence: {rel.get('confidence')}")

        canonical = ai_out.get("canonical_schema")
        if canonical:
            print("\n  Canonical Schema (Source-Agnostic Blueprint):")
            print(json.dumps(canonical, indent=6))
    else:
        print("\n[ERROR] No AI output returned.")
        print(json.dumps(result.get("errors", []), indent=2))

if __name__ == "__main__":
    main()
