"""
edw_generator/models.py

Internal data models used by Stage 3.7 (EDW Generator).

This module converts the Canonical Schema produced by AI Processing into a
structured Enterprise Data Warehouse (EDW) representation.

These models are intentionally lightweight and independent from the pipeline.
They simply describe the warehouse objects that later generators
(ER, DDL, Streamlit, Terminal) will consume.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


# ---------------------------------------------------------------------------
# Column
# ---------------------------------------------------------------------------

@dataclass
class Column:
    """
    Represents one column in an EDW table.
    """

    name: str
    data_type: str
    canonical_type: Optional[str] = None

    nullable: bool = True

    is_primary_key: bool = False

    is_foreign_key: bool = False

    references: Optional[str] = None


# ---------------------------------------------------------------------------
# Dimension Table
# ---------------------------------------------------------------------------

@dataclass
class DimensionTable:
    """
    Represents one Dimension table.
    """

    name: str

    columns: List[Column] = field(default_factory=list)

    source_tables: List[str] = field(default_factory=list)

    notes: Optional[str] = None


# ---------------------------------------------------------------------------
# Fact Table
# ---------------------------------------------------------------------------

@dataclass
class FactTable:
    """
    Represents one Fact table.
    """

    name: str

    columns: List[Column] = field(default_factory=list)

    source_tables: List[str] = field(default_factory=list)

    measures: List[str] = field(default_factory=list)

    notes: Optional[str] = None


# ---------------------------------------------------------------------------
# Relationship
# ---------------------------------------------------------------------------

@dataclass
class Relationship:
    """
    Relationship between two EDW tables.
    """

    from_table: str

    to_table: str

    join_column: str

    relationship_type: str


# ---------------------------------------------------------------------------
# Warehouse Model
# ---------------------------------------------------------------------------

@dataclass
class WarehouseModel:
    """
    Final output of Stage 3.7.

    This object is later consumed by:

        • Terminal Printer
        • Streamlit UI
        • DDL Generator
        • ER Diagram Generator
    """

    dimensions: List[DimensionTable] = field(default_factory=list)

    facts: List[FactTable] = field(default_factory=list)

    relationships: List[Relationship] = field(default_factory=list)