"""PostgreSQL migration tests.

These exercise the parts SQLite cannot: native enum types, enum value addition,
foreign-key ON DELETE rules, partial unique indexes, and the requirement that
`alembic upgrade head` builds the schema from nothing on a real PostgreSQL.

They are skipped unless TEST_POSTGRES_URL points at a DISPOSABLE server, e.g.

    docker run -d --name nhaav-pg -e POSTGRES_PASSWORD=nhaavpass \
        -e POSTGRES_DB=nhaav_test -p 127.0.0.1:55432:5432 postgres:16-alpine
    export TEST_POSTGRES_URL=postgresql+psycopg2://postgres:nhaavpass@127.0.0.1:55432
    export TEST_POSTGRES_DISPOSABLE=1

Every test creates and drops its OWN database (``nhaav_t_<name>``) so a shared
server is safe.

Safety: these tests create and drop databases, so they are allowed ONLY on a
disposable LOCAL server. Before any test runs (at import, and again before the
first CREATE DATABASE) the URL must:

* carry the explicit opt-in ``TEST_POSTGRES_DISPOSABLE=1``, and
* have a loopback host (``localhost``, ``127.0.0.1`` or ``::1``) and no hosted
  provider name.

Anything else fails closed with a clear message. The generated ``nhaav_t_*``
database names are NOT the safety mechanism: they only keep parallel runs apart.
"""
import os
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest

psycopg2 = pytest.importorskip("psycopg2")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.util.exc import CommandError  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402

from app.config import settings  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
HEAD = "b7c1d2e3f4a5"

BASE_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not BASE_URL,
    reason="set TEST_POSTGRES_URL to a disposable PostgreSQL server to run these",
)

def _dsn(url: str) -> str:
    return url.replace("postgresql+psycopg2://", "postgresql://")


#: The operator must set this to the exact value "1". It is a deliberate
#: confirmation that the server named by TEST_POSTGRES_URL is disposable and
#: local, so a copied production URL cannot run these tests by accident.
OPT_IN_ENV = "TEST_POSTGRES_DISPOSABLE"
#: Only these URL schemes target PostgreSQL through the driver used here.
ALLOWED_SCHEMES = frozenset({"postgresql", "postgresql+psycopg2"})
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
#: Host suffixes of hosted providers. A remote host is already refused by the
#: loopback rule; these give a clearer message and catch a hostname that spells
#: a provider but would otherwise look unusual. Matched against the HOSTNAME
#: only, so a password or database name that happens to contain a provider word
#: cannot refuse a local URL.
REMOTE_HOST_MARKERS = (
    "supabase.co", "supabase.com", "supabase.in",
    "railway.app", "rlwy.net", "railway.internal",
    "neon.tech", "render.com", "fly.dev", "heroku.com",
    "amazonaws.com", "azure.com", "googleusercontent.com",
    "digitalocean.com", "aivencloud.com",
)


def disposable_server_problem(url, environ=None):
    """Why ``url`` is NOT an allowed disposable local server, or None if it is.

    Pure function: no connection is opened, so it can be unit-tested offline.
    """
    environ = os.environ if environ is None else environ
    if not url:
        return "TEST_POSTGRES_URL is not set"
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        return f"TEST_POSTGRES_URL cannot be parsed ({exc})"
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        return (f"URL scheme {scheme or '(none)'!r} is not supported; use "
                "postgresql:// or postgresql+psycopg2://")
    host = (parts.hostname or "").lower()
    for marker in REMOTE_HOST_MARKERS:
        if marker in host:
            return (f"the host {host!r} names the hosted provider {marker!r}; "
                    "these tests may only touch a local disposable server")
    if host not in LOOPBACK_HOSTS:
        return (f"host {host or '(none)'!r} is not loopback; these tests create "
                "and drop databases and may only run on localhost, 127.0.0.1 "
                "or ::1")
    if environ.get(OPT_IN_ENV) != "1":
        return (f"{OPT_IN_ENV}=1 is not set; set it only after confirming "
                "TEST_POSTGRES_URL points at a disposable local test server")
    return None


# Fail closed at collection, before any fixture can create a database.
if BASE_URL:
    _base_problem = disposable_server_problem(BASE_URL)
    if _base_problem:
        raise RuntimeError(
            "REFUSED: PostgreSQL migration tests will not run - "
            f"{_base_problem}. Nothing was contacted.")


def _admin_conn():
    parts = urlsplit(_dsn(BASE_URL))
    dsn = f"postgresql://{parts.username}:{parts.password}@{parts.hostname}:{parts.port}/postgres"
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    return conn


@pytest.fixture()
def fresh_db():
    """A brand-new empty PostgreSQL database, dropped afterwards."""
    # Re-check at run time, in case the guard was bypassed (for example by a
    # plugin that imported this module before the URL was set).
    problem = disposable_server_problem(BASE_URL)
    if problem:
        pytest.fail(f"refusing to create a database: {problem}")
    name = f"nhaav_t_{uuid.uuid4().hex[:10]}"
    admin = _admin_conn()
    with admin.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{name}"')
    admin.close()

    parts = urlsplit(_dsn(BASE_URL))
    dsn = (f"postgresql://{parts.username}:{parts.password}@"
           f"{parts.hostname}:{parts.port}/{name}")
    url = f"postgresql+psycopg2://{parts.username}:{parts.password}@{parts.hostname}:{parts.port}/{name}"

    try:
        yield dsn, url, name
    finally:
        cleanup = _admin_conn()
        with cleanup.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
            cur.execute(f'DROP DATABASE IF EXISTS "{name}"')
        cleanup.close()


