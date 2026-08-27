import json
from dataclasses import asdict
from pipeline.ddl_generator import generate_ddl_from_edw

# Load the saved run 5f97eb56
d = json.load(open(r'output\ai_results\ai_5f97eb56_20260730T074805Z.json'))
cs = d.get('canonical_schema', {})

entities = cs.get('entities', [])
relationships = cs.get('relationships', [])

print(f"Original relationships count: {len(relationships)}")

def extract_relationships_from_attributes(entities: list, relationships: list) -> list:
    existing = set()
    for r in relationships:
        from_e = str(r.get("from_entity", "")).lower().strip()
        to_e = str(r.get("to_entity", "")).lower().strip()
        via = str(r.get("via_column", "")).lower().strip()
        existing.add((from_e, to_e, via))

    for ent in entities:
        to_e = ent.get("canonical_name", "")
        for attr in ent.get("attributes", []):
            ref = attr.get("references")
            if ref and isinstance(ref, str) and "." in ref:
                from_e = ref.split(".")[0]
                via = attr.get("name", "")
                
                key = (from_e.lower().strip(), to_e.lower().strip(), via.lower().strip())
                if key not in existing:
                    relationships.append({
                        "type": "one_to_many",
                        "from_entity": from_e,
                        "to_entity": to_e,
                        "via_column": via,
                        "confidence": 1.0,
                        "notes": "Inferred from canonical schema references attribute"
                    })
                    existing.add(key)
    return relationships

new_rels = extract_relationships_from_attributes(entities, list(relationships))
print(f"New relationships count: {len(new_rels)}")
for r in new_rels:
    print(f"  {r.get('from_entity')} -> {r.get('to_entity')} via {r.get('via_column')}")
