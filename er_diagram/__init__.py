"""
er_diagram/__init__.py

Public API for the ER Diagram Generator (Stage 5.5).

Exports
-------
generate_er_diagram(warehouse_model, ai_output, run_id, output_dir)
    Primary entry point.  Takes a live WarehouseModel + the raw ai_output dict
    (which carries confidence scores) and writes:
        output/er_diagrams/<run_id>/er_<run_id>.mmd
        output/er_diagrams/<run_id>/lineage_<run_id>.md

render_from_json(json_path, output_dir)
    Offline wrapper.  Reconstructs a WarehouseModel from a saved
    ai_results/*.json file and calls generate_er_diagram().
"""

from er_diagram.er_generator import generate_er_diagram, ERDiagramResult
from er_diagram.offline import render_from_json

__all__ = [
    "generate_er_diagram",
    "render_from_json",
    "ERDiagramResult",
]
