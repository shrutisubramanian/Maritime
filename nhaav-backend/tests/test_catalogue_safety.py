"""Catalogue and legacy-migration safety (list-independent subset).

Covers:

* an ordinary seed run never rewrites an existing row's ``category_group``, id
  or name, never deletes a row, and inserts only names that are absent
* repeated seed runs are idempotent
* arbitrary free-text listing categories never create an approved navigation
  group or capability, never create a catalogue entry, and never retire a
  curated group
* a legacy catalogue UUID that collides with a seeded name is reported or
  deliberately adopted — never silently discarded

The owner-approved 36-service V1 list and its nine navigation groups are
deliberately NOT encoded here. They are still being decided, and a test pinned to
a guessed list would freeze the wrong catalogue. These tests assert BEHAVIOUR of
the seed and migration code, not the contents of the taxonomy.
"""

import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.service import Service
from app.models.service_category import ServiceCategory
from app.models.vendor_category import VendorCategory, VendorType
from app.seed_services import seed_service_categories
from app.service_catalogue import ALL_SERVICE_NAMES, SERVICE_CATALOGUE
from app.services.vendor_taxonomy_service import VendorTaxonomyService

#: A real-looking legacy id, so an id assertion cannot pass by accident.
LEGACY_ID = uuid.UUID("a2848490-eb46-4e94-864a-75201de687fb")
SEEDED_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")


def _db():
    # `app.models` registers every mapper, so create_all builds the full schema
    # the seed and taxonomy services expect.
    import app.models  # noqa: F401

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def _add_catalogue(db):
    for group, names in SERVICE_CATALOGUE:
        for name in names:
            db.add(ServiceCategory(name=name, category_group=group))
    db.commit()


def _free_text_listing(db, category, name="Ad hoc welding"):
    """A provider listing — the free text the taxonomy must ignore."""
    db.add(Service(provider_id=uuid.uuid4(), name=name, category=category))
    db.commit()


# --------------------------------------------------------------- seed: A
def test_seed_preserves_an_existing_rows_id_name_and_group():
    """Requirement 1-3: an existing row is read-only for the seed."""
    db = _db()
    # "Cargo Survey" exists in the catalogue under "Inspections & Surveys";
    # this row carries the production legacy grouping instead.
    db.add(ServiceCategory(id=LEGACY_ID, name="Cargo Survey",
                           category_group="Inspections"))
    db.commit()

    seed_service_categories(db)

    row = db.query(ServiceCategory).filter_by(name="Cargo Survey").one()
    assert row.id == LEGACY_ID, "the seed must not change an existing id"
    assert row.name == "Cargo Survey", "the seed must not rename a row"
    assert row.category_group == "Inspections", (
        "the seed must not overwrite a stored category_group with the "
        "catalogue's current grouping"
    )
    assert row.category_group != "Inspections & Surveys"
    db.close()


def test_seed_inserts_only_names_that_are_absent():
    """Requirement 5: missing names are inserted, present ones are left alone."""
    db = _db()
    _add_catalogue(db)
    # Remove one catalogue name so the seed has exactly one gap to fill.
    db.query(ServiceCategory).filter_by(name="Cargo Survey").delete()
    db.commit()
    assert db.query(ServiceCategory).count() == len(ALL_SERVICE_NAMES) - 1

    result = seed_service_categories(db)

    assert result["inserted"] == 1
    assert result["preserved"] == len(ALL_SERVICE_NAMES) - 1
    assert db.query(ServiceCategory).count() == len(ALL_SERVICE_NAMES)
    # The gap is filled from the catalogue's own grouping, because the row is
    # CREATED here rather than matched.
    restored = db.query(ServiceCategory).filter_by(name="Cargo Survey").one()
    assert restored.category_group == "Inspections & Surveys"
    db.close()


