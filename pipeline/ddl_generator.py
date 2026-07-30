"""
pipeline/ddl_generator.py

Generates production-ready PostgreSQL DDL scripts from Stage 3.7 EDW Model JSON outputs.
Handles nested paths, precision type mapping, and file output.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Any


def _map_sql_type(raw_type: str) -> str:
    """Maps internal or inferred types to explicit PostgreSQL data types, preserving precision."""
    t = (raw_type or "").lower().strip()
    
    if t.startswith("character varying") or t.startswith("varchar"):
        return raw_type.upper().replace("CHARACTER VARYING", "VARCHAR")

    if t.startswith("character("):
        return raw_type.upper()

    if t == "character":
        return "VARCHAR(255)"
        
    if t.startswith("numeric") or t.startswith("decimal"):
        return raw_type.upper()  # Preserves "NUMERIC(20,4)"
        
    if t in ("timestamp", "datetime", "timestamp without time zone", "timestamp with time zone"):
        return "TIMESTAMP WITHOUT TIME ZONE"
        
    if t in ("integer", "int"):
        return "INT"
        
    if t in ("float", "double", "double precision"):
        return "DOUBLE PRECISION"
        
    if t == "date":
        return "DATE"
        
    if t in ("boolean", "bool"):
        return "BOOLEAN"
        
    if t == "text":
        return "TEXT"
        
    return "VARCHAR(255)"

def _resolve_ref_table(ref: str, dimension_tables: list, fact_tables: list) -> str:
    """
    Resolves an AI entity name (e.g. 'Branch') to the actual generated
    table name (e.g. 'dim_branch' or 'fact_branch').
    Checks dimensions first, then facts, then falls back to lowercased ref.
    """
    ref_lower = ref.lower().strip()

    for dim in dimension_tables:
        table_name = dim.get("table_name") or f"dim_{dim.get('name', '').lower()}"
        if table_name.split(".")[-1] == f"dim_{ref_lower}":
            return table_name
        if (dim.get("name", "").lower() == ref_lower):
            return table_name

    for fact in fact_tables:
        table_name = fact.get("table_name") or f"fact_{fact.get('name', '').lower()}"
        if table_name.split(".")[-1] == f"fact_{ref_lower}":
            return table_name
        if (fact.get("name", "").lower() == ref_lower):
            return table_name

    # Fallback- if couldn't match, return as is lowercased
    return ref_lower

def generate_ddl_from_edw(edw_model: Dict[str, Any]) -> str:
    ddl_statements: List[str] = []

    # ── Dimension Tables ──────────────────────────────────────
    dimensions = edw_model.get("dimension_tables", edw_model.get("dimensions", []))
    for dim in dimensions:
        # Support both field name conventions
        table_name = dim.get("table_name") or f"dim_{dim.get('name', 'unknown').lower()}"
        pk_col = dim.get("primary_key", "id")
        
        # Support both "attributes" and "columns"
        attributes = dim.get("attributes") or dim.get("columns", [])

        lines = [f"CREATE TABLE IF NOT EXISTS {table_name} ("]
        lines.append(f"    {pk_col} SERIAL PRIMARY KEY,")

        for attr in attributes:
            if isinstance(attr, dict):
                col_name = attr.get("name")
                col_type = _map_sql_type(attr.get("type") or attr.get("data_type", "text"))
                is_pk = attr.get("is_primary_key", False)
            else:
                col_name = str(attr)
                col_type = "VARCHAR(255)"
                is_pk = False

            if col_name and col_name != pk_col and not is_pk:
                lines.append(f"    {col_name} {col_type},")

        lines.append("    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        lines.append(");")
        ddl_statements.append("\n".join(lines))

    # ── Fact Tables ───────────────────────────────────────────
    facts = edw_model.get("fact_tables", edw_model.get("facts", []))
    for fact in facts:
        table_name = fact.get("table_name") or f"fact_{fact.get('name', 'unknown').lower()}"
        pk_col = fact.get("primary_key", "id")
        
        # For warehouse model format, everything is in "columns"
        all_columns = fact.get("columns", [])
        measures = fact.get("measures") or [
            c for c in all_columns
            if not c.get("is_primary_key") and not c.get("is_foreign_key")
        ]
        foreign_keys = fact.get("foreign_keys") or [
            c for c in all_columns
            if c.get("is_foreign_key")
        ]

        lines = [f"CREATE TABLE IF NOT EXISTS {table_name} ("]
        lines.append(f"    {pk_col} SERIAL PRIMARY KEY,")

        # FK columns
        for fk in foreign_keys:
            fk_col = fk.get("column_name") or fk.get("name")
            if fk_col and fk_col != pk_col:
                lines.append(f"    {fk_col} INT,")

        # Measures
        fk_col_names = {fk.get("column_name") or fk.get("name") for fk in foreign_keys}
        for m in measures:
            if isinstance(m, dict):
                m_name = m.get("name")
                m_type = _map_sql_type(m.get("type") or m.get("data_type", "numeric"))
                is_pk = m.get("is_primary_key", False)
            else:
                m_name = str(m)
                m_type = "NUMERIC(18, 2)"
                is_pk = False

            if m_name and m_name != pk_col and not is_pk and m_name not in fk_col_names:  #  add this check
                lines.append(f"    {m_name} {m_type},")

        lines.append("    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,")

        # FK constraints
        for fk in foreign_keys:
            fk_col = fk.get("column_name") or fk.get("name")
            raw_ref = fk.get("references_table") or fk.get("references") or ""
            # Strip column suffix if present (e.g. "Branch.sol_id" to "Branch")
            raw_ref_clean = raw_ref.split(".")[0] if "." in raw_ref else raw_ref
            ref_tbl = _resolve_ref_table(raw_ref_clean, dimensions, facts)
            ref_col = fk.get("references_column", "id")
            clean_tbl = table_name.split(".")[-1]
            if fk_col and ref_tbl:
                lines.append(
                    f"    CONSTRAINT fk_{clean_tbl}_{fk_col} "
                    f"FOREIGN KEY ({fk_col}) REFERENCES {ref_tbl}({ref_col}),"
                )

        lines[-1] = lines[-1].rstrip(",")
        lines.append(");")
        ddl_statements.append("\n".join(lines))

    return "\n\n".join(ddl_statements)

def save_ddl(sql_content: str, output_path: str = "output/generated_schema.sql") -> str:
    """
    Saves the generated DDL string directly to a file on disk (Fix 4).
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sql_content, encoding="utf-8")
    return str(path.resolve())