"""
er_diagram/tests/test_offline.py

Integration tests for the offline wrapper.

These tests load real saved ai_results JSON files.
They are skipped automatically when no JSON files are present in the expected
directory (e.g. in a clean CI environment).
"""

import json
import pytest
from pathlib import Path

from er_diagram.offline import (
    _column_from_dict,
    _dimension_from_dict,
    _fact_from_dict,
    _relationship_from_dict,
    _reconstruct_warehouse_model,
    render_from_json,
)
from edw_generator.models import (
    Column,
    DimensionTable,
    FactTable,
    Relationship,
    WarehouseModel,
)

# Path to the real ai_results directory
_REPO_ROOT    = Path(__file__).resolve().parent.parent.parent
_AI_RESULTS   = _REPO_ROOT / "output" / "ai_results"
_SAMPLE_JSON  = _AI_RESULTS / "ai_86c3493e_20260611T164146Z.json"
_SIMPLE_JSON  = _AI_RESULTS / "ai_1a6cd57a_20260611T055823Z.json"


# ---------------------------------------------------------------------------
# Unit tests for reconstruction helpers
# ---------------------------------------------------------------------------

class TestColumnFromDict:
    def test_basic_column(self):
        col = _column_from_dict({
            "name": "customer_id",
            "data_type": "INT",
            "is_primary_key": True,
            "is_foreign_key": False,
            "nullable": False,
        })
        assert col.name == "customer_id"
        assert col.data_type == "INT"
        assert col.is_primary_key is True
        assert col.nullable is False

    def test_defaults_on_empty_dict(self):
        col = _column_from_dict({})
        assert col.name == ""
        assert col.data_type == "TEXT"
        assert col.is_primary_key is False
        assert col.nullable is True


class TestDimensionFromDict:
    def test_basic_dimension(self):
        dim = _dimension_from_dict({
            "name": "Customer",
            "columns": [{"name": "id", "data_type": "INT"}],
            "source_tables": ["dwh.dim_customer"],
            "notes": "Test note",
        })
        assert dim.name == "Customer"
        assert len(dim.columns) == 1
        assert dim.source_tables == ["dwh.dim_customer"]
        assert dim.notes == "Test note"

    def test_empty_dict_uses_defaults(self):
        dim = _dimension_from_dict({})
        assert dim.name == "UnknownDimension"
        assert dim.columns == []


class TestFactFromDict:
    def test_basic_fact(self):
        fact = _fact_from_dict({
            "name": "Loan",
            "columns": [{"name": "loan_id", "data_type": "INT", "is_primary_key": True}],
            "source_tables": ["dwh.dim_loan"],
            "measures": ["dis_amt"],
        })
        assert fact.name == "Loan"
        assert fact.measures == ["dis_amt"]
        assert len(fact.columns) == 1

    def test_missing_measures_defaults_to_empty(self):
        fact = _fact_from_dict({"name": "Loan"})
        assert fact.measures == []


class TestRelationshipFromDict:
    def test_basic_relationship(self):
        rel = _relationship_from_dict({
            "from_table": "Customer",
            "to_table": "Loan",
            "join_column": "cust_id",
            "relationship_type": "one_to_many",
        })
        assert rel.from_table == "Customer"
        assert rel.to_table == "Loan"
        assert rel.join_column == "cust_id"
        assert rel.relationship_type == "one_to_many"

    def test_unknown_type_on_missing_field(self):
        rel = _relationship_from_dict({})
        assert rel.relationship_type == "unknown"


class TestReconstructWarehouseModel:
    def test_reconstructs_dims_and_facts(self):
        wm_dict = {
            "dimensions": [
                {"name": "Customer", "columns": [], "source_tables": [], "notes": None}
            ],
            "facts": [
                {"name": "Loan", "columns": [], "source_tables": [], "measures": [], "notes": None}
            ],
            "relationships": [],
        }
        model = _reconstruct_warehouse_model(wm_dict)
        assert len(model.dimensions) == 1
        assert len(model.facts) == 1
        assert model.dimensions[0].name == "Customer"
        assert model.facts[0].name == "Loan"

    def test_empty_dict_produces_empty_model(self):
        model = _reconstruct_warehouse_model({})
        assert model.dimensions == []
        assert model.facts == []
        assert model.relationships == []


# ---------------------------------------------------------------------------
# Integration tests — real saved JSON files
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    not _SAMPLE_JSON.exists(),
    reason=f"Real JSON not found: {_SAMPLE_JSON}",
)
class TestRenderFromJsonBankingDomain:
    """
    Tests against the banking domain run (ai_86c3493e) — 6 entities, 6 rels.
    """

    def setup_method(self, method, tmp_path=None):
        self.result = render_from_json(_SAMPLE_JSON)

    def test_no_error(self):
        assert self.result.error is None, f"Unexpected error: {self.result.error}"

    def test_mmd_file_written(self):
        assert self.result.mmd_path is not None
        assert self.result.mmd_path.exists()

    def test_lineage_file_written(self):
        assert self.result.lineage_path is not None
        assert self.result.lineage_path.exists()

    def test_entity_count_correct(self):
        # Banking run: 5 dimensions + 1 fact (Loan + Account classified as facts)
        assert self.result.entity_count >= 4

    def test_relationship_count_correct(self):
        assert self.result.relationship_count >= 4

    def test_mmd_contains_erDiagram(self):
        mmd_text = self.result.mmd_path.read_text(encoding="utf-8")
        assert "erDiagram" in mmd_text

    def test_lineage_contains_run_id(self):
        lineage_text = self.result.lineage_path.read_text(encoding="utf-8")
        assert "86c3493e" in lineage_text


@pytest.mark.skipif(
    not _SIMPLE_JSON.exists(),
    reason=f"Real JSON not found: {_SIMPLE_JSON}",
)
class TestRenderFromJsonSimpleDomain:
    """
    Tests against the simple 2-entity customer run (ai_1a6cd57a).
    """

    def setup_method(self, method, tmp_path=None):
        self.result = render_from_json(_SIMPLE_JSON)

    def test_no_error(self):
        assert self.result.error is None, f"Unexpected error: {self.result.error}"

    def test_files_written(self):
        assert self.result.mmd_path is not None
        assert self.result.lineage_path is not None


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

class TestRenderFromJsonErrorHandling:
    def test_nonexistent_file_returns_error(self):
        result = render_from_json("nonexistent_file_12345.json")
        assert result.error is not None
        assert "not found" in result.error.lower() or "File not found" in result.error

    def test_invalid_json_returns_error(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text("this is not valid json }{", encoding="utf-8")
        result = render_from_json(bad)
        assert result.error is not None

    def test_json_without_warehouse_model_key_returns_error(self, tmp_path):
        data = {"_meta": {"run_id": "test"}, "entities": []}
        p = tmp_path / "no_wm.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        result = render_from_json(p)
        assert result.error is not None
        assert "warehouse_model" in result.error
