"""The ACTIVE-pass partial unique indexes must predicate on the STORED value.

``SQLEnum(native_enum=False)`` persists the enum member NAME (``'active'``), not
its value (``'ACTIVE'``). A partial index whose predicate says ``'ACTIVE'``
matches no row and therefore enforces nothing — which is how two passes went
ACTIVE at once before migration ``f1a2b3c4d5e6``.

These tests read back what SQLite ACTUALLY stored for an ACTIVE row and require
the predicates to match it — in the ORM schema and in a database built by
``alembic upgrade head``. They fail if the storage form and the predicate drift
apart (a changed enum mapping, someone tidying the predicate back to the value,
or a future migration copying the legacy predicate) while still allowing a
deliberate storage change that moves both together.
"""
import re
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base
from app.models.access_token import AccessPack, AccessToken, AccessTokenStatus
from app.models.user import User, UserRole

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"

#: The two partial unique indexes that enforce one live pass per account.
ACTIVE_INDEX_NAMES = (
    "uq_access_tokens_active_per_owner",
    "uq_access_tokens_active_per_user",
)

#: `status = '<literal>'` inside a partial-index predicate.
_STATUS_EQUALITY = re.compile(r"status\s*=\s*'([^']*)'")


def _engine(db_url: str):
    return create_engine(db_url, connect_args={"check_same_thread": False})


def _normalized_index_sql(engine) -> dict[str, str]:
    """`{index name: one-line DDL}` for every index on access_tokens."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "select name, sql from sqlite_master "
                "where type = 'index' and tbl_name = 'access_tokens' and sql is not null"
            )
        ).all()
    return {name: " ".join(sql.split()) for name, sql in rows}


def _seed_one_active_pass(engine) -> None:
    """Write an ACTIVE pass through the ORM so the STORED form is exercised."""
    session = sessionmaker(bind=engine)()
    try:
        user = User(
            email=f"index-predicate-{uuid.uuid4().hex[:8]}@example.com",
            password_hash="x",
            full_name="Index Predicate",
            role=UserRole.client,
        )
        session.add(user)
        session.commit()
        session.refresh(user)

        pack = AccessPack(owner_user_id=user.id, token_count=2, source="test_helper")
        session.add(pack)
        session.commit()
        session.refresh(pack)

        session.add(
            AccessToken(
                owner_user_id=user.id,
                pack_id=pack.id,
                status=AccessTokenStatus.active,
                available_at=datetime.utcnow(),
            )
        )
        session.commit()
    finally:
        session.close()


def _stored_status_text(engine) -> str:
    """The raw value SQLite holds for the seeded ACTIVE row."""
    with engine.connect() as conn:
        stored = conn.execute(text("select status from access_tokens")).scalars().all()
    assert len(stored) == 1, f"expected exactly one seeded pass, found {stored}"
    return stored[0]


def _status_literals(engine, name: str) -> list[str]:
    """The status literal(s) a named index's predicate compares against."""
    ddl = _normalized_index_sql(engine)[name]
    return _STATUS_EQUALITY.findall(ddl)


def _assert_indexes_predicate_on(engine, stored: str) -> None:
    """Both indexes must be UNIQUE, partial, and filter on `stored` only."""
    indexes = _normalized_index_sql(engine)

    for name in ACTIVE_INDEX_NAMES:
        assert name in indexes, f"{name} is missing from the schema"
        ddl = indexes[name]
        assert "UNIQUE" in ddl.upper(), f"{name} is no longer UNIQUE: {ddl}"
        assert " WHERE " in f" {ddl} ", f"{name} is no longer a PARTIAL index: {ddl}"

        literals = _STATUS_EQUALITY.findall(ddl)
        assert literals == [stored], (
            f"{name} predicates on {literals} but SQLite stores ACTIVE passes as "
            f"'{stored}' — the index constrains no row, so one account can hold "
            f"two live passes. Migration f1a2b3c4d5e6 repairs existing databases."
        )


