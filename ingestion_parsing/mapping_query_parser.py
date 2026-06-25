"""
ingestion_parsing/mapping_query_parser.py

Mapping Query Metadata Extractor
=================================

Parses SQL SELECT / JOIN transformation queries and produces rich structural
metadata for consumption by the Schema Matching and AI Processing layers.

Handles:
  - Table aliases      (FROM tbl A  /  FROM tbl AS A)
  - Column aliases     (A.col AS target_col)
  - All JOIN types     (INNER, LEFT, RIGHT, FULL, CROSS)
  - JOIN ON / USING
  - Expressions        (COALESCE, CASE WHEN, function calls)
  - Column lineage     (source_table + source_column → target_column)
  - Multi-statement SQL files

Public API
----------
  parse_mapping_query(sql: str) -> dict

Output shape
------------
{
    "source_type": "mapping_query",
    "statement_count": int,

    "tables": [
        {
            "alias":      "A",
            "table":      "source_customers",
            "schema":     null          # populated when schema.table notation used
        }
    ],

    "joins": [
        {
            "join_type":      "INNER",   # INNER | LEFT | RIGHT | FULL | CROSS
            "table":          "source_orders",
            "alias":          "B",
            "join_condition": "A.cust_id = B.cust_id",
            "left_table":     "A",
            "left_column":    "cust_id",
            "right_table":    "B",
            "right_column":   "cust_id"
        }
    ],

    "columns": [
        {
            "table_alias":  "A",
            "column":       "cust_id",
            "alias":        "customer_id",   # None when no AS
            "is_expression": false
        }
    ],

    "column_lineage": [
        {
            "source_table":   "A",           # alias or actual table name
            "source_column":  "cust_id",
            "target_column":  "customer_id",
            "expression":     null           # raw SQL text when expression
        }
    ],

    "expressions": [
        {
            "expression_type": "COALESCE",   # COALESCE | CASE | FUNCTION | OTHER
            "raw_sql":         "COALESCE(A.email, B.email)",
            "alias":           "email",
            "involved_columns": ["A.email", "B.email"]
        }
    ]
}
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

import sqlparse
from sqlparse.sql import (
    Function,
    Identifier,
    IdentifierList,
    Parenthesis,
    Where,
)
from sqlparse.tokens import Keyword, DML, Punctuation


# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

# SQL keywords that can appear where an alias is expected
_SQL_KEYWORDS = frozenset({
    "ON", "SET", "WHERE", "GROUP", "ORDER", "LIMIT", "HAVING",
    "INNER", "OUTER", "LEFT", "RIGHT", "FULL", "CROSS",
    "SELECT", "FROM", "JOIN", "AS", "USING", "AND", "OR", "NOT",
    "NULL", "IS", "IN", "BETWEEN", "LIKE", "EXISTS",
})

# Recognised SQL expression prefixes
_EXPR_TYPES = ("COALESCE", "CASE", "NULLIF", "IIF", "NVL", "DECODE", "CAST", "CONVERT")


# ─────────────────────────────────────────────────────────────────────────────
# Low-level text utilities
# ─────────────────────────────────────────────────────────────────────────────

def _strip_quotes(name: str) -> str:
    """Remove surrounding double-quotes, backticks, or square brackets."""
    name = name.strip()
    for q_open, q_close in (('"', '"'), ('`', '`'), ('[', ']'), ("'", "'")):
        if name.startswith(q_open) and name.endswith(q_close) and len(name) > 1:
            return name[1:-1]
    return name


def _clean_sql(sql: str) -> str:
    """Strip SQL comments and normalize whitespace."""
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return " ".join(sql.split())  # collapse all whitespace


def _strip_string_literals(sql: str) -> str:
    """Replace single-quoted string literals to avoid false alias matches."""
    return re.sub(r"'[^']*'", "''", sql)


def _split_dotted(token_value: str) -> Tuple[Optional[str], str]:
    """
    Split 'alias.column' into (alias, column).
    Returns (None, bare_name) if there is no dot.
    """
    parts = token_value.strip().split(".")
    if len(parts) >= 2:
        return _strip_quotes(parts[0]), _strip_quotes(parts[-1])
    return None, _strip_quotes(parts[0])


# ─────────────────────────────────────────────────────────────────────────────
# Table extraction  (FROM … JOIN …)
# ─────────────────────────────────────────────────────────────────────────────

# Primary: FROM/JOIN  table [AS] alias
_TABLE_ALIAS_RE = re.compile(
    r"(?:FROM|JOIN)\s+(?!\()"        # FROM or JOIN, not a subquery
    r"([\w\.\"` \[\]]+?)"            # table name (possibly schema.table)
    r"(?:\s+AS\s+|\s+)"              # optional AS
    r"([\w\"]+)"                     # alias
    r"\b",
    re.IGNORECASE,
)

# Fallback: table with no alias before a major keyword
_TABLE_NO_ALIAS_RE = re.compile(
    r"(?:FROM|JOIN)\s+(?!\()"
    r"([\w\.\"`\[\]]+)"
    r"(?=\s*(?:WHERE|ON|JOIN|LEFT|RIGHT|INNER|OUTER|FULL|GROUP|ORDER|LIMIT|;|$))",
    re.IGNORECASE,
)


def _extract_tables(sql: str) -> List[Dict]:
    """
    Extract all table references from FROM and JOIN clauses.

    Returns list of:
        {"alias": str, "table": str, "schema": str | None}
    """
    sql_safe = _strip_string_literals(sql)
    tables: List[Dict] = []
    seen: set = set()

    for m in _TABLE_ALIAS_RE.finditer(sql_safe):
        raw_table = m.group(1).strip()
        alias = _strip_quotes(m.group(2).strip())

        if alias.upper() in _SQL_KEYWORDS:
            # No real alias — use table bare name
            bare = raw_table.split(".")[-1].strip('" `[]')
            if bare not in seen:
                schema_part, table_part = _parse_schema_table(raw_table)
                tables.append({"alias": bare, "table": table_part, "schema": schema_part})
                seen.add(bare)
            continue

        if alias not in seen:
            schema_part, table_part = _parse_schema_table(raw_table)
            tables.append({"alias": alias, "table": table_part, "schema": schema_part})
            seen.add(alias)

    # Fallback only when nothing was found by the primary regex
    if not seen:
        for m in _TABLE_NO_ALIAS_RE.finditer(sql_safe):
            raw_table = m.group(1).strip()
            bare = raw_table.split(".")[-1].strip('" `[]')
            if bare not in seen:
                schema_part, table_part = _parse_schema_table(raw_table)
                tables.append({"alias": bare, "table": table_part, "schema": schema_part})
                seen.add(bare)

    return tables


def _parse_schema_table(raw: str) -> Tuple[Optional[str], str]:
    """Split 'schema.table' into (schema, table). Returns (None, raw) if no dot."""
    raw = raw.strip().strip('"').strip('`').strip('[]')
    parts = raw.split(".")
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return None, raw.strip()


# ─────────────────────────────────────────────────────────────────────────────
# JOIN extraction  (type + table + alias + condition)
# ─────────────────────────────────────────────────────────────────────────────

# Matches:  [LEFT|RIGHT|INNER|FULL|CROSS] JOIN table [AS] alias ON ...
_JOIN_BLOCK_RE = re.compile(
    r"(?P<jtype>(?:LEFT|RIGHT|INNER|FULL|CROSS|LEFT\s+OUTER|RIGHT\s+OUTER|FULL\s+OUTER)\s+)?JOIN\s+"
    r"(?!\()"
    r"(?P<table>[\w\.\"`\[\]]+)"
    r"(?:\s+AS\s+|\s+)"
    r"(?P<alias>[\w\"]+)"
    r"\b"
    r"(?:\s+ON\s+(?P<condition>[^()]+?)(?=\s+(?:JOIN|LEFT|RIGHT|INNER|FULL|CROSS|WHERE|GROUP|ORDER|LIMIT|;|$)))?"
    r"(?:\s+USING\s*\((?P<using>[\w\s,\"]+)\))?",
    re.IGNORECASE,
)

# Simple ON condition parser:  left = right
_ON_EXPR_RE = re.compile(
    r"([\w\.\"`\[\]]+)\s*=\s*([\w\.\"`\[\]]+)",
    re.IGNORECASE,
)


def _extract_joins(sql: str) -> List[Dict]:
    """
    Extract JOIN metadata including join type, table, alias, and condition.

    Returns list of:
    {
        "join_type":      "LEFT",
        "table":          "orders",
        "alias":          "B",
        "join_condition": "A.id = B.id",
        "left_table":     "A",
        "left_column":    "id",
        "right_table":    "B",
        "right_column":   "id"
    }
    """
    sql_safe = _strip_string_literals(sql)
    joins: List[Dict] = []

    for m in _JOIN_BLOCK_RE.finditer(sql_safe):
        raw_jtype = (m.group("jtype") or "INNER").strip().upper()
        # Normalise join type: "LEFT OUTER" → "LEFT"
        jtype = raw_jtype.replace("OUTER", "").strip() or "INNER"

        raw_table = m.group("table").strip()
        alias = _strip_quotes(m.group("alias").strip())
        condition = (m.group("condition") or "").strip()
        using_col = (m.group("using") or "").strip()

        # Skip if alias is actually a SQL keyword (unaliased JOIN)
        if alias.upper() in _SQL_KEYWORDS:
            alias = raw_table.split(".")[-1].strip('"` []')

        schema_part, table_part = _parse_schema_table(raw_table)

        join_entry: Dict = {
            "join_type":      jtype,
            "table":          table_part,
            "schema":         schema_part,
            "alias":          alias,
            "join_condition": condition or (f"USING ({using_col})" if using_col else None),
            "left_table":     None,
            "left_column":    None,
            "right_table":    None,
            "right_column":   None,
        }

        # Parse ON condition into left/right parts
        if condition:
            on_m = _ON_EXPR_RE.search(condition)
            if on_m:
                l_alias, l_col = _split_dotted(on_m.group(1))
                r_alias, r_col = _split_dotted(on_m.group(2))
                join_entry["left_table"]   = l_alias
                join_entry["left_column"]  = l_col
                join_entry["right_table"]  = r_alias
                join_entry["right_column"] = r_col

        elif using_col:
            col = _strip_quotes(using_col.split(",")[0].strip())
            join_entry["left_table"]   = None
            join_entry["left_column"]  = col
            join_entry["right_table"]  = None
            join_entry["right_column"] = col

        joins.append(join_entry)

    return joins


# ─────────────────────────────────────────────────────────────────────────────
# Expression detection helpers
# ─────────────────────────────────────────────────────────────────────────────

def _classify_expression(raw: str) -> str:
    """Return the expression type label for a raw SQL expression string."""
    upper = raw.strip().upper()
    for expr_kw in _EXPR_TYPES:
        if upper.startswith(expr_kw):
            return expr_kw
    return "OTHER"


# Regex to find all  alias.column  or bare column references inside an expression
_COL_REF_RE = re.compile(r"[\w\"`\[\]]+\.[\w\"`\[\]]+|[\w\"`\[\]]+(?=\s*[,)])", re.IGNORECASE)

_BARE_KW = frozenset({
    "AS", "NULL", "TRUE", "FALSE", "AND", "OR", "NOT", "THEN", "ELSE",
    "WHEN", "END", "CASE", "IS", "IN", "BETWEEN", "LIKE",
    "COALESCE", "NULLIF", "IIF", "NVL", "DECODE", "CAST", "CONVERT",
    "DISTINCT", "ALL", "FROM", "SELECT",
})


def _extract_column_refs(expr_text: str) -> List[str]:
    """
    Pull all column references from inside an expression string.
    Filters out SQL keywords and numeric literals.
    """
    refs = []
    for m in _COL_REF_RE.finditer(expr_text):
        token = m.group(0).strip()
        if token.upper() in _BARE_KW:
            continue
        try:
            float(token)
            continue  # skip numeric literals
        except ValueError:
            pass
        refs.append(token)
    return refs


# ─────────────────────────────────────────────────────────────────────────────
# SELECT column list extraction  (via sqlparse AST)
# ─────────────────────────────────────────────────────────────────────────────

def _is_expression_token(token_str: str) -> bool:
    """Return True when the token looks like a complex SQL expression."""
    upper = token_str.strip().upper()
    return any(upper.startswith(kw) for kw in _EXPR_TYPES) or "(" in token_str


def _parse_single_identifier(
    identifier: Identifier,
) -> Tuple[Optional[Dict], Optional[Dict]]:
    """
    Parse one sqlparse Identifier into a (column_dict, expression_dict) pair.

    column_dict  → always returned for simple column refs
    expression_dict → returned when the expression is COALESCE/CASE/etc.

    Both can be returned for expressions that also have an alias.
    """
    alias = identifier.get_alias()
    token_str = str(identifier).strip()

    # ── Expression (COALESCE, CASE, function call) ───────────────────────────
    if _is_expression_token(token_str):
        expr_type = _classify_expression(token_str)
        involved = _extract_column_refs(token_str)
        expr_dict = {
            "expression_type":  expr_type,
            "raw_sql":          token_str,
            "alias":            alias,
            "involved_columns": involved,
        }
        # Also produce a column entry with is_expression=True
        col_dict = {
            "table_alias":   None,
            "column":        alias or token_str,
            "alias":         alias,
            "is_expression": True,
        }
        return col_dict, expr_dict

    # ── Dotted reference:  A.col  or  schema.tbl.col ─────────────────────────
    first_token = token_str.split()[0].rstrip(",")
    if "." in first_token:
        tbl_alias, col = _split_dotted(first_token)
        col_dict = {
            "table_alias":   tbl_alias,
            "column":        col,
            "alias":         alias,
            "is_expression": False,
        }
        return col_dict, None

    # ── Plain column name ─────────────────────────────────────────────────────
    real_name = identifier.get_real_name()
    col = _strip_quotes(real_name or first_token)
    col_dict = {
        "table_alias":   None,
        "column":        col,
        "alias":         alias,
        "is_expression": False,
    }
    return col_dict, None


def _extract_columns_and_expressions(
    parsed_stmt,
) -> Tuple[List[Dict], List[Dict]]:
    """
    Walk the sqlparse AST to extract:
      - columns  : one entry per SELECT list item
      - expressions : one entry per COALESCE / CASE / function expression

    Returns (columns, expressions).
    """
    columns: List[Dict] = []
    expressions: List[Dict] = []
    in_select = False

    for token in parsed_stmt.tokens:
        if token.is_whitespace:
            continue

        upper = str(token).strip().upper()
        ttype = token.ttype

        # Start of SELECT list
        if ttype is DML and upper == "SELECT":
            in_select = True
            continue

        # End of SELECT list at FROM / other clauses
        if in_select and ttype is Keyword and upper in (
            "FROM", "INTO", "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "UNION",
        ):
            break

        if not in_select:
            continue

        # SELECT *
        if upper == "*" or (ttype is Punctuation and upper == "*"):
            columns.append({
                "table_alias": None, "column": "*",
                "alias": None, "is_expression": False,
            })
            continue

        # Multiple columns
        if isinstance(token, IdentifierList):
            for ident in token.get_identifiers():
                if isinstance(ident, Identifier):
                    col, expr = _parse_single_identifier(ident)
                    if col:
                        columns.append(col)
                    if expr:
                        expressions.append(expr)
            break

        # Single column
        if isinstance(token, Identifier):
            col, expr = _parse_single_identifier(token)
            if col:
                columns.append(col)
            if expr:
                expressions.append(expr)
            break

    return columns, expressions


# ─────────────────────────────────────────────────────────────────────────────
# Column lineage derivation
# ─────────────────────────────────────────────────────────────────────────────

def _derive_lineage(
    columns: List[Dict],
    expressions: List[Dict],
) -> List[Dict]:
    """
    Build column lineage from:
      1. Simple aliased columns:   A.cust_id AS customer_id
      2. Expressions with alias:   COALESCE(A.email, B.email) AS email

    Returns list of:
    {
        "source_table":  "A",        # alias; None for expressions
        "source_column": "cust_id",
        "target_column": "customer_id",
        "expression":    None        # raw SQL text for expression-based mappings
    }
    """
    lineage: List[Dict] = []

    # Simple column mappings
    for col in columns:
        if col.get("alias") and not col.get("is_expression"):
            lineage.append({
                "source_table":  col.get("table_alias"),
                "source_column": col["column"],
                "target_column": col["alias"],
                "expression":    None,
            })

    # Expression-based mappings
    for expr in expressions:
        if expr.get("alias"):
            lineage.append({
                "source_table":  None,
                "source_column": None,
                "target_column": expr["alias"],
                "expression":    expr["raw_sql"],
            })

    return lineage


# ─────────────────────────────────────────────────────────────────────────────
# Public entry point
# ─────────────────────────────────────────────────────────────────────────────

def parse_mapping_query(sql: str) -> dict:
    """
    Parse a SQL SELECT / JOIN mapping query file and extract rich metadata.

    Parameters
    ----------
    sql : str
        Raw SQL text.  May contain comments, multiple statements, COALESCE,
        CASE expressions, and any JOIN type.

    Returns
    -------
    dict with keys:
        source_type      : always "mapping_query"
        statement_count  : number of SELECT statements found
        tables           : [{alias, table, schema}]
        joins            : [{join_type, table, alias, join_condition,
                             left_table, left_column, right_table, right_column}]
        columns          : [{table_alias, column, alias, is_expression}]
        column_lineage   : [{source_table, source_column, target_column, expression}]
        expressions      : [{expression_type, raw_sql, alias, involved_columns}]

    On empty or non-SELECT input returns {"error": "<reason>"}.
    """
    if not sql or not sql.strip():
        return {"error": "Mapping query file is empty"}

    sql_clean = _clean_sql(sql)

    statements = sqlparse.parse(sql_clean)
    if not statements:
        return {"error": "Could not parse mapping query SQL"}

    select_stmts = [s for s in statements if s.get_type() == "SELECT"]
    if not select_stmts:
        return {
            "error": (
                "No SELECT statements found in mapping query. "
                "Only SELECT / JOIN queries are supported."
            )
        }

    all_tables:     List[Dict] = []
    all_joins:      List[Dict] = []
    all_columns:    List[Dict] = []
    all_lineage:    List[Dict] = []
    all_expressions: List[Dict] = []

    seen_table_aliases: set = set()

    for stmt in select_stmts:
        stmt_str = str(stmt)

        # ── Tables (FROM clause only, no JOIN duplicates) ─────────────────────
        for tbl in _extract_tables(stmt_str):
            if tbl["alias"] not in seen_table_aliases:
                all_tables.append(tbl)
                seen_table_aliases.add(tbl["alias"])

        # ── Joins (with type + condition) ─────────────────────────────────────
        all_joins.extend(_extract_joins(stmt_str))

        # ── Columns + Expressions ─────────────────────────────────────────────
        cols, exprs = _extract_columns_and_expressions(stmt)
        all_columns.extend(cols)
        all_expressions.extend(exprs)

        # ── Column lineage ────────────────────────────────────────────────────
        all_lineage.extend(_derive_lineage(cols, exprs))

    return {
        "source_type":     "mapping_query",
        "statement_count": len(select_stmts),
        "tables":          all_tables,
        "joins":           all_joins,
        "columns":         all_columns,
        "column_lineage":  all_lineage,
        "expressions":     all_expressions,
    }
