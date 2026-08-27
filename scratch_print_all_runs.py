import json
from pathlib import Path

results_dir = Path("output/ai_results")
for p in results_dir.glob("ai_*.json"):
    try:
        d = json.load(p.open(encoding="utf-8"))
        run_id = d.get("_meta", {}).get("run_id") or p.stem
        rels = d.get("relationships", [])
        cs = d.get("canonical_schema", {})
        cs_rels = cs.get("relationships", []) if cs else []
        print(f"File: {p.name} | Run ID: {run_id} | top-level rels: {len(rels)} | cs rels: {len(cs_rels)}")
    except Exception as e:
        print(f"Error parsing {p.name}: {e}")