def test_seed_never_deletes_a_row_it_does_not_recognise():
    """Requirement 4: a legacy row outside the catalogue survives untouched."""
    db = _db()
    db.add(ServiceCategory(name="Legacy Only Service", category_group="Legacy"))
    db.commit()

    seed_service_categories(db)

    legacy = db.query(ServiceCategory).filter_by(name="Legacy Only Service").one()
    assert legacy.category_group == "Legacy"
    assert db.query(ServiceCategory).count() == len(ALL_SERVICE_NAMES) + 1
    db.close()


def test_repeated_seed_runs_are_idempotent():
    """Requirement 6: a second run changes nothing at all."""
    db = _db()
    db.add(ServiceCategory(id=LEGACY_ID, name="Cargo Survey",
                           category_group="Inspections"))
    db.commit()

    first = seed_service_categories(db)
    snapshot = {
        (r.id, r.name, r.category_group)
        for r in db.query(ServiceCategory).all()
    }
    count_after_first = db.query(ServiceCategory).count()

    second = seed_service_categories(db)

    assert first["inserted"] == len(ALL_SERVICE_NAMES) - 1
    assert second["inserted"] == 0
    assert second["preserved"] == len(ALL_SERVICE_NAMES)
    assert db.query(ServiceCategory).count() == count_after_first
    assert {
        (r.id, r.name, r.category_group)
        for r in db.query(ServiceCategory).all()
    } == snapshot
    db.close()


# -------------------------------------------------- taxonomy: B (free text)
def test_free_text_listing_category_creates_no_navigation_group_or_capability():
    """Requirement 6: listing text is not taxonomy."""
    db = _db()
    _add_catalogue(db)
    _free_text_listing(db, category="ZZ Arbitrary Vendor Text")

    VendorTaxonomyService.ensure_seeded(db)

    categories = VendorTaxonomyService.categories(
        db, VendorType.provider, include_inactive=True
    )
    assert "ZZ Arbitrary Vendor Text" not in {c.name for c in categories}
    capabilities = {s.name for c in categories for s in c.subcategories}
    assert "Ad hoc welding" not in capabilities
    db.close()


def test_free_text_listing_category_creates_no_catalogue_entry():
    """Requirement 6: and it never reaches the approved catalogue either."""
    db = _db()
    _add_catalogue(db)
    before = db.query(ServiceCategory).count()
    _free_text_listing(db, category="ZZ Arbitrary Vendor Text")

    VendorTaxonomyService.ensure_seeded(db)
    seed_service_categories(db)

    assert db.query(ServiceCategory).count() == before
    assert db.query(ServiceCategory).filter_by(
        name="ZZ Arbitrary Vendor Text"
    ).first() is None
    db.close()


def test_free_text_does_not_retire_a_curated_group():
    """Requirement 7: a curated group stays active regardless of listing text.

    A group an administrator created is not derived from listings, so the
    presence or absence of free text must not deactivate it.
    """
    db = _db()
    _add_catalogue(db)
    curated = VendorCategory(
        vendor_type=VendorType.provider,
        name="Curated Bespoke Group",
        sort_order=0,
        created_by=uuid.uuid4(),
    )
    db.add(curated)
    db.commit()

    _free_text_listing(db, category="ZZ Arbitrary Vendor Text")
    VendorTaxonomyService.ensure_seeded(db)

    db.refresh(curated)
    assert curated.is_active is True
    db.close()


def test_listing_text_neither_creates_nor_deactivates_a_group():
    """Requirement 7: free text is not taxonomy, in either direction.

    Seeding must not promote a group because of listing text — and, since
    Implementation 1B, it must not retire one either. A group that already
    exists is left exactly as it is.
    """
    db = _db()
    _add_catalogue(db)
    auto_group = VendorCategory(
        vendor_type=VendorType.provider, name="ZZ Arbitrary Vendor Text", sort_order=0
    )
    db.add(auto_group)
    db.commit()

    _free_text_listing(db, category="ZZ Arbitrary Vendor Text")
    VendorTaxonomyService.ensure_seeded(db)

    db.refresh(auto_group)
    assert auto_group.is_active is True, (
        "seeding must not change an existing category's is_active value"
    )
    db.close()


