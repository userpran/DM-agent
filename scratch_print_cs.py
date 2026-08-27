import json

d = json.load(open(r'output\ai_results\ai_5f97eb56_20260730T074805Z.json'))
cs = d.get('canonical_schema', {})

print("Entities and their attributes in canonical_schema:")
for ent in cs.get('entities', []):
    print(f"\nEntity: {ent.get('canonical_name')}")
    print(f"Source tables: {ent.get('source_tables')}")
    print(f"PK: {ent.get('primary_key')}")
    print("Attributes:")
    for a in ent.get('attributes', []):
        print(f"  - {a.get('name')} ({a.get('canonical_type')}) is_fk={a.get('is_foreign_key')} refs={a.get('references')}")
