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
import re
from typing import Dict, List, Optional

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
    normalise_name,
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


def _resolve_table_name(name: str, known_tables: set[str]) -> Optional[str]:
    """Match a reference or inferred name to a warehouse table name."""
    if not name:
        return None
    if name in known_tables:
        return name

    lower_map = {table.lower(): table for table in known_tables}
    if name.lower() in lower_map:
        return lower_map[name.lower()]

    normalised = normalise_name(name)
    if normalised in known_tables:
        return normalised
    if normalised.lower() in lower_map:
        return lower_map[normalised.lower()]

    return None


def infer_relationships_from_fk_columns(
    warehouse: WarehouseModel,
) -> List[Relationship]:
    """
    Infer one-to-many relationships from FK-marked columns when explicit
    relationship data is missing from the canonical schema / AI output.
    """
    known_tables = {
        table.name for table in warehouse.dimensions
    } | {
        table.name for table in warehouse.facts
    }
    if not known_tables:
        return []

    output: List[Relationship] = []
    seen: set[tuple[str, str, str]] = set()

    for table in (*warehouse.dimensions, *warehouse.facts):
        for column in table.columns:
            if not column.is_foreign_key:
                continue

            parent_table: Optional[str] = None

            if column.references:
                ref_entity = column.references.split(".", 1)[0].strip()
                parent_table = _resolve_table_name(ref_entity, known_tables)

            if not parent_table:
                dim_sk_match = re.match(r"^dim_(.+)_sk$", column.name, re.IGNORECASE)
                if dim_sk_match:
                    parent_table = _resolve_table_name(
                        dim_sk_match.group(1),
                        known_tables,
                    )

            if not parent_table or parent_table == table.name:
                continue

            key = (parent_table, table.name, column.name)
            if key in seen:
                continue
            seen.add(key)

            output.append(
                Relationship(
                    from_table=parent_table,
                    to_table=table.name,
                    join_column=column.name,
                    relationship_type="one_to_many",
                )
            )

    logger.info(
        "Inferred %d relationship(s) from FK columns.",
        len(output),
    )
    return output


def supplement_warehouse_relationships(
    warehouse: WarehouseModel,
    fallback_relationships: Optional[List[Dict]] = None,
) -> None:
    """
    Populate warehouse.relationships when empty.

    Resolution order:
      1. Keep existing relationships unchanged.
      2. Use fallback AI / canonical relationship dicts.
      3. Infer from FK-marked columns on the warehouse tables.
    """
    if warehouse.relationships:
        return

    if fallback_relationships:
        warehouse.relationships = build_relationships(fallback_relationships)
        if warehouse.relationships:
            logger.info(
                "Populated %d relationship(s) from fallback AI output.",
                len(warehouse.relationships),
            )
            return

    warehouse.relationships = infer_relationships_from_fk_columns(warehouse)


# ---------------------------------------------------------------------
# Main EDW Generator

def _merge_source_columns(entity: dict, parsed_schemas: list[dict] | None) -> None:
    """Merge missing source columns into the entity's attributes.

    Parameters
    ----------
    entity: dict
        Canonical entity dictionary which may contain ``source_tables`` and existing ``attributes``.
    parsed_schemas: list[dict] | None
        List of parsed schema dictionaries (output of ``parse_ddl`` or similar). Each schema contains a
        ``tables`` list where each table has ``table_name`` and ``columns``.
    """
    if not parsed_schemas:
        return

    source_tables = entity.get("source_tables", [])
    if not source_tables:
        return

    # Ensure the entity has an attributes list
    attributes = entity.setdefault("attributes", [])
    existing_names = {attr.get("name") for attr in attributes}

    for src_table in source_tables:
        for schema in parsed_schemas:
            for tbl in schema.get("tables", []):
                if tbl.get("table_name") == src_table:
                    for col in tbl.get("columns", []):
                        col_name = col.get("name")
                        if col_name and col_name not in existing_names:
                            # Preserve the raw definition and type; default nullable to True.
                            attributes.append({
                                "name": col_name,
                                "canonical_type": col.get("type"),
                                "raw_definition": col.get("raw_definition"),
                                "nullable": True,
                            })
                            existing_names.add(col_name)
                    # Once we have matched a source table, we can break out of inner loops
                    break

# ---------------------------------------------------------------------

def build_warehouse_model(
    canonical_schema: Dict,
    parsed_schemas: Optional[List[dict]] = None,
    fallback_relationships: Optional[List[Dict]] = None,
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

    # Merge any missing source columns from parsed schemas before we start building tables
    for entity in entities:
        _merge_source_columns(entity, parsed_schemas)

    relationships = canonical_schema.get("relationships") or []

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

    warehouse.relationships = build_relationships(relationships)

    supplement_warehouse_relationships(
        warehouse,
        fallback_relationships=fallback_relationships,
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