"""Idempotently seed the service categories from the canonical catalogue.

Run from ``nhaav-backend`` with:

    python -m app.seed_services

The runtime source of truth is the ``service_categories`` table. This script only
fills in names the table does not have yet; it never deletes a row, so legacy
service names survive an upgrade.

SAFETY — an existing row is READ-ONLY here. ``category_group`` is written only
when a row is CREATED, because on an existing row that column carries HISTORY:
production's 19 legacy rows keep the old four-group vocabulary, and rewriting it
with the catalogue's current grouping destroys the only record of how those
services used to be filed. See ``ops/CATEGORY_TAXONOMY_COMPARISON.md`` and
``ops/PROPOSED_SERVICE_TAXONOMY.md``.

Nothing in this module renames, merges, regroups or retires a catalogue row.
Those are deliberate curation steps and must stay out of ordinary seed execution
and out of application startup.
"""

from app.database import SessionLocal
from app.models.service_category import ServiceCategory
from app.service_catalogue import SERVICE_CATALOGUE


def seed_service_categories(db) -> dict[str, int]:
    """Insert catalogue names that are absent; leave every existing row alone.

    Returns ``{"inserted": n, "preserved": n}`` so a caller (and a test) can see
    that a second run inserted nothing.
    """
    existing = {row.name: row for row in db.query(ServiceCategory).all()}
    inserted = 0
    preserved = 0

    for category_group, service_names in SERVICE_CATALOGUE:
        for name in service_names:
            if name in existing:
                # Deliberately does nothing: no group rewrite, no rename, no id
                # change. The row may predate the catalogue and carry history.
                preserved += 1
                continue
            row = ServiceCategory(name=name, category_group=category_group)
            db.add(row)
            existing[name] = row
            inserted += 1

    db.commit()
    return {"inserted": inserted, "preserved": preserved}


def main() -> None:
    db = SessionLocal()
    try:
        result = seed_service_categories(db)
        print(
            f"Services seeded: {result['inserted']} inserted, "
            f"{result['preserved']} existing row(s) left unchanged."
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
