"""Seeding never changes an existing category's status (Implementation 1B).

``VendorTaxonomyService.ensure_seeded`` fills in approved groups and capabilities
that are missing, and changes nothing else. It must not retire a category, must
not reactivate a dormant one, and must not touch a company's selections:
catalogue cleanup and retirement are explicit, separately approved administrative
operations, not a side effect of the read path that runs when the marketplace
sidebar is opened.

Supplier taxonomy behaviour is out of scope here and is only asserted as
unchanged.
"""

import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.profile import Profile
from app.models.service_category import ServiceCategory
from app.models.vendor_category import (
    ProfileSubcategory,
    VendorCategory,
    VendorSubcategory,
    VendorType,
)
from app.service_catalogue import SERVICE_CATALOGUE
from app.services.vendor_taxonomy_service import VendorTaxonomyService


def _db():
    # `app.models` registers every mapper, so create_all builds the full schema.
    import app.models  # noqa: F401

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def _add_catalogue(db):
    for group, names in SERVICE_CATALOGUE:
        for name in names:
            db.add(ServiceCategory(name=name, category_group=group))
    db.commit()


def _provider_group(db, name, **kwargs):
    category = VendorCategory(
        vendor_type=VendorType.provider, name=name, sort_order=0, **kwargs
    )
    db.add(category)
    db.commit()
    return category


# ------------------------------------------------ status is never rewritten
def test_unassigned_existing_provider_category_stays_active():
    """A category no company uses is still not the seed's to retire."""
    db = _db()
    _add_catalogue(db)
    orphan = _provider_group(db, "Bespoke Group Nobody Uses")

    VendorTaxonomyService.ensure_seeded(db)

    db.refresh(orphan)
    assert orphan.is_active is True
    db.close()


def test_category_used_through_profile_subcategories_stays_active():
    """Capability usage alone keeps the category, with its links intact."""
    db = _db()
    _add_catalogue(db)
    group = _provider_group(db, "Bespoke Group With Capabilities")
    sub = VendorSubcategory(category_id=group.id, name="Bespoke Capability")
    db.add(sub)
    db.flush()

    profile = Profile(user_id=uuid.uuid4())
    db.add(profile)
    db.flush()
    db.add(ProfileSubcategory(profile_id=profile.id, subcategory_id=sub.id))
    db.commit()

    VendorTaxonomyService.ensure_seeded(db)

    db.refresh(group)
    assert group.is_active is True
    assert db.query(ProfileSubcategory).filter_by(
        profile_id=profile.id
    ).count() == 1
    db.close()


def test_existing_inactive_category_stays_inactive():
    """The converse: seeding must not reactivate a dormant category either."""
    db = _db()
    _add_catalogue(db)
    dormant = _provider_group(db, "Switched Off By An Admin", is_active=False)

    VendorTaxonomyService.ensure_seeded(db)

    db.refresh(dormant)
    assert dormant.is_active is False
    db.close()


def test_supplier_categories_are_untouched():
    """Requirement 7: supplier taxonomy behaviour does not change."""
    db = _db()
    _add_catalogue(db)
    supplier = VendorCategory(
        vendor_type=VendorType.supplier, name="Ship Chandlers", sort_order=0
    )
    db.add(supplier)
    db.commit()

    VendorTaxonomyService.ensure_seeded(db)

    db.refresh(supplier)
    assert supplier.is_active is True
    db.close()


# --------------------------------------------- seeding still adds what is new
def test_approved_catalogue_groups_and_capabilities_are_still_seeded():
    db = _db()
    _add_catalogue(db)

    VendorTaxonomyService.ensure_seeded(db)

    categories = VendorTaxonomyService.categories(
        db, VendorType.provider, include_inactive=True
    )
    names = {c.name for c in categories}
    assert {group for group, _ in SERVICE_CATALOGUE} <= names
    capabilities = {s.name for c in categories for s in c.subcategories}
    assert "Machinery Repairs" in capabilities
    db.close()


# ------------------------------------------------ selections are not touched
def test_existing_company_selections_are_unchanged():
    db = _db()
    _add_catalogue(db)
    VendorTaxonomyService.ensure_seeded(db)

    groups = VendorTaxonomyService.categories(db, VendorType.provider)
    chosen = groups[0]
    capability = chosen.subcategories[0]

    profile = Profile(user_id=uuid.uuid4(), primary_category_id=chosen.id)
    db.add(profile)
    db.flush()
    db.add(ProfileSubcategory(profile_id=profile.id, subcategory_id=capability.id))
    db.commit()

    before_primary = profile.primary_category_id
    before_links = sorted(
        link.subcategory_id for link in profile.subcategory_links
    )

    VendorTaxonomyService.ensure_seeded(db)

    db.refresh(profile)
    assert profile.primary_category_id == before_primary
    assert sorted(
        link.subcategory_id for link in profile.subcategory_links
    ) == before_links
    db.close()


# ------------------------------------------------------------- idempotency
def test_repeated_seeding_is_idempotent():
    db = _db()
    _add_catalogue(db)
    dormant = _provider_group(db, "Dormant Group", is_active=False)

    VendorTaxonomyService.ensure_seeded(db)
    categories_before = {
        (c.id, c.name, c.is_active) for c in db.query(VendorCategory).all()
    }
    capabilities_before = {
        (s.id, s.name) for s in db.query(VendorSubcategory).all()
    }

    VendorTaxonomyService.ensure_seeded(db)

    assert {
        (c.id, c.name, c.is_active) for c in db.query(VendorCategory).all()
    } == categories_before
    assert {
        (s.id, s.name) for s in db.query(VendorSubcategory).all()
    } == capabilities_before
    db.refresh(dormant)
    assert dormant.is_active is False
    db.close()
