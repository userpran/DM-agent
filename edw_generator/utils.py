"""
edw_generator/utils.py

Utility helpers used by the EDW Generator.

These functions are intentionally independent of the pipeline.
They provide reusable helpers for datatype mapping,
fact/dimension identification and terminal printing.

Nothing in this file performs EDW generation directly.
"""
from __future__ import annotations

import re

from .models import (
    WarehouseModel,
)

# ---------------------------------------------------------------------------
# Canonical datatype -> SQL datatype
# ---------------------------------------------------------------------------

_CANONICAL_SQL_TYPES = {

    "integer": "INT",

    "bigint": "BIGINT",

    "float": "FLOAT",

    "decimal": "DECIMAL(18,2)",

    "text": "TEXT",

    "varchar": "VARCHAR(255)",

    "boolean": "BOOLEAN",

    "date": "DATE",

    "datetime": "TIMESTAMP",

    "uuid": "UUID",

    "json": "JSON",

    "binary": "BLOB",
}


def map_datatype(canonical_type: str) -> str:
    """
    Convert canonical datatype names into SQL datatypes.

    Unknown types default to TEXT.
    """

    if not canonical_type:
        return "TEXT"

    return _CANONICAL_SQL_TYPES.get(
        canonical_type.lower(),
        "TEXT",
    )


# ---------------------------------------------------------------------------
# Measure detection
# ---------------------------------------------------------------------------

_MEASURE_KEYWORDS = {

    "amount",

    "amt",

    "dis_amt",

    "sanct_lim",

    "price",

    "quantity",

    "qty",

    "cost",

    "revenue",

    "profit",

    "discount",

    "tax",

    "total",

    "balance",

    "interest",

    "credit",

    "debit",
    
    "loan_amount",

    "credit_limit",

    "principal",

    "salary",

    "income",

    "expense",

    "count",

    "rate",

    "score",

}


def is_measure_column(column_name: str) -> bool:
    """
    Returns True if a column likely represents a numeric business measure.
    """

    if not column_name:
        return False

    name = column_name.lower()

    return any(keyword in name for keyword in _MEASURE_KEYWORDS)


# ---------------------------------------------------------------------------
# Fact / Dimension classification
# ---------------------------------------------------------------------------

def is_fact_entity(
    entity_name: str,
    attribute_names: list[str],
) -> bool:
    """
    Decide whether a canonical entity should become
    a Fact table.
    """

    FACT_ENTITY_NAMES = {
        "loan",
        "account",
        "transaction",
        "payment",
        "order",
        "sale",
        "invoice",
    }

    if entity_name.lower() in FACT_ENTITY_NAMES:
        return True

    measure_count = sum(
        is_measure_column(col)
        for col in attribute_names
    )

    return measure_count > 0


# ---------------------------------------------------------------------------
# Name normalization
# ---------------------------------------------------------------------------

def normalise_name(name: str) -> str:
    """
    Convert arbitrary names into PascalCase.

    Example

        customer_details

    becomes

        CustomerDetails
    """

    if not name:
        return ""

    parts = re.split(r"[_\s]+", name.strip())

    return "".join(word.capitalize() for word in parts if word)


# ---------------------------------------------------------------------------
# Terminal Printer
# ---------------------------------------------------------------------------

def pretty_print_model(model: WarehouseModel) -> None:
    """
    Pretty terminal output of the generated warehouse model.
    """

    print("\n")
    print("=" * 70)
    print("ENTERPRISE DATA WAREHOUSE MODEL")
    print("=" * 70)

    print("\nDIMENSIONS\n")

    for table in model.dimensions:

        print(f"[DIM] {table.name}")

        for column in table.columns:

            flags = []

            if column.is_primary_key:
                flags.append("PK")

            if column.is_foreign_key:
                flags.append("FK")

            suffix = ""

            if flags:
                suffix = f" ({', '.join(flags)})"

            print(
                f"   - {column.name} : {column.data_type}{suffix}"
            )

        print()

    print("-" * 70)

    print("\nFACT TABLES\n")

    for table in model.facts:

        print(f"[FACT] {table.name}")

        for column in table.columns:

            flags = []

            if column.is_primary_key:
                flags.append("PK")

            if column.is_foreign_key:
                flags.append("FK")

            suffix = ""

            if flags:
                suffix = f" ({', '.join(flags)})"

            print(
                f"   - {column.name} : {column.data_type}{suffix}"
            )

        if table.measures:

            print("\n   Measures:")

            for measure in table.measures:

                print(f"      * {measure}")

        print()

    print("-" * 70)

    print("\nRELATIONSHIPS\n")

    for rel in model.relationships:

        print(
            f"{rel.from_table} ----({rel.relationship_type})----> "
            f"{rel.to_table} via {rel.join_column}"
        )

    print("=" * 70)