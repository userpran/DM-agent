"""Ensure Mermaid output includes relationship lines when warehouse has relationships."""

from edw_generator.edw_generator import build_warehouse_model
from er_diagram.mermaid_renderer import render


def test_mermaid_includes_relationship_lines_for_banking_model():
    schema = {
        "entities": [
            {
                "canonical_name": "Branch",
                "primary_key": "sol_id",
                "source_tables": ["branch"],
                "attributes": [
                    {"name": "sol_id", "canonical_type": "text", "nullable": False},
                ],
            },
            {
                "canonical_name": "Loan",
                "primary_key": "dim_loan_account_sk",
                "source_tables": ["loan"],
                "attributes": [
                    {
                        "name": "dim_loan_account_sk",
                        "canonical_type": "text",
                        "nullable": False,
                    },
                    {
                        "name": "dim_branch_sk",
                        "canonical_type": "text",
                        "nullable": True,
                        "is_foreign_key": True,
                    },
                ],
            },
        ],
        "relationships": [],
    }

    warehouse = build_warehouse_model(schema)
    output = render(warehouse)

    assert "RELATIONSHIPS" in output
    assert "||--o{" in output
    assert "Branch" in output
    assert "Loan" in output
    assert "dim_branch_sk" in output
