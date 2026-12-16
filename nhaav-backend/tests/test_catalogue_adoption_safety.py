"""Safety checks for ``--adopt-catalogue-ids`` (offline, no database).

Adopting a legacy UUID rewrites the primary key of an already-seeded
``service_categories`` row. That is only safe when:

* no other target row already holds the legacy UUID, and
* no foreign key references ``service_categories.id``.

These tests read the copier by path and use scripted cursors, so they check the
SQL the copier issues and its refusal behaviour without connecting anywhere.
"""

import importlib.util
from pathlib import Path

import pytest

LEGACY_ID = "a2848490-eb46-4e94-864a-75201de687fb"
OTHER_ID = "b39595a1-fc57-4fa5-975b-86312ef7980c"
SEEDED_ID = "11111111-2222-3333-4444-555555555555"


def _migration_module():
    pytest.importorskip("psycopg2")
    path = (
        Path(__file__).resolve().parents[1]
        / "ops" / "legacy_migration" / "migrate_legacy.py"
    )
    spec = importlib.util.spec_from_file_location(
        "migrate_legacy_adoption_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _catalogue_spec(module):
    return next(s for s in module.SPECS if s["table"] == "service_categories")


class _ScriptedCursor:
    """Returns one queued result per execute(), like a real cursor."""

    def __init__(self, results):
        self._results = list(results)
        self.statements = []
        self.params = []
        self._current = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.statements.append(sql)
        self.params.append(params)
        self._current = self._results.pop(0) if self._results else []

    def fetchall(self):
        return list(self._current)

    def fetchone(self):
        return self._current[0] if self._current else None

    @property
    def rowcount(self):
        return 1

    @property
    def updated(self):
        return [s for s in self.statements if s.lstrip().upper().startswith("UPDATE")]


def test_a_free_legacy_uuid_can_be_adopted():
    """No owner and no foreign key: adoption is allowed."""
    module = _migration_module()
    spec = _catalogue_spec(module)
    # 1st query: owner of the legacy id -> nobody. 2nd: foreign keys -> none.
    cur = _ScriptedCursor([[], []])

    problems = module._adoption_problems(cur, spec, LEGACY_ID, "Cargo Survey")

    assert problems == []
    # The owner lookup asks about the id it is about to write, not the name.
    assert "WHERE id = %s" in cur.statements[0]
    assert cur.params[0] == (LEGACY_ID,)
    # The foreign-key check is scoped to the catalogue table.
    assert "confrelid" in cur.statements[1]
    assert cur.params[1] == ('public."service_categories"',)

    assert module._adopt_catalogue_id(cur, spec, LEGACY_ID, "Cargo Survey") == 1
    assert len(cur.updated) == 1


def test_a_uuid_that_already_belongs_to_another_category_is_refused():
    """Twin rows must never share one id; both names and ids are reported."""
    module = _migration_module()
    spec = _catalogue_spec(module)
    cur = _ScriptedCursor([[("Engine Repair", LEGACY_ID)], []])

    problems = module._adoption_problems(cur, spec, LEGACY_ID, "Cargo Survey")

    assert len(problems) == 1
    message = problems[0]
    assert "Cargo Survey" in message
    assert "Engine Repair" in message
    assert LEGACY_ID in message


def test_a_foreign_key_to_the_catalogue_pk_makes_adoption_unsafe():
    """A dependent table would silently follow the rewritten id."""
    module = _migration_module()
    spec = _catalogue_spec(module)
    cur = _ScriptedCursor(
        [[], [("services", "services_category_id_fkey")]])

    problems = module._adoption_problems(cur, spec, LEGACY_ID, "Cargo Survey")

    assert len(problems) == 1
    assert "services_category_id_fkey" in problems[0]
    assert "service_categories.id" in problems[0]


def test_both_conditions_are_reported_together():
    module = _migration_module()
    spec = _catalogue_spec(module)
    cur = _ScriptedCursor(
        [[("Engine Repair", LEGACY_ID)],
         [("services", "services_category_id_fkey")]])

    problems = module._adoption_problems(cur, spec, LEGACY_ID, "Cargo Survey")

    assert len(problems) == 2


def test_guarded_adoption_refuses_without_writing():
    """The guard raises and issues no UPDATE, so the transaction can roll back."""
    module = _migration_module()
    spec = _catalogue_spec(module)
    cur = _ScriptedCursor(
        [[], [("services", "services_category_id_fkey")]])

    with pytest.raises(module.MigrationError) as excinfo:
        module._adopt_catalogue_id_guarded(cur, spec, LEGACY_ID, "Cargo Survey")

    assert "service_categories.id" in str(excinfo.value)
    assert cur.updated == []


def test_guarded_adoption_writes_when_safe():
    module = _migration_module()
    spec = _catalogue_spec(module)
    cur = _ScriptedCursor([[], []])

    updated = module._adopt_catalogue_id_guarded(
        cur, spec, LEGACY_ID, "Cargo Survey")

    assert updated == 1
    assert len(cur.updated) == 1
    assert cur.updated[0].lstrip().upper().startswith("UPDATE")


def test_owner_lookup_does_not_accept_a_name_match_as_proof():
    """Same name, different id: the copier's decision is still 'adopt', and the
    owner check is what proves the UUID is free."""
    module = _migration_module()
    assert module._catalogue_id_decision(
        "service_categories", SEEDED_ID, OTHER_ID, True) == "adopt"
