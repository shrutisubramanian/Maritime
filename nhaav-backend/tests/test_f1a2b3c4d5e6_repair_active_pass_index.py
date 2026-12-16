"""Regression tests for migration ``f1a2b3c4d5e6``.

The migration repairs the ACTIVE-pass partial unique indexes and consumes
duplicate ACTIVE rows so those indexes can be built. These tests exercise the
migration on SQLite without touching any shared database.
"""

import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from app.config import settings

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"

PREVIOUS_REVISION = "b1c9d2e3f4a5"
THIS_REVISION = "f1a2b3c4d5e6"

ACTIVE_INDEX_NAMES = {
    "uq_access_tokens_active_per_owner",
    "uq_access_tokens_active_per_user",
}


@pytest.fixture(autouse=True)
def _restore_database_url():
    original = settings.DATABASE_URL
    yield
    settings.DATABASE_URL = original


def _alembic_config(db_url: str) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", db_url)
    settings.DATABASE_URL = db_url
    return cfg


def _seed_user(conn, user_id):
    conn.execute(
        text(
            "INSERT INTO users (id, email, password_hash, role, full_name, "
            "is_verified, created_at) VALUES (:id, :email, :hash, :role, "
            ":name, :verified, :created)"
        ),
        {
            "id": str(user_id),
            "email": f"{user_id}@example.com",
            "hash": "hash",
            "role": "client",
            "name": "Test User",
            "verified": 1,
            "created": datetime.utcnow(),
        },
    )


def _seed_org(conn, org_id):
    conn.execute(
        text(
            "INSERT INTO organizations (id, name, access_control_enabled, "
            "created_at) VALUES (:id, :name, :enabled, :created)"
        ),
        {
            "id": str(org_id),
            "name": f"org-{org_id}",
            "enabled": 0,
            "created": datetime.utcnow(),
        },
    )


def _seed_pack(conn, pack_id, org_id):
    conn.execute(
        text(
            "INSERT INTO access_packs (id, organization_id, token_count, "
            "source, created_at) VALUES (:id, :org, :count, :source, :created)"
        ),
        {
            "id": str(pack_id),
            "org": str(org_id),
            "count": 2,
            "source": "test_helper",
            "created": datetime.utcnow(),
        },
    )


def _seed_token(conn, token_id, org_id, pack_id, user_id, status, expires_at=None, activated_at=None):
    conn.execute(
        text(
            "INSERT INTO access_tokens (id, organization_id, pack_id, status, "
            "current_user_id, owner_user_id, activated_at, expires_at, "
            "created_at) VALUES (:id, :org, :pack, :status, :current, :owner, "
            ":activated, :expires, :created)"
        ),
        {
            "id": str(token_id),
            "org": str(org_id),
            "pack": str(pack_id),
            "status": status,
            "current": str(user_id),
            "owner": str(user_id),
            "activated": activated_at,
            "expires": expires_at,
            "created": datetime.utcnow(),
        },
    )


def _db_at_previous(tmp_path, name="migration.db"):
    db_url = f"sqlite:///{tmp_path / name}"
    cfg = _alembic_config(db_url)
    command.upgrade(cfg, PREVIOUS_REVISION)
    return db_url, cfg


def _index_definitions(db_url):
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT name, sql FROM sqlite_master WHERE type='index' "
                    "AND name IN ('uq_access_tokens_active_per_owner', "
                    "'uq_access_tokens_active_per_user')"
                )
            ).all()
        return {row[0]: row[1] for row in rows}
    finally:
        engine.dispose()


