"""Offline tests for the confirmed V1 request-type and job mapping decisions.

No database is contacted and no migration runs: every check is a pure function,
an argument default, or a read of the legacy schema and the copy spec.
"""

import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
OPS = BACKEND / "ops" / "legacy_migration"
sys.path.insert(0, str(OPS))

import migrate_legacy as ml  # noqa: E402
import validate_migration as vm  # noqa: E402


def _spec(table):
    return next(s for s in ml.SPECS if s["table"] == table)


def _legacy_request_block() -> str:
    text = (OPS / "legacy_schema.sql").read_text(encoding="utf-8")
    start = text.index("CREATE TABLE service_requests")
    end = text.index("CREATE INDEX ix_service_requests_id")
    return text[start:end]


# ------------------------------------------- 1. what the legacy data can decide
def test_legacy_service_requests_has_no_request_type_column():
    """The split cannot be copied: the legacy table stores no discriminator."""
    block = _legacy_request_block()
    assert "request_type" not in block
    # The only descriptive fields are free text and shared by both kinds.
    for column in ("service_type", "port", "description", "urgency", "status"):
        assert column in block


def test_supply_wording_is_a_supply_signal():
    value, why = ml.request_type_evidence("Spare parts for main engine", [])
    assert value == "supply"
    assert "service_type wording" in why


def test_provider_only_quotes_are_a_service_signal():
    value, why = ml.request_type_evidence("Hull Inspection", ["provider", "provider"])
    assert value == "service"
    assert "provider account" in why


def test_supplier_only_quotes_are_a_supply_signal():
    value, why = ml.request_type_evidence("Hull Inspection", ["supplier"])
    assert value == "supply"
    assert "supplier account" in why


def test_no_quotes_and_no_supply_wording_is_ambiguous():
    value, why = ml.request_type_evidence("Cargo Survey", [])
    assert value is None
    assert "no supply wording and no quotes" in why


def test_disagreeing_signals_are_ambiguous_not_a_guess():
    """A row named "Supply" but quoted only by a provider account is refused."""
    value, why = ml.request_type_evidence("Supply", ["provider"])
    assert value is None
    assert "signals disagree" in why


def test_mixed_or_unknown_roles_are_ambiguous():
    assert ml.request_type_evidence("Hull Inspection", ["provider", "admin"])[0] is None
    assert ml.request_type_evidence("Hull Inspection", ["admin"])[0] is None


# ---------------------------------------- 2. the plan applies decisions safely
_ROWS = [
    {"id": "r-service", "service_type": "Hull Inspection"},
    {"id": "r-supply", "service_type": "Supply"},
    {"id": "r-unknown", "service_type": "Cargo Survey"},
]
_ROLES = {"r-service": ["provider"], "r-supply": ["supplier"]}


def test_plan_infers_from_evidence_and_lists_the_rest_as_ambiguous():
    decided, inferred, ambiguous, disagreements, unknown = ml.request_type_plan(
        _ROWS, _ROLES)
    assert decided == {"r-service": "service", "r-supply": "supply"}
    assert {row[0] for row in inferred} == {"r-service", "r-supply"}
    assert [row[0] for row in ambiguous] == ["r-unknown"]
    assert disagreements == [] and unknown == []


def test_plan_ambiguous_row_is_resolved_only_by_an_explicit_decision():
    decided, _i, ambiguous, _d, _u = ml.request_type_plan(
        _ROWS, _ROLES, {"r-unknown": "service"})
    assert decided["r-unknown"] == "service"
    assert ambiguous == []


def test_plan_reports_a_decision_that_contradicts_the_evidence():
    decided, _i, _a, disagreements, _u = ml.request_type_plan(
        _ROWS, _ROLES, {"r-supply": "service"})
    assert decided["r-supply"] == "service", "the operator's decision wins"
    assert disagreements and disagreements[0][:3] == ("r-supply", "service", "supply")


def test_plan_reports_decisions_that_match_no_legacy_request():
    _d, _i, _a, _dis, unknown = ml.request_type_plan(
        _ROWS, _ROLES, {"stale-id": "supply"})
    assert unknown == [("stale-id", "supply")]


def test_plan_without_quotes_refuses_to_classify():
    decided, _i, ambiguous, _d, _u = ml.request_type_plan(
        [{"id": "r1", "service_type": "Engine Repair"}], {})
    assert decided == {}
    assert [row[0] for row in ambiguous] == ["r1"]