def _config(db_url: str) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", db_url)
    settings.DATABASE_URL = db_url  # env.py prefers this over the ini value
    return cfg


def test_fresh_upgrade_builds_schema_and_matches_models(fresh_db):
    _dsn_url, url, _name = fresh_db
    cfg = _config(url)

    command.upgrade(cfg, "head")

    engine = create_engine(url)
    try:
        insp = inspect(engine)
        tables = set(insp.get_table_names())
        assert "users" in tables and "alembic_version" in tables
        assert len(tables) == 36, sorted(tables)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD

        # Native PostgreSQL enum types exist with the members the ORM needs.
        with engine.connect() as conn:
            labels = dict(conn.execute(text(
                "SELECT t.typname, string_agg(e.enumlabel, ',' ORDER BY e.enumsortorder) "
                "FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid "
                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname='public' GROUP BY t.typname")).all())
        assert "moderation" in labels["notificationtype"]
        assert "payment" in labels["notificationtype"]
        assert "quotation" in labels["documenttype"]
        assert "extracted" in labels["documentstatus"]

        # FK ON DELETE rules the models declare.
        with engine.connect() as conn:
            rules = dict(conn.execute(text(
                "SELECT conname, confdeltype FROM pg_constraint "
                "WHERE contype='f' AND connamespace='public'::regnamespace")).all())
        assert rules["fk_profiles_organization_id_organizations"] == "n"  # SET NULL
        assert rules["fk_access_tokens_organization_id_organizations"] == "n"
        assert rules["fk_quotes_request_id_service_requests"] == "c"     # CASCADE

        # No drift between the migrated schema and the models.
        command.check(cfg)
    finally:
        engine.dispose()


def test_partial_unique_index_enforces_one_active_pass(fresh_db):
    _dsn_url, url, _name = fresh_db
    command.upgrade(_config(url), "head")

    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            # created_at is NOT NULL with a Python-side default only, so raw SQL
            # must supply it (the ORM would).
            owners = []
            for email in ("a@example.com", "b@example.com"):
                owners.append(conn.execute(text(
                    "INSERT INTO users (id,email,password_hash,role,is_verified,created_at,"
                    "access_control_enabled) VALUES "
                    "(gen_random_uuid(),:e,'h','provider',false,now(),false) RETURNING id"),
                    {"e": email}).scalar())
            uid, other = owners
            org = conn.execute(text(
                "INSERT INTO organizations (id,name,access_control_enabled,created_at) "
                "VALUES (gen_random_uuid(),'Org',false,now()) RETURNING id")).scalar()
            pack = conn.execute(text(
                "INSERT INTO access_packs (id,organization_id,token_count,status,source,"
                "created_at) VALUES (gen_random_uuid(),:o,10,'ACTIVE','test_helper',now()) "
                "RETURNING id"),
                {"o": org}).scalar()

            def add_token(owner, status, holder):
                conn.execute(text(
                    "INSERT INTO access_tokens (id,organization_id,pack_id,status,"
                    "owner_user_id,current_user_id,created_at) VALUES "
                    "(gen_random_uuid(),:o,:p,:s,:u,:c,now())"),
                    {"o": org, "p": pack, "s": status, "u": owner, "c": holder})

            # One live pass per account is allowed, and the index is PARTIAL:
            # non-ACTIVE rows for that account are unaffected.
            add_token(uid, "active", uid)
            add_token(uid, "available", None)
            add_token(other, "active", other)

        # A second ACTIVE pass for the same owner must be rejected.
        with pytest.raises(Exception):
            with engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO access_tokens (id,organization_id,pack_id,status,"
                    "owner_user_id,current_user_id,created_at) VALUES "
                    "(gen_random_uuid(),:o,:p,'active',:u,:u,now())"),
                    {"o": org, "p": pack, "u": uid})
    finally:
        engine.dispose()


def test_upgrade_is_repeatable_and_downgrade_round_trips(fresh_db):
    _dsn_url, url, _name = fresh_db
    cfg = _config(url)

    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")  # idempotent

    command.downgrade(cfg, "base")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            remaining = conn.execute(text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema='public' AND table_name <> 'alembic_version'")).scalar()
        assert remaining == 0
        # Enum types must be gone too, or the rebuild would fail.
        with engine.connect() as conn:
            enums = conn.execute(text(
                "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace "
                "WHERE n.nspname='public' AND t.typtype='e'")).scalar()
        assert enums == 0
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg) or None
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
    finally:
        engine.dispose()


def test_legacy_tables_unrelated_to_metadata_survive(fresh_db):
    _dsn_url, url, _name = fresh_db
    cfg = _config(url)
    command.upgrade(cfg, "head")

    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE legacy_archive (id int primary key, note text)"))
            conn.execute(text("INSERT INTO legacy_archive VALUES (1,'keep me')"))
    finally:
        engine.dispose()

    command.downgrade(cfg, "-1")
    command.upgrade(cfg, "head")

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT note FROM legacy_archive")).scalar() == "keep me"
    finally:
        engine.dispose()
