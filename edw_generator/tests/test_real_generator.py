import json
from pathlib import Path

from edw_generator import build_warehouse_model
from edw_generator.utils import pretty_print_model

BASE_DIR = Path(__file__).parent

with open(BASE_DIR / "response.json", "r") as f:
    response = json.load(f)

canonical_schema = response["ai_output"]["canonical_schema"]

warehouse = build_warehouse_model(canonical_schema)

pretty_print_model(warehouse)