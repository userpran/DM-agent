import json

d = json.load(open(r'output\ai_results\ai_5f97eb56_20260730T074805Z.json'))
print("AI Errors:")
print(json.dumps(d.get("ai_errors", []), indent=2))

print("\nTrace:")
trace = d.get("trace", {})
for s in trace.get("stages", []):
    print(f"Stage: {s.get('name')} | status: {s.get('status')} | error: {s.get('error')}")
