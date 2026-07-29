"""
er_diagram/tests/test_mermaid_renderer.py

Unit tests for the Mermaid ERD renderer.
"""

import pytest
from edw_generator.models import (
    Column,
    DimensionTable,
    FactTable,
    Relationship,
    WarehouseModel,
)
from er_diagram.mermaid_renderer import (
    LOW_CONFIDENCE_THRESHOLD,
    _sanitise,
    render,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_model() -> WarehouseModel:
    """
    Minimal star-schema model:
        DIM Customer  (customer_id PK, name, email FK)
        FACT Loan     (loan_id PK, cust_id FK, dis_amt [measure])
        REL  Customer ||--o{ Loan via cust_id  (confidence 0.95)
    """
    customer = DimensionTable(
        name="Customer",
        columns=[
            Column(name="customer_id", data_type="INT",  is_primary_key=True),
            Column(name="name",        data_type="TEXT"),
            Column(name="email",       data_type="TEXT", is_foreign_key=True,
                   references="Client.email"),
        ],
        source_tables=["dwh.dim_customer"],
    )
    loan = FactTable(
        name="Loan",
        columns=[
            Column(name="loan_id",  data_type="INT",     is_primary_key=True),
            Column(name="cust_id",  data_type="TEXT",    is_foreign_key=True,
                   references="Customer.customer_id"),
            Column(name="dis_amt",  data_type="DECIMAL"),
        ],
        source_tables=["dwh.dim_loan"],
        measures=["dis_amt"],
    )
    rel = Relationship(
        from_table="Customer",
        to_table="Loan",
        join_column="cust_id",
        relationship_type="one_to_many",
    )
    return WarehouseModel(dimensions=[customer], facts=[loan], relationships=[rel])


# ---------------------------------------------------------------------------
# _sanitise helper
# ---------------------------------------------------------------------------

class TestSanitise:
    def test_plain_name_unchanged(self):
        assert _sanitise("Customer") == "Customer"

    def test_spaces_replaced_with_underscore(self):
        assert _sanitise("dim customer") == "dim_customer"

    def test_dots_replaced(self):
        assert _sanitise("dwh.dim_customer") == "dwh_dim_customer"

    def test_leading_digit_gets_prefix(self):
        assert _sanitise("1_table").startswith("t_")

    def test_empty_string_returns_unknown(self):
        assert _sanitise("") == "unknown"

    def test_consecutive_underscores_collapsed(self):
        result = _sanitise("foo__bar")
        assert "__" not in result


# ---------------------------------------------------------------------------
# render() — structure
# ---------------------------------------------------------------------------

class TestRenderStructure:
    def setup_method(self):
        self.model  = _make_model()
        self.output = render(self.model)

    def test_starts_with_erDiagram(self):
        assert "erDiagram" in self.output

    def test_dimension_section_comment_present(self):
        assert "DIMENSIONS" in self.output

    def test_fact_section_comment_present(self):
        assert "FACT TABLES" in self.output

    def test_relationship_section_comment_present(self):
        assert "RELATIONSHIPS" in self.output

    def test_customer_entity_in_output(self):
        assert "Customer" in self.output

    def test_loan_entity_in_output(self):
        assert "Loan" in self.output


# ---------------------------------------------------------------------------
# render() — column markers
# ---------------------------------------------------------------------------

class TestColumnMarkers:
    def setup_method(self):
        self.output = render(_make_model())

    def test_pk_marker_present(self):
        assert " PK" in self.output

    def test_fk_marker_present(self):
        assert " FK" in self.output

    def test_measure_annotation_present(self):
        # dis_amt is in measures → should have "measure" label
        assert '"measure"' in self.output


# ---------------------------------------------------------------------------
# render() — cardinality
# ---------------------------------------------------------------------------

class TestCardinality:
    def test_one_to_many_arrow(self):
        model  = _make_model()
        output = render(model)
        assert "||--o{" in output

    def test_one_to_one_arrow(self):
        model = _make_model()
        model.relationships[0].relationship_type = "one_to_one"
        output = render(model)
        assert "||--||" in output

    def test_many_to_many_arrow(self):
        model = _make_model()
        model.relationships[0].relationship_type = "many_to_many"
        output = render(model)
        assert "}o--o{" in output

    def test_unknown_type_uses_fallback(self):
        model = _make_model()
        model.relationships[0].relationship_type = "weird_type"
        output = render(model)
        # fallback cardinality should appear
        assert "..--o{" in output


# ---------------------------------------------------------------------------
# render() — confidence annotations
# ---------------------------------------------------------------------------

class TestConfidenceAnnotations:
    def test_high_confidence_no_comment(self):
        model = _make_model()
        conf_map = {("Customer", "Loan", "cust_id"): 0.95}
        output = render(model, confidence_map=conf_map)
        assert "LOW CONFIDENCE" not in output

    def test_low_confidence_adds_comment(self):
        model = _make_model()
        conf_map = {("Customer", "Loan", "cust_id"): 0.60}
        output = render(model, confidence_map=conf_map)
        assert "LOW CONFIDENCE" in output
        assert "0.60" in output

    def test_threshold_boundary_exactly_at_threshold(self):
        """Edge exactly at threshold should NOT trigger the comment."""
        model = _make_model()
        conf_map = {("Customer", "Loan", "cust_id"): LOW_CONFIDENCE_THRESHOLD}
        output = render(model, confidence_map=conf_map)
        assert "LOW CONFIDENCE" not in output

    def test_empty_confidence_map_no_comment(self):
        model  = _make_model()
        output = render(model, confidence_map={})
        assert "LOW CONFIDENCE" not in output


# ---------------------------------------------------------------------------
# render() — null / "None" join_column
# ---------------------------------------------------------------------------

class TestJoinColumnHandling:
    def test_none_string_replaced(self):
        model = _make_model()
        model.relationships[0].join_column = "None"
        output = render(model)
        assert "(via unknown)" in output

    def test_empty_string_replaced(self):
        model = _make_model()
        model.relationships[0].join_column = ""
        output = render(model)
        assert "(via unknown)" in output

    def test_real_join_column_used(self):
        model  = _make_model()
        output = render(model)
        assert "cust_id" in output


# ---------------------------------------------------------------------------
# render() — empty model edge case
# ---------------------------------------------------------------------------

class TestEmptyModel:
    def test_empty_model_renders_without_error(self):
        empty = WarehouseModel()
        output = render(empty)
        assert "erDiagram" in output

    def test_no_entity_blocks_in_empty_model(self):
        empty = WarehouseModel()
        output = render(empty)
        # Should not contain any entity blocks (ignoring the config header)
        clean_output = "\n".join(line for line in output.splitlines() if not line.strip().startswith("%%{init"))
        assert "{" not in clean_output
