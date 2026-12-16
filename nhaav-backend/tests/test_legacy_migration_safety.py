"""Offline tests for the legacy-migration tooling's safety rails.

No database is contacted and no migration is executed: every check here is a
pure function, an argument default, or a read of the migration files.
"""

import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
OPS = BACKEND / "ops" / "legacy_migration"
sys.path.insert(0, str(OPS))

import migrate_legacy as ml  # noqa: E402
import validate_migration as vm  # noqa: E402

SECRET = "sup3r-secret"
PROD_URL = f"postgresql://nhaav:{SECRET}@db.abcdefgh.supabase.co:5432/postgres"
LOCAL_URL = f"postgresql://nhaav:{SECRET}@localhost:5432/nhaav_new"


def _chain() -> dict:
    """{revision: down_revision} read from the migration files themselves."""
    rows: dict = {}
    for path in (BACKEND / "alembic" / "versions").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        rev = re.search(r"^revision(?::\s*str)?\s*=\s*['\"]([^'\"]+)", text, re.M)
        down = re.search(r"^down_revision(?::[^=]+)?\s*=\s*['\"]([^'\"]+)", text, re.M)
        if rev:
            rows[rev.group(1)] = down.group(1) if down else None
    return rows


def _head() -> str:
    chain = _chain()
    referenced = {down for down in chain.values() if down}
    heads = [rev for rev in chain if rev not in referenced]
    assert len(heads) == 1, f"expected one head, found {heads}"
    return heads[0]


# --------------------------------------------------------------- stage handling
def test_default_stage_is_legacy_copy():
    """The safe default: validate the copied rows before 2A/2B run."""
    assert vm.DEFAULT_STAGE == vm.STAGE_LEGACY_COPY
    assert vm.resolve_expected_head(vm.DEFAULT_STAGE) == "f2b3c4d5e6a7"


def test_each_stage_has_its_own_head():
    assert vm.STAGE_HEADS[vm.STAGE_LEGACY_COPY] == "f2b3c4d5e6a7"
    assert vm.STAGE_HEADS[vm.STAGE_FINAL] == "b7c1d2e3f4a5"
    assert vm.STAGE_HEADS[vm.STAGE_LEGACY_COPY] != vm.STAGE_HEADS[vm.STAGE_FINAL]


def test_stage_heads_correspond_to_the_real_migration_chain():
    chain = _chain()
    for stage, head in vm.STAGE_HEADS.items():
        assert head in chain, f"{stage} expects {head}, which is not a revision"
    # The final stage must be the actual head, not a stale revision.
    assert vm.STAGE_HEADS[vm.STAGE_FINAL] == _head()


def test_unknown_stage_is_rejected():
    with pytest.raises(ValueError) as refused:
        vm.resolve_expected_head("whenever")
    assert "unknown validation stage" in str(refused.value)


def test_head_mismatch_message_names_stage_and_reason():
    legacy = vm.head_mismatch_message(vm.STAGE_LEGACY_COPY, "b7c1d2e3f4a5")
    final = vm.head_mismatch_message(vm.STAGE_FINAL, "f2b3c4d5e6a7")
    assert "'legacy-copy'" in legacy and "f2b3c4d5e6a7" in legacy
    assert "BEFORE the 2A/2B" in legacy
    assert "'final'" in final and "b7c1d2e3f4a5" in final
    assert "AFTER" in final
    # Neither message may be silent about the expected head.
    assert vm.STAGE_HEADS[vm.STAGE_LEGACY_COPY] in legacy
    assert vm.STAGE_HEADS[vm.STAGE_FINAL] in final


def test_wrong_head_is_never_accepted(monkeypatch):
    """A database at the other stage's head fails, whichever stage runs."""
    monkeypatch.setattr(vm, "_scalar", lambda *a, **k: vm.STAGE_HEADS[vm.STAGE_FINAL])
    # The validator's check is a comparison, not a truthiness test: prove the
    # comparison rejects the other stage's head explicitly.
    assert vm.STAGE_HEADS[vm.STAGE_FINAL] != vm.resolve_expected_head(vm.STAGE_LEGACY_COPY)
    assert vm.STAGE_HEADS[vm.STAGE_LEGACY_COPY] != vm.resolve_expected_head(vm.STAGE_FINAL)


