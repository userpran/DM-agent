"""
edw_generator/edw_generator.py

Stage 3.7 - Enterprise Data Warehouse Generator

This module converts the Canonical Schema produced by the AI Processing
pipeline into an internal Enterprise Data Warehouse (EDW) model.

The WarehouseModel produced here is later consumed by:

    • DDL Generator (Stage 3.8)
    • ER Diagram Generator
    • Streamlit UI
    • Terminal Output

Input
-----
canonical_schema : dict

Output
------
WarehouseModel
"""

from __future__ import annotations

import logging
from typing import Dict

from .models import (
    WarehouseModel,
    DimensionTable,
    FactTable,
    Relationship,
    Column,
)

from .utils import (
    map_datatype,
    is_fact_entity,
    is_measure_column,
)

# ---------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------

logger = logging.getLogger(__name__)
# ---------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------

def build_column(
    attribute: Dict,
    primary_key: str,
) -> Column:
    """
    Convert one canonical schema attribute into
    an internal EDW Column object.
    """

    return Column(

        name=attribute.get(
            "name",
            "unknown_column",
        ),

        data_type=map_datatype(
            attribute.get("canonical_type", "text")
        ),

        canonical_type=attribute.get("canonical_type"),

        nullable=attribute.get(
            "nullable",
            True,
        ),

        is_primary_key=(
            attribute.get("name") == primary_key
        ),

        is_foreign_key=attribute.get(
            "is_foreign_key",
            False,
        ),

        references=attribute.get(
            "references"
        ),
    )
    
def build_dimension(
    entity: Dict,
) -> DimensionTable:
    """
    Convert one canonical entity into a DimensionTable.
    """

    logger.info(
        "Building Dimension: %s",
        entity.get("canonical_name"),
    )

    columns = []

    primary_key = entity.get(
        "primary_key",
        "",
    )

    for attribute in entity.get(
        "attributes",
        [],
    ):

        columns.append(
            build_column(
                attribute,
                primary_key,
            )
        )

    return DimensionTable(

        name=entity.get(
            "canonical_name",
            "UnknownDimension",
        ),

        columns=columns,

        source_tables=entity.get(
            "source_tables",
            [],
        ),

        notes=entity.get(
            "notes",
        ),
    )
    
def build_fact(
    entity: Dict,
) -> FactTable:
    """
    Convert one canonical entity into a FactTable.
    """

    logger.info(
        "Building Fact Table: %s",
        entity.get("canonical_name"),
    )

    columns = []

    measures = []

    primary_key = entity.get(
        "primary_key",
        "",
    )

    for attribute in entity.get(
        "attributes",
        [],
    ):

        column = build_column(
            attribute,
            primary_key,
        )

        columns.append(column)

        if is_measure_column(column.name):

            measures.append(
                column.name
            )

    return FactTable(

        name=entity.get(
            "canonical_name",
            "UnknownFact",
        ),

        columns=columns,

        source_tables=entity.get(
            "source_tables",
            [],
        ),

        measures=measures,

        notes=entity.get(
            "notes",
        ),
    )
    
def build_relationships(
    relationships: list[Dict],
) -> list[Relationship]:
    """
    Convert canonical schema relationships into
    EDW Relationship objects.
    """

    logger.info(
        "Building %d relationship(s).",
        len(relationships),
    )

    output = []

    for rel in relationships:

        output.append(

            Relationship(

                from_table=rel.get(
                    "from_entity",
                    "",
                ),

                to_table=rel.get(
                    "to_entity",
                    "",
                ),

                join_column=rel.get(
                    "via_column",
                    "",
                ),

                relationship_type=rel.get(
                    "type",
                    "unknown",
                ),

            )

        )

    return output
# ---------------------------------------------------------------------
# Main EDW Generator
# ---------------------------------------------------------------------

def build_warehouse_model(
    canonical_schema: Dict,
) -> WarehouseModel:
    """
    Convert a Canonical Schema into an Enterprise
    Data Warehouse model.
    """

    logger.info("Starting EDW model generation.")

    warehouse = WarehouseModel()

    entities = canonical_schema.get(
        "entities",
        []
    )

    relationships = canonical_schema.get(
        "relationships",
        []
    )

    logger.info(
        "Found %d entities.",
        len(entities),
    )

    for entity in entities:

        attribute_names = [

            attribute.get("name", "")

            for attribute in entity.get(
                "attributes",
                [],
            )

        ]

        if is_fact_entity(
            entity.get("canonical_name",""),
            attribute_names,
        ):

            warehouse.facts.append(

                build_fact(entity)

            )

        else:

            warehouse.dimensions.append(

                build_dimension(entity)

            )

    warehouse.relationships = build_relationships(
        relationships
    )

    logger.info(
        "EDW Generation Complete."
    )

    logger.info(
        "Dimensions : %d",
        len(warehouse.dimensions),
    )

    logger.info(
        "Facts : %d",
        len(warehouse.facts),
    )

    logger.info(
        "Relationships : %d",
        len(warehouse.relationships),
    )

    return warehouse