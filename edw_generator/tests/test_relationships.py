"""Tests for warehouse relationship fallback and FK inference."""

from edw_generator.edw_generator import (
    build_warehouse_model,
    infer_relationships_from_fk_columns,
    supplement_warehouse_relationships,
)
from edw_generator.models import Column, DimensionTable, FactTable, WarehouseModel


def _banking_schema_without_relationships() -> dict:
    """Canonical schema matching the 5f97eb56 run — entities but no relationships."""
    return {
        "entities": [
            {
                "canonical_name": "Branch",
                "primary_key": "sol_id",
                "source_tables": ["branch"],
                "attributes": [
                    {"name": "sol_id", "canonical_type": "text", "nullable": False},
                    {"name": "sol_desc", "canonical_type": "text", "nullable": True},
                ],
            },
            {
                "canonical_name": "Customer",
                "primary_key": "corp_key",
                "source_tables": ["customer"],
                "attributes": [
                    {"name": "corp_key", "canonical_type": "text", "nullable": False},
                ],
            },
            {
                "canonical_name": "Product",
                "primary_key": "schm_code",
                "source_tables": ["product"],
                "attributes": [
                    {"name": "schm_code", "canonical_type": "text", "nullable": False},
                ],
            },
            {
                "canonical_name": "Account",
                "primary_key": "acct_num",
                "source_tables": ["account"],
                "attributes": [
                    {"name": "acct_num", "canonical_type": "integer", "nullable": False},
                ],
            },
            {
                "canonical_name": "Limit",
                "primary_key": "limit_b2kid",
                "source_tables": ["limit"],
                "attributes": [
                    {"name": "limit_b2kid", "canonical_type": "text", "nullable": False},
                    {"name": "sanct_lim", "canonical_type": "decimal", "nullable": False},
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
                    {
                        "name": "dim_product_sk",
                        "canonical_type": "text",
                        "nullable": True,
                        "is_foreign_key": True,
                    },
                    {
                        "name": "dim_customer_sk",
                        "canonical_type": "text",
                        "nullable": True,
                        "is_foreign_key": True,
                    },
                    {
                        "name": "dim_limit_sk",
                        "canonical_type": "text",
                        "nullable": True,
                        "is_foreign_key": True,
                    },
                ],
            },
        ],
        "relationships": [],
    }


def test_fallback_relationships_from_ai_output():
    schema = _banking_schema_without_relationships()
    ai_relationships = [
        {
            "type": "one_to_many",
            "from_entity": "Branch",
            "to_entity": "Loan",
            "via_column": "dim_branch_sk",
            "confidence": 0.9,
        },
        {
            "type": "one_to_many",
            "from_entity": "Customer",
            "to_entity": "Loan",
            "via_column": "dim_customer_sk",
            "confidence": 0.85,
        },
    ]

    warehouse = build_warehouse_model(
        schema,
        fallback_relationships=ai_relationships,
    )

    assert len(warehouse.relationships) == 2
    assert warehouse.relationships[0].from_table == "Branch"
    assert warehouse.relationships[0].to_table == "Loan"
    assert warehouse.relationships[0].join_column == "dim_branch_sk"


def test_infer_relationships_from_dim_sk_fk_columns():
    warehouse = build_warehouse_model(_banking_schema_without_relationships())

    assert len(warehouse.relationships) == 4
    pairs = {(rel.from_table, rel.to_table) for rel in warehouse.relationships}
    assert ("Branch", "Loan") in pairs
    assert ("Product", "Loan") in pairs
    assert ("Customer", "Loan") in pairs
    assert ("Limit", "Loan") in pairs


def test_supplement_warehouse_relationships_on_reconstructed_model():
    warehouse = WarehouseModel(
        dimensions=[
            DimensionTable(name="Customer", columns=[]),
            DimensionTable(name="Branch", columns=[]),
        ],
        facts=[
            FactTable(
                name="Loan",
                columns=[
                    Column(
                        name="dim_branch_sk",
                        data_type="TEXT",
                        is_foreign_key=True,
                    ),
                ],
            ),
        ],
        relationships=[],
    )

    supplement_warehouse_relationships(
        warehouse,
        fallback_relationships=[
            {
                "type": "one_to_many",
                "from_entity": "Branch",
                "to_entity": "Loan",
                "via_column": "dim_branch_sk",
                "confidence": 0.9,
            }
        ],
    )

    assert len(warehouse.relationships) == 1
    assert warehouse.relationships[0].from_table == "Branch"


def test_infer_relationships_from_references_field():
    warehouse = WarehouseModel(
        dimensions=[DimensionTable(name="Customer", columns=[])],
        facts=[
            FactTable(
                name="Loan",
                columns=[
                    Column(
                        name="cust_id",
                        data_type="TEXT",
                        is_foreign_key=True,
                        references="Customer.customer_id",
                    ),
                ],
            ),
        ],
    )

    inferred = infer_relationships_from_fk_columns(warehouse)

    assert len(inferred) == 1
    assert inferred[0].from_table == "Customer"
    assert inferred[0].to_table == "Loan"
    assert inferred[0].join_column == "cust_id"