# --------------------------------------------- 3. the decision file is strict
def test_decision_file_loads_valid_values_and_skips_notes(tmp_path):
    path = tmp_path / "types.json"
    path.write_text(json.dumps({
        "_comment": "decided on 2026-12-09",
        "r1": "service",
        "r2": "supply",
    }), encoding="utf-8")
    assert ml.load_request_type_map(path) == {"r1": "service", "r2": "supply"}


def test_decision_file_refuses_an_unknown_value(tmp_path):
    path = tmp_path / "types.json"
    path.write_text(json.dumps({"r1": "procurement"}), encoding="utf-8")
    with pytest.raises(ml.MigrationError) as refused:
        ml.load_request_type_map(path)
    assert "service" in str(refused.value) and "supply" in str(refused.value)


def test_decision_file_refuses_a_non_object(tmp_path):
    path = tmp_path / "types.json"
    path.write_text(json.dumps(["service"]), encoding="utf-8")
    with pytest.raises(ml.MigrationError) as refused:
        ml.load_request_type_map(path)
    assert "JSON object" in str(refused.value)


def test_decision_file_refuses_invalid_json(tmp_path):
    path = tmp_path / "types.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ml.MigrationError) as refused:
        ml.load_request_type_map(path)
    assert "not valid JSON" in str(refused.value)


def test_decision_file_refuses_a_missing_file(tmp_path):
    with pytest.raises(ml.MigrationError) as refused:
        ml.load_request_type_map(tmp_path / "absent.json")
    assert "cannot read" in str(refused.value)


# ------------------------------------------- 4. the copy spec uses the decisions
def test_request_type_is_a_per_row_decision_not_a_constant():
    how = _spec("service_requests")["columns"]["request_type"]
    assert how == ("rowmap", "request_type")


def test_resolve_records_a_missing_request_type_decision():
    problems = []
    ml._resolve(_spec("service_requests"),
                {"id": "r1", "service_type": "Cargo Survey"},
                {}, problems, "service_requests", "r1")
    assert problems and problems[0][2] == "request_type"


def test_resolve_uses_the_decided_request_type():
    spec = _spec("service_requests")
    problems = []
    values = ml._resolve(spec, {"id": "r1", "service_type": "Cargo Survey",
                               "urgency": "low", "status": "open"},
                         {}, problems, "service_requests", "r1",
                         request_types={"r1": "supply"})
    assert problems == []
    assert dict(zip(spec["columns"], values))["request_type"] == "supply"


# ---------------------------------------------- 5. job stage has no invented data
def test_job_stage_map_covers_every_legacy_job_status():
    assert set(ml.ENUM_MAPS["jobstage"]) == set(ml.ENUM_MAPS["jobstatus"])


def test_job_stage_is_derived_from_status_not_a_constant():
    how = _spec("jobs")["columns"]["current_stage"]
    assert how == ("enum", "jobstage", "status")


@pytest.mark.parametrize("status,stage", [
    ("active", "accepted"),
    ("completed", "completed"),
    ("cancelled", "cancelled"),
])
def test_resolve_job_keeps_status_and_derives_only_the_stage(status, stage):
    spec = _spec("jobs")
    problems = []
    values = ml._resolve(spec, {"id": "j1", "status": status},
                         {}, problems, "jobs", "j1")
    row = dict(zip(spec["columns"], values))
    assert problems == []
    assert row["status"] == status
    assert row["current_stage"] == stage


def test_job_progress_is_never_invented():
    spec = _spec("jobs")
    assert spec["columns"]["completion_percentage"] == ("const", 0)
    assert spec["columns"]["progress"] is None
    problems = []
    values = ml._resolve(spec, {"id": "j1", "status": "completed"},
                         {}, problems, "jobs", "j1")
    row = dict(zip(spec["columns"], values))
    assert row["completion_percentage"] == 0
    assert row["progress"] is None


def test_job_timestamps_and_ids_are_copied_verbatim():
    columns = _spec("jobs")["columns"]
    for column in ("id", "request_id", "provider_id", "quote_id",
                   "started_at", "completed_at", "created_at"):
        assert columns[column] == ("src", column)


# ------------------------------------- 6. the validator expects the same values
def test_validator_expects_the_decided_request_type():
    assert vm._expected_value(("rowmap", "request_type"), {"id": "r1"}, {},
                              {"r1": "supply"}) == "supply"


def test_validator_has_no_expectation_without_a_decision():
    assert vm._expected_value(("rowmap", "request_type"), {"id": "r1"}, {}, {}) is None


def test_validator_expects_the_derived_job_stage():
    assert vm._expected_value(("enum", "jobstage", "status"),
                              {"status": "completed"}, {}) == "completed"