def test_f1_consumes_duplicate_active_passes(tmp_path):
    db_url, cfg = _db_at_previous(tmp_path)
    user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    pack_id = uuid.uuid4()
    early = uuid.uuid4()
    late = uuid.uuid4()
    now = datetime.utcnow()

    with create_engine(db_url, connect_args={"check_same_thread": False}).connect() as conn:
        _seed_user(conn, user_id)
        _seed_org(conn, org_id)
        _seed_pack(conn, pack_id, org_id)
        _seed_token(
            conn, early, org_id, pack_id, user_id, "active",
            expires_at=now + timedelta(hours=1),
            activated_at=now,
        )
        _seed_token(
            conn, late, org_id, pack_id, user_id, "active",
            expires_at=now + timedelta(hours=5),
            activated_at=now,
        )
        # Unrelated statuses must survive untouched.
        _seed_token(conn, uuid.uuid4(), org_id, pack_id, user_id, "available")
        _seed_token(conn, uuid.uuid4(), org_id, pack_id, user_id, "consumed")
        conn.commit()

    command.upgrade(cfg, THIS_REVISION)

    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    with engine.connect() as conn:
        active = conn.execute(
            text("SELECT id FROM access_tokens WHERE status = 'active'")
        ).scalars().all()
        consumed = conn.execute(
            text("SELECT count(*) FROM access_tokens WHERE status = 'consumed'")
        ).scalar()
        available = conn.execute(
            text("SELECT count(*) FROM access_tokens WHERE status = 'available'")
        ).scalar()
    engine.dispose()

    assert len(active) == 1
    assert str(active[0]) == str(late)
    assert consumed == 2
    assert available == 1


def test_f1_deterministic_tie_break_by_id(tmp_path):
    db_url, cfg = _db_at_previous(tmp_path)
    user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    pack_id = uuid.uuid4()
    first = uuid.uuid4()
    second = uuid.uuid4()
    now = datetime.utcnow()

    # Make first > second in string form so the retained (ascending) id is second.
    if str(first) > str(second):
        first, second = second, first

    with create_engine(db_url, connect_args={"check_same_thread": False}).connect() as conn:
        _seed_user(conn, user_id)
        _seed_org(conn, org_id)
        _seed_pack(conn, pack_id, org_id)
        for token_id in (first, second):
            _seed_token(
                conn, token_id, org_id, pack_id, user_id, "active",
                expires_at=now + timedelta(hours=2),
                activated_at=now,
            )
        conn.commit()

    command.upgrade(cfg, THIS_REVISION)

    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    with engine.connect() as conn:
        active = [str(x) for x in conn.execute(
            text("SELECT id FROM access_tokens WHERE status = 'active'")
        ).scalars().all()]
    engine.dispose()

    assert active == [str(first)]


def test_f1_raises_on_null_owner(tmp_path):
    db_url, cfg = _db_at_previous(tmp_path)
    user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    pack_id = uuid.uuid4()
    token_id = uuid.uuid4()

    with create_engine(db_url, connect_args={"check_same_thread": False}).connect() as conn:
        _seed_user(conn, user_id)
        _seed_org(conn, org_id)
        _seed_pack(conn, pack_id, org_id)
        conn.execute(
            text(
                "INSERT INTO access_tokens (id, organization_id, pack_id, status, "
                "current_user_id, owner_user_id, created_at) "
                "VALUES (:id, :org, :pack, 'active', :current, NULL, :created)"
            ),
            {
                "id": str(token_id),
                "org": str(org_id),
                "pack": str(pack_id),
                "current": str(user_id),
                "created": datetime.utcnow(),
            },
        )
        conn.commit()

    with pytest.raises(RuntimeError, match=r"owner/holder invariant"):
        command.upgrade(cfg, THIS_REVISION)


def test_f1_raises_on_null_holder(tmp_path):
    db_url, cfg = _db_at_previous(tmp_path)
    user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    pack_id = uuid.uuid4()
    token_id = uuid.uuid4()

    with create_engine(db_url, connect_args={"check_same_thread": False}).connect() as conn:
        _seed_user(conn, user_id)
        _seed_org(conn, org_id)
        _seed_pack(conn, pack_id, org_id)
        conn.execute(
            text(
                "INSERT INTO access_tokens (id, organization_id, pack_id, status, "
                "current_user_id, owner_user_id, created_at) "
                "VALUES (:id, :org, :pack, 'active', NULL, :owner, :created)"
            ),
            {
                "id": str(token_id),
                "org": str(org_id),
                "pack": str(pack_id),
                "owner": str(user_id),
                "created": datetime.utcnow(),
            },
        )
        conn.commit()

    with pytest.raises(RuntimeError, match=r"owner/holder invariant"):
        command.upgrade(cfg, THIS_REVISION)