# ---------------------------------------------------------------------------
# 1. What is actually stored
# ---------------------------------------------------------------------------
def test_sqlite_stores_the_enum_member_name_for_an_active_pass(tmp_path):
    engine = _engine(f"sqlite:///{tmp_path / 'orm.db'}")
    Base.metadata.create_all(engine)
    _seed_one_active_pass(engine)

    stored = _stored_status_text(engine)
    # The mapping in the model (`SQLEnum(native_enum=False)`) persists the NAME.
    assert stored == AccessTokenStatus.active.name
    engine.dispose()


# ---------------------------------------------------------------------------
# 2. The ORM schema predicates on what is stored
# ---------------------------------------------------------------------------
def test_orm_index_predicate_matches_the_stored_enum_value(tmp_path):
    engine = _engine(f"sqlite:///{tmp_path / 'orm.db'}")
    Base.metadata.create_all(engine)
    _seed_one_active_pass(engine)

    _assert_indexes_predicate_on(engine, _stored_status_text(engine))
    engine.dispose()


# ---------------------------------------------------------------------------
# 3. The migrated schema predicates on what is stored (what a deploy runs)
# ---------------------------------------------------------------------------
def test_migrated_index_predicate_matches_the_stored_enum_value(tmp_path, monkeypatch):
    db_url = f"sqlite:///{tmp_path / 'migrated.db'}"
    # alembic/env.py overrides the ini URL with settings.DATABASE_URL, so pin it.
    monkeypatch.setattr(settings, "DATABASE_URL", db_url)
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(config, "head")

    engine = _engine(db_url)
    _seed_one_active_pass(engine)

    _assert_indexes_predicate_on(engine, _stored_status_text(engine))

    # An UPGRADED database and a freshly CREATE_ALL'ed one must enforce the same
    # rule: a migration that keeps the old predicate while the model is fixed
    # (or the reverse) leaves those two install paths unequal.
    orm_engine = _engine(f"sqlite:///{tmp_path / 'orm.db'}")
    Base.metadata.create_all(orm_engine)
    for name in ACTIVE_INDEX_NAMES:
        assert _status_literals(engine, name) == _status_literals(orm_engine, name), (
            f"{name}: migrated predicate {_status_literals(engine, name)} disagrees "
            f"with the model's {_status_literals(orm_engine, name)}"
        )
    orm_engine.dispose()
    engine.dispose()


# ---------------------------------------------------------------------------
# 4. The repaired predicate really enforces: two live passes are impossible
# ---------------------------------------------------------------------------
def test_database_refuses_a_second_active_pass_for_one_account(tmp_path):
    engine = _engine(f"sqlite:///{tmp_path / 'orm.db'}")
    Base.metadata.create_all(engine)
    _seed_one_active_pass(engine)

    session = sessionmaker(bind=engine)()
    try:
        user = session.query(User).first()
        pack = session.query(AccessPack).first()
        assert user is not None and pack is not None
        session.add(
            AccessToken(
                owner_user_id=user.id,
                pack_id=pack.id,
                status=AccessTokenStatus.active,
                available_at=datetime.utcnow(),
            )
        )
        with pytest.raises(IntegrityError) as excinfo:
            session.commit()
        session.rollback()
    finally:
        session.close()

    # SQLite names the constrained COLUMNS rather than the index.
    failed = str(excinfo.value.orig)
    assert "UNIQUE constraint failed" in failed
    assert (
        "access_tokens.owner_user_id" in failed
        or "access_tokens.current_user_id" in failed
    ), failed
    engine.dispose()


# ---------------------------------------------------------------------------
# 5. ...while passes of every other status stay unconstrained
# ---------------------------------------------------------------------------
def test_the_predicate_only_guards_active_rows(tmp_path):
    engine = _engine(f"sqlite:///{tmp_path / 'orm.db'}")
    Base.metadata.create_all(engine)
    _seed_one_active_pass(engine)

    session = sessionmaker(bind=engine)()
    try:
        user = session.query(User).first()
        pack = session.query(AccessPack).first()
        # A second AVAILABLE pass is the normal state of a fresh pack: the
        # partial predicate must not touch it.
        for _ in range(3):
            session.add(
                AccessToken(
                    owner_user_id=user.id,
                    pack_id=pack.id,
                    status=AccessTokenStatus.available,
                    available_at=datetime.utcnow(),
                )
            )
        session.commit()
        assert session.query(AccessToken).count() == 4
    finally:
        session.close()
    engine.dispose()