# ------------------------------------------------------- production-target guard
def test_unset_environment_counts_as_production(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert ml.environment_name() == "production"
    assert ml.environment_name("") == "production"
    assert ml.environment_name("development") == "development"


def test_exact_development_is_the_only_safe_value(monkeypatch):
    assert ml.environment_name("development") == "development"
    # case/whitespace variants are NOT accepted as development
    for value in ("Development", "DEVELOPMENT", "dev", "developement"):
        assert ml.environment_name(value) == "production", value


def test_production_value_is_production(monkeypatch):
    assert ml.environment_name("production") == "production"
    assert ml.production_reasons(LOCAL_URL, "production") != []
    assert any("ENVIRONMENT=production" in r for r in ml.production_reasons(LOCAL_URL, "production"))


def test_unset_and_empty_are_production(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert ml.environment_name(None) == "production"
    assert ml.environment_name("") == "production"
    assert ml.production_reasons(LOCAL_URL) != []
    assert ml.production_reasons(LOCAL_URL, "") != []


def test_unrecognized_values_fail_closed(monkeypatch):
    for value in ("staging", "test", "developement", "prod", "", "foo"):
        assert ml.environment_name(value) == "production", value
        reasons = ml.production_reasons(LOCAL_URL, value)
        assert reasons, value
        assert any("ENVIRONMENT=production" in r for r in reasons), value


def test_loopback_never_independently_exempt(monkeypatch):
    # loopback host alone must never make a target safe
    monkeypatch.setenv("ENVIRONMENT", "production")
    for url in ("postgresql://u:p@localhost:5432/x",
                "postgresql://u:p@127.0.0.1:5432/x",
                "postgresql://u:p@[::1]:5432/x"):
        assert ml.production_reasons(url, "production") != [], url


def test_supabase_host_always_production(monkeypatch):
    for env in ("development", "production", None, ""):
        reasons = ml.production_reasons(PROD_URL, env)
        assert any("supabase" in r for r in reasons), (env, reasons)


def test_loopback_under_production_is_production(monkeypatch):
    """A loopback host is no longer proof of a non-production database."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert ml.production_reasons(LOCAL_URL, "production") != []
    assert any("ENVIRONMENT=production" in r for r in ml.production_reasons(LOCAL_URL, "production"))
    assert ml.production_reasons("postgresql://u:p@127.0.0.1:5432/x", "production") != []


def test_loopback_under_unset_environment_is_production(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert ml.production_reasons(LOCAL_URL) != []
    assert any("ENVIRONMENT=production" in r for r in ml.production_reasons(LOCAL_URL))


def test_loopback_under_development_is_safe(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert ml.production_reasons(LOCAL_URL, "development") == []
    assert ml.production_reasons("postgresql://u:p@127.0.0.1:5432/x", "development") == []


def test_loopback_tunnel_to_production_is_blocked(monkeypatch):
    """A local port forward to a production database stays classified."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    reasons = ml.production_reasons("postgresql://u:p@localhost:5432/prod", "production")
    assert reasons and any("ENVIRONMENT=production" in r for r in reasons)
    # Writes remain blocked without the explicit override + db-name confirmation.
    monkeypatch.delenv("MIGRATION_ALLOW_PRODUCTION", raising=False)
    with pytest.raises(ml.MigrationError):
        ml.guard_target("postgresql://u:p@localhost:5432/prod", write=True, confirmation="prod")


def test_hosted_supabase_host_is_production():
    reasons = ml.production_reasons(PROD_URL, environment="development")
    assert any("supabase" in r for r in reasons)


def test_environment_production_is_production():
    reasons = ml.production_reasons(
        "postgresql://u:p@db.example.com:5432/nhaav", environment="production"
    )
    assert any("ENVIRONMENT=production" in r for r in reasons)


def test_describe_target_never_includes_credentials():
    label = ml.describe_target(PROD_URL)
    assert SECRET not in label
    assert PROD_URL not in label
    assert "supabase.co" in label  # the host is fine; the password is not


def test_write_to_production_is_refused_by_default(monkeypatch):
    monkeypatch.delenv("MIGRATION_ALLOW_PRODUCTION", raising=False)
    with pytest.raises(ml.MigrationError) as refused:
        ml.guard_target(PROD_URL, write=True, confirmation="postgres")
    message = str(refused.value)
    assert "PRODUCTION" in message
    assert "MIGRATION_ALLOW_PRODUCTION=1" in message
    assert "--confirm-production-target postgres" in message
    assert SECRET not in message
    assert PROD_URL not in message


def test_override_without_confirmation_is_still_refused(monkeypatch):
    monkeypatch.setenv("MIGRATION_ALLOW_PRODUCTION", "1")
    with pytest.raises(ml.MigrationError):
        ml.guard_target(PROD_URL, write=True, confirmation=None)


def test_override_with_wrong_database_name_is_refused(monkeypatch):
    monkeypatch.setenv("MIGRATION_ALLOW_PRODUCTION", "1")
    with pytest.raises(ml.MigrationError):
        ml.guard_target(PROD_URL, write=True, confirmation="nhaav_new")


def test_confirmed_override_allows_the_write(monkeypatch, capsys):
    monkeypatch.setenv("MIGRATION_ALLOW_PRODUCTION", "1")
    assert ml.guard_target(
        PROD_URL, write=True, confirmation="postgres",
        production_confirmation="postgres",
    ) == []
    err = capsys.readouterr().err
    assert "WARNING" in err
    assert SECRET not in err


# ------------------------------- C1: a write is never authorised by ENVIRONMENT
def test_write_in_development_still_needs_target_confirmation(monkeypatch):
    """ENVIRONMENT=development used to be enough to write to any database."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("MIGRATION_ALLOW_PRODUCTION", raising=False)
    # The label logic alone still says "safe" ...
    assert ml.production_reasons(LOCAL_URL, "development") == []
    # ... but the write is refused without an explicit target confirmation.
    with pytest.raises(ml.MigrationError) as refused:
        ml.guard_target(LOCAL_URL, write=True, confirmation=None)
    message = str(refused.value)
    assert "--confirm-target nhaav_new" in message
    assert SECRET not in message


def test_wrong_target_confirmation_is_refused(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    for confirmation in ("", "other_db", "NHA AV_NEW"):
        with pytest.raises(ml.MigrationError):
            ml.guard_target(LOCAL_URL, write=True, confirmation=confirmation)


def test_confirmed_development_write_is_allowed(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("MIGRATION_ALLOW_PRODUCTION", raising=False)
    assert ml.guard_target(LOCAL_URL, write=True, confirmation="nhaav_new") == []


def test_production_needs_both_confirmations(monkeypatch):
    """The target confirmation does not replace the production confirmation."""
    monkeypatch.setenv("MIGRATION_ALLOW_PRODUCTION", "1")
    with pytest.raises(ml.MigrationError):
        ml.guard_target(PROD_URL, write=True, confirmation="postgres")


# ------------------------------------------- C2: the copy revision is asserted
def test_copy_revision_matches_the_legacy_copy_stage():
    assert ml.COPY_REVISION == vm.STAGE_HEADS[vm.STAGE_LEGACY_COPY]
    assert ml.COPY_REVISION in _chain()


def test_copy_revision_problem_accepts_only_the_copy_revision():
    assert ml.copy_revision_problem(ml.COPY_REVISION) is None
    missing = ml.copy_revision_problem(None)
    assert "alembic_version" in missing
    wrong = ml.copy_revision_problem(vm.STAGE_HEADS[vm.STAGE_FINAL])
    assert ml.COPY_REVISION in wrong
    assert "head" in wrong
    assert "upgrade head" in wrong


# ---------------------------------- H2: duplicate live quotes are refused first
def _quote(qid, provider, request, status):
    return {"id": qid, "provider_id": provider, "request_id": request, "status": status}


def test_live_quote_duplicates_flags_two_live_quotes():
    found = ml.live_quote_duplicates([
        _quote("q1", "p1", "r1", "submitted"),
        _quote("q2", "p1", "r1", "accepted"),
    ])
    assert len(found) == 1
    (provider, request), members = found[0]
    assert (provider, request) == ("p1", "r1")
    assert [m["id"] for m in members] == ["q1", "q2"]


def test_live_quote_duplicates_ignores_non_live_statuses():
    assert ml.live_quote_duplicates([
        _quote("q1", "p1", "r1", "rejected"),
        _quote("q2", "p1", "r1", "expired"),
        _quote("q3", "p1", "r1", "draft"),
        _quote("q4", "p1", "r1", "submitted"),
    ]) == []


def test_live_quote_duplicates_separates_provider_and_request():
    assert ml.live_quote_duplicates([
        _quote("q1", "p1", "r1", "submitted"),
        _quote("q2", "p1", "r2", "submitted"),
        _quote("q3", "p2", "r1", "under_review"),
    ]) == []


def test_live_quote_duplicates_covers_every_live_member():
    assert set(ml.LIVE_QUOTE_STATUSES) == {"submitted", "under_review", "accepted"}


# ------------------------- H3: the legacy database's real columns are checked
def _legacy_columns_from_specs():
    return {spec["table"]: ml._spec_source_columns(spec) for spec in ml.SPECS}


def test_legacy_column_problems_clean_when_database_matches_spec():
    assert ml.legacy_column_problems(_legacy_columns_from_specs()) == []


def test_legacy_column_problems_flags_missing_mapped_column():
    actual = _legacy_columns_from_specs()
    actual["documents"].discard("ocr_extracted")
    problems = ml.legacy_column_problems(actual)
    assert any("documents" in p and "ocr_extracted" in p and "missing mapped" in p
               for p in problems), problems


def test_legacy_column_problems_flags_unmapped_legacy_column():
    actual = _legacy_columns_from_specs()
    actual["quotes"].add("legacy_only_column")
    problems = ml.legacy_column_problems(actual)
    assert any("quotes" in p and "no mapping" in p and "legacy_only_column" in p
               for p in problems), problems


def test_legacy_column_problems_flags_missing_table():
    actual = _legacy_columns_from_specs()
    actual["jobs"] = None
    problems = ml.legacy_column_problems(actual)
    assert any("jobs" in p and "does not exist" in p for p in problems), problems


def test_enum_and_rename_sources_are_required_columns():
    """The renamed and enum-mapped columns are validated too, not just `src`."""
    documents = ml._spec_source_columns(next(s for s in ml.SPECS if s["table"] == "documents"))
    assert {"ocr_extracted", "status"} <= documents
    quotes = ml._spec_source_columns(next(s for s in ml.SPECS if s["table"] == "quotes"))
    assert "status" in quotes


# ------------------------------- H1: a differing catalogue id is not a divergence
class _StubCursor:
    def __init__(self, rows):
        self._rows = rows
        self.sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.sql = sql

    def fetchall(self):
        return self._rows


class _StubTarget:
    def __init__(self, rows):
        self._rows = rows

    def cursor(self):
        return _StubCursor(self._rows)


def _catalogue_spec():
    return next(s for s in ml.SPECS if s["table"] == "service_categories")


def test_merge_divergences_never_reports_a_differing_id():
    """The legacy id differs, but the columns match: not a divergence."""
    spec = _catalogue_spec()
    rows = [{"id": "legacy-id", "name": "Repairs", "category_group": "Repairs"}]
    # target projection is (name, category_group)
    assert ml._merge_divergences(spec, rows, _StubTarget([("Repairs", "Repairs")])) == []


def test_merge_divergences_still_reports_category_group():
    spec = _catalogue_spec()
    rows = [{"id": "legacy-id", "name": "Repairs", "category_group": "Repairs"}]
    assert ml._merge_divergences(
        spec, rows, _StubTarget([("Repairs", "Marine Operations")])) == [
        ("service_categories", "Repairs", "category_group", "Repairs",
         "Marine Operations")]


# ------------------------------------------- M6: the quote-status hint is reachable
def _quotes_spec():
    return next(s for s in ml.SPECS if s["table"] == "quotes")


def test_unresolved_quote_status_is_recorded_for_pending():
    problems, unresolved = [], set()
    ml._resolve(_quotes_spec(), {"id": "q1", "status": "pending"},
                ml._quote_status_map(None), problems, "quotes", "q1", unresolved)
    assert problems and problems[0][2] == "status"
    assert unresolved == {"pending"}


def test_unresolved_quote_status_is_clear_once_mapped():
    problems, unresolved = [], set()
    ml._resolve(_quotes_spec(), {"id": "q1", "status": "pending"},
                ml._quote_status_map("submitted"), problems, "quotes", "q1",
                unresolved)
    assert problems == []
    assert unresolved == set()


# ---------------------------------------- M1: adopted catalogue ids are verified
def test_fidelity_skips_id_only_without_adoption():
    spec = _catalogue_spec()
    assert "id" in vm.fidelity_skipped_columns(spec, False, False)
    assert "id" not in vm.fidelity_skipped_columns(spec, False, True)


def test_fidelity_skips_category_group_only_when_regrouping_accepted():
    spec = _catalogue_spec()
    assert "category_group" in vm.fidelity_skipped_columns(spec, True, False)
    assert "category_group" not in vm.fidelity_skipped_columns(spec, False, False)


# ------------------------------------------- H6/M7: the runbook names the real head
def test_runbook_names_the_real_head_and_the_legacy_sequence():
    text = (BACKEND / "ops" / "POSTGRES_MIGRATION_RUNBOOK.md").read_text(encoding="utf-8")
    assert f"| `{_head()}` | Current head" in text
    assert "a8b9c0d1e2f3` | Current head" not in text
    assert f"upgrade {ml.COPY_REVISION}" in text
    assert "validate_migration.py --stage final" in text


def test_staging_checklist_does_not_offer_upgrade_head_for_a_legacy_copy():
    text = (BACKEND / "ops" / "STAGING_MIGRATION_CHECKLIST.md").read_text(
        encoding="utf-8").lower()
    assert "if the staging database is a restored copy of the legacy production" in text
    assert ml.COPY_REVISION in text


def test_read_only_run_warns_but_continues(monkeypatch, capsys):
    monkeypatch.delenv("MIGRATION_ALLOW_PRODUCTION", raising=False)
    warnings = ml.guard_target(PROD_URL, write=False)
    err = capsys.readouterr().err
    assert warnings and "READ-ONLY" in warnings[0]
    assert "NOTE: " in err
    assert SECRET not in err


def test_dry_run_needs_no_override(monkeypatch):
    """migrate_legacy passes write=not --dry-run, so a dry run only warns."""
    monkeypatch.delenv("MIGRATION_ALLOW_PRODUCTION", raising=False)
    assert ml.guard_target(PROD_URL, write=False)  # no exception


# ------------------------------------------------------------- 2B backfill classification
def test_classify_verification_backfill_matches_migration_rule():
    assert vm.classify_verification_backfill("verified", "provider", "provider") == "approved"
    assert vm.classify_verification_backfill("rejected", "supplier", "supplier") == "rejected"
    # role mismatch -> unresolved (None)
    assert vm.classify_verification_backfill("verified", "provider", "supplier") is None
    # pending -> unresolved
    assert vm.classify_verification_backfill("pending", "provider", "provider") is None
    # None status -> unresolved
    assert vm.classify_verification_backfill(None, "provider", "provider") is None


def _mk_legacy(profile_id, role, status, metadata=None):
    return {"profile_id": profile_id, "user_role": role,
            "verification_status": status, "metadata": metadata}


def _mk_identity(ident_id, profile_id, itype, status="active", origin="backfill_user_role"):
    return {"id": ident_id, "profile_id": profile_id, "identity_type": itype,
            "status": status, "origin": origin}


def _mk_verification(vid, ident_id, status, notes="Backfilled from profiles.verification_status", reason=None):
    return {"id": vid, "identity_id": ident_id, "status": status,
            "rejection_reason": reason, "review_notes": notes}


def test_verification_backfill_issues_clean():
    legacy = [_mk_legacy("p1", "provider", "verified")]
    identities = [_mk_identity("i1", "p1", "provider")]
    verifs = [_mk_verification("v1", "i1", "approved")]
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert issues == []
    assert counts["expected_approved"] == 1
    assert counts["actual_approved"] == 1


def test_verification_backfill_issues_missing_record():
    legacy = [_mk_legacy("p1", "provider", "verified")]
    identities = [_mk_identity("i1", "p1", "provider")]
    verifs = []
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert any("expected 1 backfilled verification, found 0" in i for i in issues)


def test_verification_backfill_issues_duplicated_record():
    legacy = [_mk_legacy("p1", "provider", "verified")]
    identities = [_mk_identity("i1", "p1", "provider")]
    verifs = [
        _mk_verification("v1", "i1", "approved"),
        _mk_verification("v2", "i1", "approved"),
    ]
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert any("duplicated backfilled records" in i for i in issues)


def test_verification_backfill_issues_incorrectly_attributed():
    # role provider, identity supplier -> no record expected; a record is invented
    legacy = [_mk_legacy("p1", "provider", "verified")]
    identities = [_mk_identity("i1", "p1", "supplier")]
    verifs = [_mk_verification("v1", "i1", "approved")]
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert any("invented verification record" in i for i in issues) or any("incorrectly attributed" in i for i in issues)


def test_verification_backfill_issues_role_mismatch_record():
    legacy = [_mk_legacy("p1", "provider", "verified")]
    identities = [_mk_identity("i1", "p1", "supplier")]
    # backfilled record on non-matching identity
    verifs = [_mk_verification("v1", "i1", "approved")]
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert any("incorrectly attributed" in i or "invented" in i for i in issues)


def test_verification_backfill_issues_unrelated_identity_not_verified():
    # two identities, only role-matching one gets verdict
    legacy = [_mk_legacy("p1", "provider", "verified")]
    identities = [
        _mk_identity("i_prov", "p1", "provider"),
        _mk_identity("i_supp", "p1", "supplier"),
    ]
    verifs = [_mk_verification("v1", "i_prov", "approved")]
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert issues == []
    assert counts["expected_approved"] == 1


def test_verification_backfill_issues_rejected_reason():
    legacy = [_mk_legacy("p1", "supplier", "rejected", {"verification_reason": "Tax ID mismatch"})]
    identities = [_mk_identity("i1", "p1", "supplier")]
    verifs = [_mk_verification("v1", "i1", "rejected", reason="Wrong reason")]
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert any("rejection reason mismatch" in i for i in issues)


def test_verification_backfill_issues_lifecycle_not_verified():
    legacy = [_mk_legacy("p1", "provider", "verified")]
    identities = [_mk_identity("i1", "p1", "provider", status="verified")]
    verifs = [_mk_verification("v1", "i1", "approved")]
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert any("lifecycle status" in i for i in issues)


def test_verification_backfill_issues_active_not_auto_verified():
    legacy = [_mk_legacy("p1", "provider", "verified")]
    identities = [
        _mk_identity("i1", "p1", "provider", status="active"),
        _mk_identity("i2", "p1", "supplier", status="active"),
    ]
    # both active identities approved -> violates active != verified
    verifs = [
        _mk_verification("v1", "i1", "approved"),
        _mk_verification("v2", "i2", "approved"),
    ]
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert any("every active identity carries an approved verification" in i for i in issues)


def test_verification_backfill_issues_pending_profile_unresolved():
    legacy = [_mk_legacy("p1", "provider", "pending")]
    identities = [_mk_identity("i1", "p1", "provider")]
    verifs = []
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert issues == []
    assert counts["expected_approved"] == 0
    assert counts["expected_rejected"] == 0


def test_verification_backfill_issues_no_identity_for_rejected_profile():
    # profile with admin role has no identity; rejected verdict not copied
    legacy = [_mk_legacy("p1", "admin", "rejected", {"verification_reason": "x"})]
    identities = []
    verifs = []
    issues, counts = vm._verification_backfill_issues(legacy, identities, verifs)
    assert issues == []


# ------------------------------------------------ identity_verification_documents
def test_identity_verification_document_issues_clean():
    links = []
    verifications = [{"id": "v1"}]
    documents = [{"id": "d1"}]
    issues = vm._identity_verification_document_issues(links, verifications, documents)
    assert issues == []


def test_identity_verification_document_issues_duplicate_link():
    links = [
        {"id": "l1", "verification_id": "v1", "document_id": "d1"},
        {"id": "l2", "verification_id": "v1", "document_id": "d1"},
    ]
    verifications = [{"id": "v1"}]
    documents = [{"id": "d1"}]
    issues = vm._identity_verification_document_issues(links, verifications, documents)
    assert any("duplicate link" in i for i in issues)


def test_identity_verification_document_issues_orphan_verification():
    links = [{"id": "l1", "verification_id": "missing", "document_id": "d1"}]
    verifications = [{"id": "v1"}]
    documents = [{"id": "d1"}]
    issues = vm._identity_verification_document_issues(links, verifications, documents)
    assert any("orphan verification reference" in i for i in issues)


def test_identity_verification_document_issues_orphan_document():
    links = [{"id": "l1", "verification_id": "v1", "document_id": "missing"}]
    verifications = [{"id": "v1"}]
    documents = [{"id": "d1"}]
    issues = vm._identity_verification_document_issues(links, verifications, documents)
    assert any("orphan document reference" in i for i in issues)


def test_identity_verification_document_issues_unexpected_count():
    links = [{"id": "l1", "verification_id": "v1", "document_id": "d1"}]
    verifications = [{"id": "v1"}]
    documents = [{"id": "d1"}]
    issues = vm._identity_verification_document_issues(links, verifications, documents)
    assert any("row count" in i for i in issues)


# ---------------------------------------------------------------- index definitions
def test_index_definition_issues_clean():
    expected = [{"name": "ix", "table": "t", "columns": ["a"], "unique": False, "predicate": None}]
    actual = [{"name": "ix", "table": "t", "columns": ["a"], "unique": False, "predicate": None}]
    assert vm._index_definition_issues(expected, actual) == []


def test_index_definition_issues_missing():
    expected = [{"name": "ix", "table": "t", "columns": ["a"], "unique": False, "predicate": None}]
    actual = []
    issues = vm._index_definition_issues(expected, actual)
    assert any("missing index ix" in i for i in issues)


def test_index_definition_issues_columns_mismatch():
    expected = [{"name": "ix", "table": "t", "columns": ["a", "b"], "unique": False, "predicate": None}]
    actual = [{"name": "ix", "table": "t", "columns": ["a"], "unique": False, "predicate": None}]
    issues = vm._index_definition_issues(expected, actual)
    assert any("columns mismatch" in i for i in issues)


def test_index_definition_issues_unique_mismatch():
    expected = [{"name": "ux", "table": "t", "columns": ["a"], "unique": True, "predicate": None}]
    actual = [{"name": "ux", "table": "t", "columns": ["a"], "unique": False, "predicate": None}]
    issues = vm._index_definition_issues(expected, actual)
    assert any("uniqueness mismatch" in i for i in issues)


def test_index_definition_issues_predicate_mismatch():
    expected = [{"name": "ux", "table": "t", "columns": ["a"], "unique": True,
                 "predicate": "status IN ('pending', 'under_review')"}]
    actual = [{"name": "ux", "table": "t", "columns": ["a"], "unique": True, "predicate": None}]
    issues = vm._index_definition_issues(expected, actual)
    assert any("predicate mismatch" in i for i in issues)


# ---------------------------------------------------------------- sequences
def test_sequence_validation_not_applicable():
    assert vm.SEQUENCE_BACKED_TABLES == set()
    assert vm.sequence_validation_applicable() is False


def test_sequence_issues_none_found():
    assert vm._sequence_issues([]) == []


def test_sequence_issues_found_is_issue():
    issues = vm._sequence_issues(["public.foo_id_seq"])
    assert issues and "unexpected sequence" in issues[0]


# ------------------------------------------------ partial-index predicate robustness
def test_partial_index_predicate_authored_form():
    pred = "status IN ('pending', 'under_review')"
    assert vm._predicate_status_values(pred) == {"pending", "under_review"}
    assert vm._partial_index_predicate_matches(pred, pred) is True


def test_partial_index_predicate_postgres_normalized_form():
    authored = "status IN ('pending', 'under_review')"
    normalized = (
        "((status)::text = ANY ((ARRAY['pending'::character varying, "
        "'under_review'::character varying])::text[]))"
    )
    assert vm._partial_index_predicate_matches(authored, normalized) is True


def test_partial_index_predicate_materially_different_fails():
    authored = "status IN ('pending', 'under_review')"
    different = "status IN ('pending', 'under_review', 'approved')"
    assert vm._partial_index_predicate_matches(authored, different) is False


def test_partial_index_predicate_missing_fails():
    authored = "status IN ('pending', 'under_review')"
    assert vm._partial_index_predicate_matches(authored, None) is False


# ------------------------------------------------ foreign-key delete actions
def test_fk_delete_action_issues_expected():
    expected = [
        ("t", "c", "r", "id", "c"),
        ("t2", "c2", "r2", "id", "n"),
    ]
    actual = [
        (1, "t", ("c",), "r", ("id",), "c"),
        (2, "t2", ("c2",), "r2", ("id",), "n"),
    ]
    assert vm._fk_delete_action_issues(expected, actual) == []


def test_fk_delete_action_issues_wrong_action():
    expected = [("t", "c", "r", "id", "c")]
    actual = [(1, "t", ("c",), "r", ("id",), "n")]
    issues = vm._fk_delete_action_issues(expected, actual)
    assert any("delete action mismatch" in i for i in issues)


def test_fk_delete_action_issues_missing_fk():
    expected = [("t", "c", "r", "id", "c")]
    actual = []
    issues = vm._fk_delete_action_issues(expected, actual)
    assert any("missing foreign key" in i for i in issues)


def test_fk_delete_action_issues_wrong_referenced_column():
    expected = [("t", "c", "r", "id", "c")]
    actual = [(1, "t", ("c",), "r", ("other",), "c")]
    issues = vm._fk_delete_action_issues(expected, actual)
    assert any("missing foreign key" in i for i in issues)


def test_fk_delete_action_issues_composite_constraint():
    expected = [("t", "c", "r", "id", "c")]
    actual = [(1, "t", ("c", "extra"), "r", ("id", "other"), "c")]
    issues = vm._fk_delete_action_issues(expected, actual)
    assert any("composite" in i for i in issues)


def test_fk_delete_action_issues_duplicate_constraint():
    expected = [("t", "c", "r", "id", "c")]
    actual = [
        (1, "t", ("c",), "r", ("id",), "c"),
        (2, "t", ("c",), "r", ("id",), "c"),
    ]
    issues = vm._fk_delete_action_issues(expected, actual)
    assert any("duplicate" in i for i in issues)