def test_f1_raises_on_mismatched_owner_holder(tmp_path):
    db_url, cfg = _db_at_previous(tmp_path)
    user_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    pack_id = uuid.uuid4()
    token_id = uuid.uuid4()

    with create_engine(db_url, connect_args={"check_same_thread": False}).connect() as conn:
        _seed_user(conn, user_id)
        _seed_user(conn, other_user_id)
        _seed_org(conn, org_id)
        _seed_pack(conn, pack_id, org_id)
        conn.execute(
            text(
                "INSERT INTO access_tokens (id, organization_id, pack_id, status, "
                "current_user_id, owner_user_id, created_at) "
                "VALUES (:id, :org, :pack, 'active', :current, :owner, :created)"
            ),
            {
                "id": str(token_id),
                "org": str(org_id),
                "pack": str(pack_id),
                "current": str(user_id),
                "owner": str(other_user_id),
                "created": datetime.utcnow(),
            },
        )
        conn.commit()

    with pytest.raises(RuntimeError, match=r"owner/holder invariant"):
        command.upgrade(cfg, THIS_REVISION)


def test_f1_failure_leaves_valid_duplicates_unchanged(tmp_path):
    db_url, cfg = _db_at_previous(tmp_path)
    valid_user = uuid.uuid4()
    invalid_user = uuid.uuid4()
    org_id = uuid.uuid4()
    pack_id = uuid.uuid4()
    first = uuid.uuid4()
    second = uuid.uuid4()
    invalid_token = uuid.uuid4()
    now = datetime.utcnow()

    before_indexes = _index_definitions(db_url)

    with create_engine(db_url, connect_args={"check_same_thread": False}).connect() as conn:
        _seed_user(conn, valid_user)
        _seed_user(conn, invalid_user)
        _seed_org(conn, org_id)
        _seed_pack(conn, pack_id, org_id)
        _seed_token(
            conn, first, org_id, pack_id, valid_user, "active",
            expires_at=now + timedelta(hours=2),
            activated_at=now,
        )
        _seed_token(
            conn, second, org_id, pack_id, valid_user, "active",
            expires_at=now + timedelta(hours=1),
            activated_at=now,
        )
        conn.execute(
            text(
                "INSERT INTO access_tokens (id, organization_id, pack_id, status, "
                "current_user_id, owner_user_id, created_at) "
                "VALUES (:id, :org, :pack, 'active', :current, NULL, :created)"
            ),
            {
                "id": str(invalid_token),
                "org": str(org_id),
                "pack": str(pack_id),
                "current": str(invalid_user),
                "created": datetime.utcnow(),
            },
        )
        conn.commit()

    with pytest.raises(RuntimeError, match=r"owner/holder invariant"):
        command.upgrade(cfg, THIS_REVISION)

    after_indexes = _index_definitions(db_url)
    assert set(before_indexes) == ACTIVE_INDEX_NAMES
    assert after_indexes == before_indexes

    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    with engine.connect() as conn:
        active_for_valid_user = [str(x) for x in conn.execute(
            text("SELECT id FROM access_tokens WHERE status = 'active' AND owner_user_id = :owner"),
            {"owner": str(valid_user)},
        ).scalars().all()]
        invalid_status = conn.execute(
            text("SELECT status FROM access_tokens WHERE id = :id"),
            {"id": str(invalid_token)},
        ).scalar()
        revision = conn.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar()
    engine.dispose()

    assert set(active_for_valid_user) == {str(first), str(second)}
    assert invalid_status == "active"
    assert revision == PREVIOUS_REVISION


def test_f1_index_predicates_are_lowercase(tmp_path):
    db_url, cfg = _db_at_previous(tmp_path)
    command.upgrade(cfg, THIS_REVISION)

    indexes = _index_definitions(db_url)
    assert set(indexes) == ACTIVE_INDEX_NAMES
    assert len(indexes) == 2
    for sql in indexes.values():
        assert sql is not None
        assert "status = 'active'" in sql
        assert "status = 'ACTIVE'" not in sql