# ------------------------------------------- legacy migration: C (C's UUIDs)
def _migration_module():
    """Load the ops script by path; it is not an importable package."""
    pytest.importorskip("psycopg2")
    path = (
        Path(__file__).resolve().parents[1]
        / "ops" / "legacy_migration" / "migrate_legacy.py"
    )
    spec = importlib.util.spec_from_file_location("migrate_legacy_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _catalogue_spec(module):
    return next(s for s in module.SPECS if s["table"] == "service_categories")


class _FakeCursor:
    def __init__(self, rows):
        self._rows = list(rows)
        self.statements = []
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.statements.append(sql)
        self.params = params

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    @property
    def rowcount(self):
        return 1


class _FakeTarget:
    def __init__(self, rows):
        self.cursor_obj = _FakeCursor(rows)

    def cursor(self):
        return self.cursor_obj


def test_catalogue_spec_still_matches_on_name_and_carries_the_id():
    module = _migration_module()
    spec = _catalogue_spec(module)
    assert spec["match_on"] == "name"
    assert "id" in spec["columns"]


def test_name_match_with_a_different_id_is_reported():
    """Requirement 8: the conflict is surfaced, not swallowed."""
    module = _migration_module()
    spec = _catalogue_spec(module)
    legacy_rows = [{"id": LEGACY_ID, "name": "Cargo Survey",
                    "category_group": "Inspections"}]
    target = _FakeTarget([("Cargo Survey", SEEDED_ID)])

    conflicts = module._catalogue_id_conflicts(spec, legacy_rows, target)

    assert conflicts == [
        ("service_categories", "Cargo Survey", LEGACY_ID, SEEDED_ID)
    ]


def test_name_match_with_the_same_id_is_not_a_conflict():
    module = _migration_module()
    spec = _catalogue_spec(module)
    legacy_rows = [{"id": LEGACY_ID, "name": "Cargo Survey",
                    "category_group": "Inspections"}]
    target = _FakeTarget([("Cargo Survey", LEGACY_ID)])

    assert module._catalogue_id_conflicts(spec, legacy_rows, target) == []


def test_absent_name_is_not_a_conflict():
    module = _migration_module()
    spec = _catalogue_spec(module)
    legacy_rows = [{"id": LEGACY_ID, "name": "Cargo Survey",
                    "category_group": "Inspections"}]
    target = _FakeTarget([("Some Other Service", SEEDED_ID)])

    assert module._catalogue_id_conflicts(spec, legacy_rows, target) == []


def test_a_name_match_is_never_treated_as_id_proof():
    module = _migration_module()
    assert module._catalogue_id_decision(
        "service_categories", LEGACY_ID, SEEDED_ID, False
    ) == "conflict"
    assert module._catalogue_id_decision(
        "service_categories", LEGACY_ID, SEEDED_ID, True
    ) == "adopt"
    assert module._catalogue_id_decision(
        "service_categories", LEGACY_ID, LEGACY_ID, True
    ) == "same"
    # Adoption is authorised for the catalogue only.
    assert module._catalogue_id_decision(
        "profiles", LEGACY_ID, SEEDED_ID, True
    ) == "conflict"


def test_adoption_rewrites_the_seeded_row_to_the_legacy_id():
    """Requirement 8: the safe preservation path keeps the legacy UUID."""
    module = _migration_module()
    spec = _catalogue_spec(module)
    cursor = _FakeCursor([])

    updated = module._adopt_catalogue_id(cursor, spec, LEGACY_ID, "Cargo Survey")

    assert updated == 1
    assert "UPDATE" in cursor.statements[-1].upper()
    assert cursor.params == (LEGACY_ID, "Cargo Survey")
