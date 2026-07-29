"""
er_diagram/tests/test_lineage_report.py

Unit tests for the lineage report renderer.
"""

import pytest
from edw_generator.models import (
    Column,
    DimensionTable,
    FactTable,
    Relationship,
    WarehouseModel,
)
from er_diagram.lineage_report import LOW_CONFIDENCE_THRESHOLD, render


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_model() -> WarehouseModel:
    customer = DimensionTable(
        name="Customer",
        columns=[
            Column(name="customer_id", data_type="INT", is_primary_key=True),
            Column(name="email",       data_type="TEXT", is_foreign_key=True,
                   references="Client.email"),
        ],
        source_tables=["dwh.dim_customer", "staging.lms_cust_stg1"],
        notes="Merged from two source tables.",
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
        notes=None,
    )
    rel = Relationship(
        from_table="Customer",
        to_table="Loan",
        join_column="cust_id",
        relationship_type="one_to_many",
    )
    return WarehouseModel(dimensions=[customer], facts=[loan], relationships=[rel])


def _make_ai_output(conf: float = 0.95) -> dict:
    return {
        "relationships": [
            {
                "from_entity": "Customer",
                "to_entity":   "Loan",
                "via_column":  "cust_id",
                "confidence":  conf,
            }
        ],
        "business_meaning": {
            "domain":            "Banking",
            "summary":           "A banking dataset.",
            "schema_readiness":  "partially_clean",
            "confidence":        0.85,
            "data_quality_flags": ["high_null_rate: email"],
            "recommendations":   ["Add surrogate PK"],
        },
    }


def _render(conf: float = 0.95) -> str:
    model      = _make_model()
    ai_output  = _make_ai_output(conf)
    conf_map   = {("Customer", "Loan", "cust_id"): conf}
    return render(model=model, ai_output=ai_output, run_id="testrun", confidence_map=conf_map)


# ---------------------------------------------------------------------------
# Report header
# ---------------------------------------------------------------------------

class TestReportHeader:
    def test_title_present(self):
        assert "EDW Lineage Report" in _render()

    def test_run_id_present(self):
        assert "testrun" in _render()

    def test_domain_present(self):
        assert "Banking" in _render()

    def test_schema_readiness_present(self):
        assert "partially_clean" in _render()


# ---------------------------------------------------------------------------
# Dimensions section
# ---------------------------------------------------------------------------

class TestDimensionsSection:
    def setup_method(self):
        self.report = _render()

    def test_dimension_heading_present(self):
        assert "## Dimension Tables" in self.report

    def test_customer_heading_present(self):
        assert "### Customer" in self.report

    def test_both_source_tables_listed(self):
        assert "dwh.dim_customer" in self.report
        assert "staging.lms_cust_stg1" in self.report

    def test_dimension_notes_present(self):
        assert "Merged from two source tables." in self.report

    def test_pk_listed(self):
        assert "customer_id" in self.report

    def test_fk_reference_listed(self):
        assert "Client.email" in self.report


# ---------------------------------------------------------------------------
# Fact tables section
# ---------------------------------------------------------------------------

class TestFactsSection:
    def setup_method(self):
        self.report = _render()

    def test_fact_heading_present(self):
        assert "## Fact Tables" in self.report

    def test_loan_heading_present(self):
        assert "### Loan" in self.report

    def test_measure_listed(self):
        assert "dis_amt" in self.report

    def test_source_table_listed(self):
        assert "dwh.dim_loan" in self.report


# ---------------------------------------------------------------------------
# Relationships section
# ---------------------------------------------------------------------------

class TestRelationshipsSection:
    def test_relationships_heading_present(self):
        assert "## Relationships" in _render()

    def test_relationship_row_present(self):
        report = _render(conf=0.95)
        assert "Customer" in report
        assert "Loan" in report
        assert "cust_id" in report

    def test_high_confidence_no_flag(self):
        report = _render(conf=0.95)
        assert "⚠" not in report

    def test_low_confidence_flag_present(self):
        report = _render(conf=0.60)
        assert "⚠" in report

    def test_low_confidence_legend_shown(self):
        report = _render(conf=0.60)
        assert "treat as provisional" in report

    def test_high_confidence_no_legend(self):
        report = _render(conf=0.95)
        assert "treat as provisional" not in report

    def test_threshold_boundary_no_flag(self):
        """Value exactly at threshold should NOT trigger flag."""
        report = _render(conf=LOW_CONFIDENCE_THRESHOLD)
        assert "⚠" not in report


# ---------------------------------------------------------------------------
# Data quality section
# ---------------------------------------------------------------------------

class TestDataQualitySection:
    def setup_method(self):
        self.report = _render()

    def test_data_quality_heading_present(self):
        assert "Data Quality" in self.report

    def test_flag_listed(self):
        assert "high_null_rate" in self.report

    def test_recommendation_listed(self):
        assert "Add surrogate PK" in self.report


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_empty_model_renders_without_error(self):
        report = render(
            model=WarehouseModel(),
            ai_output={},
            run_id="empty",
            confidence_map={},
        )
        assert "EDW Lineage Report" in report

    def test_unknown_join_column_shows_unknown(self):
        model = _make_model()
        model.relationships[0].join_column = "None"
        ai_output = _make_ai_output()
        report = render(
            model=model,
            ai_output=ai_output,
            run_id="nulltest",
            confidence_map={},
        )
        assert "unknown" in report
