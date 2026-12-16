#!/usr/bin/env python
"""Copy the nine legacy production tables into the migrated Nhaav schema.

WHY THIS EXISTS
---------------
Production is a legacy nine-table schema that matches no revision in the Alembic
chain (see ops/POSTGRES_MIGRATION_RUNBOOK.md). Rebuilding the database from a
clean PostgreSQL instance is the recommended path, and this is the explicit,
reviewable bridge between the two shapes.

WHAT IT DOES
------------
For every table it declares, column by column, where the target value comes
from:

  * ``("src", name)``  - copied verbatim from the legacy column of that name,
  * ``("const", v)``   - set to a constant that is the *application's own
                         default* (documented inline), never invented business
                         data,
  * ``None``           - left NULL because the new column has no legacy source.

Enum values are translated through explicit dictionaries. A source value with no
defined mapping is a HARD ERROR: the run aborts, names the table/column/value
and how many rows carry it. Nothing is silently dropped, defaulted or coerced.

All existing primary keys, foreign keys and timestamps are preserved exactly, so
the 44 production records keep their identity and relationships.

USAGE (rehearsal first; the copy runs at revision f2b3c4d5e6a7, BEFORE 2A/2B)
---------------------------------------------------------------------------
    # 1. scratch legacy DB restored from the dump
    # 2. scratch target migrated to f2b3c4d5e6a7 (not to head)
    python ops/legacy_migration/migrate_legacy.py \
        --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL" --dry-run

    python ops/legacy_migration/migrate_legacy.py \
        --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL" \
        --confirm-target nhaav_new \
        --quote-pending-status submitted

The target's ``alembic_version`` is asserted to be exactly
``f2b3c4d5e6a7`` before anything is read. Copying into a database at any other
revision is refused: the 2A/2B backfills must run AFTER the copy, and a copy
into a fully migrated database would leave them permanently empty.

Exit codes: 0 = copied, 1 = refused/failed (nothing written).

PRODUCTION SAFETY
-----------------
The project's own convention (app/seed_demo.py, app/seed_admin.py) is FAIL
CLOSED: an unset ``ENVIRONMENT`` counts as production. Writing is guarded
twice, so neither a hand-typed URL nor a stray ``ENVIRONMENT`` can quietly
point a rehearsal at the live database:

* EVERY write must repeat the target database name with
  ``--confirm-target <database name>``. ``ENVIRONMENT=development`` alone never
  authorises a write, because the environment label says nothing about which
  database the URL names;
* a target classified as production additionally needs
  ``MIGRATION_ALLOW_PRODUCTION=1`` *and* ``--confirm-production-target <database
  name>`` (all three, exactly), and is refused before any connection is opened;
* ``--dry-run`` writes nothing and is therefore allowed, with a warning;
* messages name only the host and database - never a URL or a password.

REQUEST TYPES AND JOB STAGE (Nhaav V1 product decisions)
-------------------------------------------------------
The legacy ``service_requests`` table has no ``request_type`` column, so the
service/supply split cannot be copied. ``service_type`` is free text (3 of the 4
production values are not catalogue names), so it cannot decide a row either.
The copier therefore:

* classifies a request ONLY when the legacy evidence agrees: supply wording in
  ``service_type`` and/or quotes written by supplier accounts mean ``supply``;
  quotes written only by provider accounts mean ``service``;
* REFUSES every ambiguous row (no quotes and no supply wording, or signals that
  disagree) and prints the evidence so the operator can decide it;
* accepts those decisions in ``--request-types decisions.json`` (a JSON object
  from legacy request id to ``"service"`` or ``"supply"``). A decision always
  wins, and any disagreement with the evidence is printed.

Nhaav V1 does not track job execution. The legacy job's own ``status`` is the
only progress fact that exists, so ``current_stage`` is derived from it
(active -> Accepted, completed -> Completed, cancelled -> Cancelled),
``completion_percentage`` stays 0 for every row and ``progress`` stays NULL.
No stage, percentage or progress event is invented.

MERGED ROWS ARE NOT SILENT
--------------------------
`service_categories` is seeded by the migration chain, so legacy rows whose
name already exists are not inserted: the seeded row is kept. Any other column
that differs (in practice `category_group`, where production uses the old
four-group taxonomy) is listed and the run REFUSES, because that is production
data being replaced. Pass `--accept-catalogue-regrouping` only after deciding
that the new taxonomy supersedes the legacy grouping; accepted differences are
printed as `ACCEPTED DIVERGENCE` so they stay in the transcript.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

import psycopg2
import psycopg2.extras
from sqlalchemy.engine import make_url

# ---------------------------------------------------------------------------
# Enum translation. Identity entries are spelled out so the file is the single
# source of truth and a new upstream value cannot slip through unnoticed.
# ---------------------------------------------------------------------------
ENUM_MAPS = {
    "userrole": {"provider": "provider", "client": "client",
                 "admin": "admin", "supplier": "supplier"},
    "availabilitystatus": {"available": "available", "busy": "busy",
                           "unavailable": "unavailable"},
    "verificationstatus": {"pending": "pending", "verified": "verified",
                           "rejected": "rejected"},
    "documentstatus": {"pending": "pending", "verified": "verified",
                       "rejected": "rejected"},
    "documenttype": {"cdc": "cdc", "coc": "coc",
                     "surveyor_license": "surveyor_license",
                     "vendor_registration": "vendor_registration",
                     "kyc_due_diligence": "kyc_due_diligence",
                     "form_10f": "form_10f",
                     "no_pe_declaration": "no_pe_declaration",
                     "tax_invoice": "tax_invoice", "other": "other"},
    "jobstatus": {"active": "active", "completed": "completed",
                  "cancelled": "cancelled"},
    # jobstage is derived from the legacy job status: no stage column ever
    # existed, and the status is a stored fact, not an invented progress stage.
    "jobstage": {"active": "accepted", "completed": "completed",
                 "cancelled": "cancelled"},
    "notificationtype": {"quote": "quote", "job": "job", "review": "review",
                         "verification": "verification"},
    "urgencylevel": {"low": "low", "medium": "medium", "high": "high"},
    "requeststatus": {"open": "open", "quoted": "quoted",
                      "assigned": "assigned", "completed": "completed",
                      "cancelled": "cancelled"},
}

# quotestatus is resolved at runtime: the legacy `pending` has no target member.
QUOTE_STATUS_BASE = {"accepted": "accepted", "rejected": "rejected"}

# Columns whose legacy NULL is acceptable even though the model says NOT NULL,
# with the value supplied instead. Kept explicit rather than defaulted globally.
CONSTANTS_DOC = (
    "Constants below are the model's own defaults "
    "(app/models/*.py mapped_column(default=...)), not invented business data."
)


def _const(value):
    return ("const", value)


def _src(name):
    return ("src", name)


# ---------------------------------------------------------------------------
# Request type decisions (service vs supply)
# ---------------------------------------------------------------------------
REQUEST_TYPE_VALUES = ("service", "supply")

#: Words that only supply/procurement requests use in the legacy free text.
SUPPLY_WORD_HINTS = ("supply", "supplies", "procurement", "spare", "spares")


def request_type_evidence(service_type, quoting_roles):
    """What the legacy row says about service vs supply, and why.

    The legacy schema has no discriminator, so this reads the only two honest
    signals it has:

    * ``service_type`` is free text. Supply wording ("Supply", "Spare parts")
      is a supply signal; service wording is NOT treated as a service signal,
      because every legacy row was labelled in the old service vocabulary.
    * the accounts that quoted. The legacy marketplace routed supply requests to
      ``supplier`` accounts and service requests to ``provider`` accounts, so a
      single-role set is a signal.

    Returns ``(value, why)`` where ``value`` is ``"service"``, ``"supply"`` or
    ``None``. ``None`` means the row is ambiguous and must be decided by hand:
    this function never guesses between disagreeing signals.
    """
    text = (service_type or "").strip().lower()
    signals = {}
    if any(word in text for word in SUPPLY_WORD_HINTS):
        signals["service_type wording"] = "supply"
    roles = {str(role).strip().lower() for role in (quoting_roles or []) if role}
    if roles == {"supplier"}:
        signals["every quote is from a supplier account"] = "supply"
    elif roles == {"provider"}:
        signals["every quote is from a provider account"] = "service"

    if not signals:
        return None, "no supply wording and no quotes"
    values = set(signals.values())
    detail = "; ".join(
        f"{reason} -> {value}" for reason, value in sorted(signals.items()))
    if len(values) == 1:
        return values.pop(), detail
    return None, "the signals disagree: " + detail


def request_type_plan(rows, roles_by_request, decisions=None):
    """Decide and report the request type of every legacy request.

    ``roles_by_request`` maps legacy request id -> roles of the users who quoted
    it. ``decisions`` is the operator's explicit map (legacy id -> type).

    Returns ``(decided, inferred, ambiguous, disagreements, unknown)``:
      decided        {legacy id: "service"|"supply"} for every requested row
      inferred       [(id, type, why)] classified from decisive evidence
      ambiguous      [(id, service_type, why)] nothing may be written for these
      disagreements  [(id, decided, suggested, why)] the file overrides evidence
      unknown        [(id, value)] decisions that match no legacy request
    """
    decisions = decisions or {}
    decided: dict = {}
    inferred: list = []
    ambiguous: list = []
    disagreements: list = []

    for row in rows:
        request_id = str(row.get("id"))
        suggested, why = request_type_evidence(
            row.get("service_type"), roles_by_request.get(request_id, ()))
        if request_id in decisions:
            chosen = decisions[request_id]
            decided[request_id] = chosen
            if suggested and suggested != chosen:
                disagreements.append((request_id, chosen, suggested, why))
        elif suggested:
            decided[request_id] = suggested
            inferred.append((request_id, suggested, why))
        else:
            ambiguous.append((request_id, row.get("service_type"), why))

    legacy_ids = {str(row.get("id")) for row in rows}
    unknown = [(key, value) for key, value in decisions.items()
               if key not in legacy_ids]
    return decided, inferred, ambiguous, disagreements, unknown


def load_request_type_map(path):
    """Read the explicit service/supply decisions for legacy requests.

    The file is a JSON object: ``{"<legacy request id>": "service"|"supply"}``.
    Keys that start with ``_`` are notes and are ignored. Any other entry that
    is not a valid decision is refused, because a typo must not become a
    default.
    """
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise MigrationError(
            f"cannot read --request-types file {path!r}: {exc.strerror or exc}"
        ) from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MigrationError(
            f"--request-types file {path!r} is not valid JSON: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise MigrationError(
            "--request-types must be a JSON object: {legacy request id: "
            "\"service\" or \"supply\"}"
        )

    mapping = {}
    for key, value in data.items():
        if str(key).startswith("_"):
            continue
        if value not in REQUEST_TYPE_VALUES:
            raise MigrationError(
                f"--request-types: {key!r} has value {value!r}; use one of "
                f"{list(REQUEST_TYPE_VALUES)}"
            )
        mapping[str(key).strip()] = value
    return mapping


# ---------------------------------------------------------------------------
# Table specs, in FK-safe insertion order.
# columns: target column -> source specification
# ---------------------------------------------------------------------------
SPECS = [
    {
        "table": "users",
        "columns": {
            "id": _src("id"), "email": _src("email"),
            "password_hash": _src("password_hash"),
            "role": ("enum", "userrole", "role"),
            "full_name": _src("full_name"), "phone": _src("phone"),
            "is_verified": _src("is_verified"),
            "created_at": _src("created_at"), "last_login": _src("last_login"),
            # New columns with no legacy source.
            "username": None, "password_reset_at": None,
            "access_control_enabled": _const(False),
            "active_device_id": None, "active_device_label": None,
            "active_device_at": None,
        },
    },
    {
        "table": "service_categories",
        # CONFLICT POLICY: the migration chain seeds its own catalogue (67 rows
        # as of d2e3f4a5b6c7), and production has 19 curated rows. A blind
        # insert would violate the unique name index; a blind skip would silently
        # discard production lookups. So: match on `name`; keep the legacy row
        # when the name is new, and report when an existing catalogue row has a
        # different category_group instead of overwriting curation.
        "match_on": "name",
        "columns": {
            "id": _src("id"), "name": _src("name"),
            "category_group": _src("category_group"),
        },
    },
    {
        "table": "profiles",
        "columns": {
            "id": _src("id"), "user_id": _src("user_id"),
            "position": _src("position"), "company_name": _src("company_name"),
            "bio": _src("bio"),
            "years_experience": _src("years_experience"),
            "skills": _src("skills"), "ports_served": _src("ports_served"),
            "availability_status": ("enum", "availabilitystatus",
                                    "availability_status"),
            "verification_status": ("enum", "verificationstatus",
                                    "verification_status"),
            "badge_label": _src("badge_label"),
            "rating_avg": _src("rating_avg"),
            "jobs_completed": _src("jobs_completed"),
            "created_at": _src("created_at"), "updated_at": _src("updated_at"),
            # Company-first marketplace / org membership / brochure: no legacy
            # source, and none may be guessed from company_name.
            "organization_id": None, "primary_category_id": None,
            "country": None, "head_office": None, "service_areas": None,
            "location_lat": None, "location_lng": None,
            "brochure_path": None, "brochure_filename": None,
            "brochure_content_type": None, "brochure_size_bytes": None,
            "brochure_uploaded_at": None,
            "contacts": None,
            "licenses": None, "team": None, "offices": None,
            "social_links": None, "profile_metadata": None,
        },
    },
    {
        "table": "documents",
        "columns": {
            "id": _src("id"), "user_id": _src("user_id"),
            "document_type": ("enum", "documenttype", "document_type"),
            "file_url": _src("file_url"),
            # RENAME 1/2: production `ocr_extracted` -> model `ocr_extracted_data`.
            "ocr_extracted_data": _src("ocr_extracted"),
            "verification_score": _src("verification_score"),
            # RENAME 2/2: production `status` -> model `verification_status`.
            "verification_status": ("enum", "documentstatus", "status"),
            "created_at": _src("created_at"), "updated_at": _src("updated_at"),
            "name": None, "extracted_text": None, "doc_category": None,
            "source": None, "expiry_date": None, "verified_by": None,
            "verified_at": None,
        },
    },
    {
        "table": "service_requests",
        "columns": {
            "id": _src("id"), "client_id": _src("client_id"),
            # No legacy title column; this is the model's own default
            # (app/models/request.py: default="Untitled Request").
            "title": _const("Untitled Request"),
            # No legacy discriminator exists. The value comes from an explicit
            # per-request decision (--request-types) or from decisive legacy
            # evidence; an ambiguous row refuses the run.
            "request_type": ("rowmap", "request_type"),
            "service_type": _src("service_type"), "port": _src("port"),
            "description": _src("description"),
            "urgency": ("enum", "urgencylevel", "urgency"),
            "status": ("enum", "requeststatus", "status"),
            "created_at": _src("created_at"), "updated_at": _src("updated_at"),
            "subcategory": None, "vessel_name": None, "vessel_type": None,
            "budget": None, "quantity": None, "specifications": None,
            "required_completion_date": None, "attachments": None,
            "selected_quotation_id": None,
        },
    },
    {
        "table": "quotes",
        "columns": {
            "id": _src("id"), "request_id": _src("request_id"),
            "provider_id": _src("provider_id"),
            "amount": _src("amount"), "currency": _src("currency"),
            "message": _src("message"),
            "status": ("enum", "quotestatus", "status"),
            "created_at": _src("created_at"), "updated_at": _src("updated_at"),
            # Model defaults (app/models/quote.py).
            "travel_charges": _const(0.0), "emergency_charges": _const(0.0),
            "taxes_included": _const(False),
            "quotation_reference": None, "pricing_model": None,
            "estimated_duration": None, "estimated_start_date": None,
            "estimated_completion_date": None, "warranty_period": None,
            "payment_terms": None, "attachments": None, "validity_date": None,
            "provider_accepted_at": None,
        },
    },
    {
        "table": "jobs",
        "columns": {
            "id": _src("id"), "request_id": _src("request_id"),
            "provider_id": _src("provider_id"), "quote_id": _src("quote_id"),
            "status": ("enum", "jobstatus", "status"),
            "started_at": _src("started_at"),
            "completed_at": _src("completed_at"),
            "created_at": _src("created_at"),
            # Derived from the legacy status, the only real progress fact:
            # active -> Accepted, completed -> Completed, cancelled -> Cancelled.
            # V1 has no execution tracking, so no percentage is filled in and
            # no progress event is invented.
            "current_stage": ("enum", "jobstage", "status"),
            "completion_percentage": _const(0),
            "progress": None,
        },
    },
    {
        "table": "reviews",
        "columns": {
            "id": _src("id"), "job_id": _src("job_id"),
            "reviewer_id": _src("reviewer_id"),
            "reviewed_user_id": _src("reviewed_user_id"),
            "rating": _src("rating"), "comment": _src("comment"),
            "created_at": _src("created_at"),
            "communication": None, "quality": None, "timeliness": None,
            "professionalism": None, "review_text": None,
        },
    },
    {
        "table": "notifications",
        "columns": {
            "id": _src("id"), "user_id": _src("user_id"),
            "title": _src("title"), "message": _src("message"),
            "type": ("enum", "notificationtype", "type"),
            "is_read": _src("is_read"), "created_at": _src("created_at"),
            # Model default (app/models/notification.py: default="normal").
            "priority": _const("normal"),
            "related_entity": None, "related_entity_id": None,
            "is_archived": _const(False),
        },
    },
]


class MigrationError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Production-target safety (shared with validate_migration.py)
#
# Applied to the TARGET only: the legacy/source connection is already opened
# read-only, so naming production there cannot damage anything.
# ---------------------------------------------------------------------------
PRODUCTION = "production"
#: Loopback hostnames. A loopback host is NOT treated as proof of a
#: non-production database (a tunnel can front production); kept for
#: reference and for callers that want to know whether a host is loopback.
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}
#: Explicit, deliberate override for a WRITE to a production target. Mirrors
#: SEED_DEMO_ALLOW_PRODUCTION / SEED_VERIFICATION_ALLOW_PRODUCTION.
PRODUCTION_OVERRIDE_ENV = "MIGRATION_ALLOW_PRODUCTION"
_TRUTHY = ("1", "true", "yes")


def environment_name(explicit: str | None = None) -> str:
    """The environment label, strictly fail-closed.

    Only the exact value ``development`` is treated as a development
    environment. Anything else - including ``production``, an unset or empty
    value, and any unrecognized/misspelled value - collapses to ``production``.
    """
    raw = explicit if explicit is not None else os.getenv("ENVIRONMENT", "")
    value = (raw or "").strip()
    if value == "development":
        return "development"
    return PRODUCTION


def _parsed(url: str):
    try:
        return make_url(url)
    except Exception as exc:  # noqa: BLE001 - a bad URL must not echo secrets
        raise MigrationError("a database URL is not a valid URL") from exc


def target_host(url: str) -> str:
    return (_parsed(url).host or "").strip().lower()


def target_database(url: str) -> str:
    return (_parsed(url).database or "").strip()


def describe_target(url: str) -> str:
    """Human label for messages. Deliberately excludes user, password and DSN."""
    return (
        f"database {target_database(url) or '?'!r} on host "
        f"{target_host(url) or '?'!r}"
    )


def production_reasons(url: str, environment: str | None = None) -> list[str]:
    """Why this target is considered production; empty means "safe to write".

    A loopback hostname is NOT proof of a non-production database: a local
    port forward / SSH tunnel can put a production database behind
    ``localhost``. Classification therefore follows the fail-closed
    ``ENVIRONMENT`` convention (and host heuristics such as Supabase) instead
    of trusting the host string. A local rehearsal stays possible only when
    ``ENVIRONMENT`` is explicitly set to a non-production value such as
    ``development``; an unset or ``production`` environment keeps even a
    loopback target classified as production.
    """
    host = target_host(url)
    reasons: list[str] = []
    label = environment_name(environment)
    if label == PRODUCTION:
        reasons.append(f"ENVIRONMENT={label}")
    if "supabase" in host:
        reasons.append(f"host {host!r} looks like hosted Supabase")
    return reasons


def guard_target(
    url: str,
    *,
    write: bool,
    confirmation: str | None = None,
    production_confirmation: str | None = None,
    environment: str | None = None,
) -> list[str]:
    """Refuse an unconfirmed or production target.

    Fail closed twice over:

    * EVERY write requires ``confirmation`` to repeat the target database name
      exactly (``--confirm-target``). The environment label never authorises a
      write on its own: ``ENVIRONMENT=development`` says how the *process* was
      started, not which database the URL names, so typing the wrong URL while
      developing would otherwise be enough to overwrite a live database.
    * a target classified as production additionally needs
      ``MIGRATION_ALLOW_PRODUCTION=1`` and ``--confirm-production-target`` with
      the same database name.

    ``write=False`` (validation, ``--dry-run``) only warns: a read-only run
    cannot damage production and must remain available for post-cutover checks.
    """
    reasons = production_reasons(url, environment)
    where = describe_target(url)
    name = target_database(url)

    if not write:
        if not reasons:
            return []
        warning = (
            f"NOTE: {where} is classified as PRODUCTION "
            f"({'; '.join(reasons)}). This run is READ-ONLY and writes nothing."
        )
        print(warning, file=sys.stderr)
        return [warning]

    if not name or confirmation != name:
        raise MigrationError(
            f"Refusing to WRITE to {where}: the target was not confirmed. "
            f"Re-run with --confirm-target {name or '<database name>'} - the "
            "target database name, repeated exactly. ENVIRONMENT=development "
            "alone never authorises a write. Nothing was written."
        )

    if not reasons:
        return []

    because = "; ".join(reasons)
    override = os.getenv(PRODUCTION_OVERRIDE_ENV, "").strip().lower() in _TRUTHY
    if not override or production_confirmation != name:
        raise MigrationError(
            f"Refusing to WRITE to {where}: it is classified as PRODUCTION "
            f"({because}). This copy would overwrite live data. If that is truly "
            f"intended, set {PRODUCTION_OVERRIDE_ENV}=1 AND pass "
            f"--confirm-production-target {name}. "
            "Nothing was written."
        )

    print(
        f"WARNING: writing to {where}, explicitly confirmed as PRODUCTION "
        f"({because}).",
        file=sys.stderr,
    )
    return []


#: The only revision a legacy copy may be written into. The 2A/2B revisions run
#: data backfills inside ``upgrade()``, so the rows must already be present when
#: they execute; copying at any other revision silently produces a database with
#: no identities and no verifications.
COPY_REVISION = "f2b3c4d5e6a7"


def copy_revision_problem(found: str | None) -> str | None:
    """Why the target revision forbids a copy; None means "correct revision"."""
    if found == COPY_REVISION:
        return None
    if found is None:
        return (
            "the target has no alembic_version row, so it is not managed by "
            f"Alembic. Build it with `alembic upgrade {COPY_REVISION}` on an "
            "empty database first. Nothing was written."
        )
    return (
        f"the target is at revision {found}, but the legacy copy must run at "
        f"{COPY_REVISION} - before the 2A/2B backfills. Run "
        f"`alembic upgrade {COPY_REVISION}`, copy, then `alembic upgrade head`. "
        "Nothing was written."
    )


#: Quote statuses that fall under ``uq_quotes_provider_request_live`` (mirrors
#: ``LIVE_QUOTE_STATUSES_SQL`` in app/models/quote.py and the partial index
#: predicate created by c6d7e8f9a0b1).
LIVE_QUOTE_STATUSES = ("submitted", "under_review", "accepted")


def live_quote_duplicates(rows):
    """Groups of more than one live quote for one (provider, request) pair.

    ``rows`` are dicts ALREADY expressed in the target status vocabulary (the
    enum map has run), because a legacy ``pending`` mapped to ``submitted``
    participates in the index. Returns ``[((provider_id, request_id), members)]``
    in a stable order so the report is reproducible.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if str(row.get("status")) not in LIVE_QUOTE_STATUSES:
            continue
        key = (str(row.get("provider_id")), str(row.get("request_id")))
        groups.setdefault(key, []).append(row)
    return [(key, members) for key, members in groups.items() if len(members) > 1]


def _spec_source_columns(spec) -> set[str]:
    """Every legacy column a spec reads: ``src`` and ``enum`` sources, plus key."""
    columns: set[str] = set()
    for how in spec["columns"].values():
        if not how:
            continue
        if how[0] == "src":
            columns.add(how[1])
        elif how[0] == "enum":
            columns.add(how[2])
    if spec.get("match_on"):
        columns.add(spec["match_on"])
    return columns


def legacy_column_problems(actual_columns: dict, specs=SPECS) -> list[str]:
    """Mismatches between the copy spec and the legacy database's real columns.

    ``actual_columns`` maps table -> set of column names, or None for a table
    that does not exist. A spec that reads a column the database does not have
    would otherwise resolve to NULL through ``row.get`` - silently losing data
    on a schema the reconstruction got slightly wrong. A legacy column with no
    mapping is refused for the same reason: it would be dropped without a
    decision.
    """
    problems: list[str] = []
    for spec in specs:
        table = spec["table"]
        actual = actual_columns.get(table)
        if actual is None:
            problems.append(f'legacy table "{table}" does not exist')
            continue
        referenced = _spec_source_columns(spec)
        missing = sorted(referenced - actual)
        if missing:
            problems.append(
                f'legacy table "{table}" is missing mapped source column(s): '
                + ", ".join(missing)
            )
        unmapped = sorted(actual - referenced)
        if unmapped:
            problems.append(
                f'legacy table "{table}" has column(s) with no mapping in SPECS: '
                + ", ".join(unmapped)
            )
    return problems


def _fetch_columns(conn, table: str) -> set[str] | None:
    """Real column names of one legacy table, or None when it does not exist."""
    rows = _all(
        conn,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    )
    columns = {r[0] for r in rows}
    return columns or None


def target_revision(conn) -> str | None:
    """The target's ``alembic_version``, or None when the table is absent."""
    if _scalar(conn, "SELECT to_regclass('public.alembic_version')") is None:
        return None
    return _scalar(conn, "SELECT version_num FROM alembic_version")


def _all(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _scalar(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    return row[0] if row else None


def _all_dicts(conn, table):
    """Every row of a legacy table as a dict, without changing the session."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(f'SELECT * FROM "{table}"')
        return cur.fetchall()


def _quote_status_map(quote_pending_status: str | None) -> dict[str, str]:
    mapping = dict(QUOTE_STATUS_BASE)
    if quote_pending_status:
        # Only valid target members may be chosen; the operator decides, the
        # script never guesses.
        mapping["pending"] = quote_pending_status
    return mapping


def _mapped_value(how, row):
    """Resolve a non-enum mapping (used for merge comparison)."""
    if how is None:
        return None
    kind, *rest = how
    return (row.get(rest[0]) if kind == "src" else rest[0])


def _merge_divergences(spec, rows, target):
    """Rows a match_on table would keep from the target instead of the source.

    The catalogue is seeded by the migration chain, so a legacy row with a
    matching key is NOT inserted: the seeded row wins. That silently changes
    any other column the legacy row carries (e.g. its category_group), so every
    difference is collected and surfaced rather than swallowed.
    """
    key = spec["match_on"]
    # ``id`` is deliberately NOT an ordinary divergence: a name match says
    # nothing about the ids, and a differing id is handled (or refused) by the
    # dedicated adoption path. Reporting it here would drown the real column
    # differences and print an id "superseded" message that adoption contradicts.
    columns = [c for c in spec["columns"] if c not in {key, "id"}]
    projection = ", ".join(f'"{c}"' for c in [key, *columns])
    with target.cursor() as cur:
        cur.execute(f'SELECT {projection} FROM "{spec["table"]}"')
        existing = {r[0]: dict(zip(columns, r[1:])) for r in cur.fetchall()}

    found_divergences = []
    for row in rows:
        retained = existing.get(row.get(key))
        if retained is None:
            continue
        for column in columns:
            expected = _mapped_value(spec["columns"][column], row)
            if expected != retained[column]:
                found_divergences.append(
                    (spec["table"], row.get(key), column, expected, retained[column]))
    return found_divergences


# ---------------------------------------------------------------------------
# Catalogue ID preservation.
#
# `service_categories` is matched on `name` because the migration chain seeds the
# catalogue itself: a legacy row whose name already exists is not inserted. A
# name match says NOTHING about the ids, though. Skipping such a row silently
# discarded the production UUID, so every later reference to it resolved to
# nothing (and the loss never appeared in the report).
#
# The helpers below make that conflict explicit, and give the operator exactly
# one safe way to keep the legacy UUID.
# ---------------------------------------------------------------------------

#: Tables whose primary key may be re-pointed at the legacy value. Only the
#: catalogue qualifies. Whether the catalogue id is actually safe to rewrite is
#: CHECKED at run time (see ``_adoption_problems``): the run refuses when the
#: legacy UUID already belongs to another row, or when any foreign key points at
#: ``service_categories.id``. Any other table is refused rather than guessed at.
ID_ADOPTABLE_TABLES = {"service_categories"}

#: Every foreign key in the target that points at the given table.
FOREIGN_KEYS_TO_QUERY = (
    "SELECT c.conrelid::regclass::text, c.conname "
    "FROM pg_constraint c "
    "WHERE c.contype = 'f' AND c.confrelid = %s::regclass "
    "ORDER BY 1, 2"
)


def _catalogue_id_decision(table, legacy_id, retained_id, adopt_ids):
    """What to do when a match_on row already exists in the target.

    "same"     the target already carries the legacy id — nothing to do
    "adopt"    the ids differ and the operator asked to keep the legacy one
    "conflict" the ids differ and nothing was authorised — the caller must refuse
    """
    if legacy_id is None or retained_id is None:
        return "same"
    if str(legacy_id) == str(retained_id):
        return "same"
    if adopt_ids and table in ID_ADOPTABLE_TABLES:
        return "adopt"
    return "conflict"


def _catalogue_id_conflicts(spec, rows, target):
    """(table, name, legacy_id, retained_id) for match_on rows whose ids differ.

    Collected on every run (including ``--dry-run``) so the difference is
    visible before anything is written.
    """
    key = spec["match_on"]
    table = spec["table"]
    with target.cursor() as cur:
        cur.execute(f'SELECT "{key}", "id" FROM "{table}"')
        retained_by_name = {row[0]: row[1] for row in cur.fetchall()}

    found = []
    for row in rows:
        name = row.get(key)
        retained_id = retained_by_name.get(name)
        if retained_id is None:
            continue
        if _catalogue_id_decision(table, row.get("id"), retained_id, False) == "conflict":
            found.append((table, name, row.get("id"), retained_id))
    return found


def _foreign_keys_to(cur, table):
    """(child_table, constraint_name) for every FK pointing at ``table``.

    Read from ``pg_constraint`` so the answer comes from the target schema that
    will actually be written, not from the models.
    """
    cur.execute(FOREIGN_KEYS_TO_QUERY, (f'public."{table}"',))
    return [(row[0], row[1]) for row in cur.fetchall()]


def _adoption_problems(cur, spec, legacy_id, name):
    """Reasons the legacy UUID must NOT be adopted for ``name``. Empty is safe.

    Two conditions make the rewrite unsafe:

    1. another target row already holds the legacy UUID — rewriting would give
       two categories the same id;
    2. any foreign key references ``service_categories.id`` — dependent rows
       would silently start pointing at a different category.
    """
    table = spec["table"]
    key = spec["match_on"]
    problems = []
    cur.execute(
        f'SELECT "{key}", id FROM "{table}" WHERE id = %s',
        (legacy_id,),
    )
    owner = cur.fetchone()
    if owner is not None:
        problems.append(
            f"id {legacy_id} already belongs to category {owner[0]!r} "
            f"(id {owner[1]}); it cannot also be given to {name!r}")
    for child, constraint in _foreign_keys_to(cur, table):
        problems.append(
            f"foreign key {constraint} on {child} references {table}.id; "
            "re-pointing the id would silently re-point dependent rows")
    return problems


def _adopt_catalogue_id(cur, spec, legacy_id, name):
    """Re-point the already-seeded row at the legacy UUID. Returns rows updated."""
    cur.execute(
        f'UPDATE "{spec["table"]}" SET id = %s WHERE "{spec["match_on"]}" = %s',
        (legacy_id, name),
    )
    return cur.rowcount


def _adopt_catalogue_id_guarded(cur, spec, legacy_id, name):
    """Adopt the legacy UUID only when it is safe.

    Raises :class:`MigrationError` instead of guessing. The caller runs this
    inside the one write transaction, so the raise rolls the whole copy back.
    """
    blocked = _adoption_problems(cur, spec, legacy_id, name)
    if blocked:
        raise MigrationError(
            f"cannot adopt catalogue id {legacy_id} for {name!r}: "
            + "; ".join(blocked))
    return _adopt_catalogue_id(cur, spec, legacy_id, name)


def _resolve(spec, row, quote_map, problems, table, pk,
             unresolved_quote_status=None, request_types=None):
    values = []
    for column, how in spec["columns"].items():
        if how is None:
            values.append(None)
            continue
        kind, *rest = how
        if kind == "src":
            values.append(row.get(rest[0]))
            continue
        if kind == "rowmap":
            value = (request_types or {}).get(str(pk))
            if value is None:
                problems.append((table, pk, column, "no decision",
                                 "no request-type decision for this row"))
            values.append(value)
            continue
        if kind == "const":
            values.append(rest[0])
            continue
        if kind == "enum":
            enum_name, source_column = rest
            raw = row.get(source_column)
            mapping = quote_map if enum_name == "quotestatus" else ENUM_MAPS[enum_name]
            if raw is None:
                problems.append((table, pk, source_column, "NULL", "no mapping for NULL"))
                values.append(None)
                if unresolved_quote_status is not None and enum_name == "quotestatus":
                    unresolved_quote_status.add("NULL")
            elif raw not in mapping:
                problems.append((table, pk, source_column, raw, "unmapped enum value"))
                values.append(None)
                if unresolved_quote_status is not None and enum_name == "quotestatus":
                    unresolved_quote_status.add(raw)
            else:
                values.append(mapping[raw])
    return values


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--legacy-url", required=True,
                        help="scratch database holding the nine legacy tables")
    parser.add_argument("--target-url", required=True,
                        help="database migrated to exactly f2b3c4d5e6a7 "
                             "(`alembic upgrade f2b3c4d5e6a7`), NOT to head; the "
                             "revision is asserted before anything is read")
    parser.add_argument("--dry-run", action="store_true",
                        help="read, translate and validate; write nothing")
    parser.add_argument("--confirm-target", metavar="DATABASE",
                        help="required for EVERY write (not for --dry-run): the "
                             "target database name, repeated exactly. "
                             "ENVIRONMENT=development does not replace it")
    parser.add_argument("--confirm-production-target", metavar="DATABASE",
                        help="required in addition to --confirm-target (with "
                             "MIGRATION_ALLOW_PRODUCTION=1) before this script "
                             "will write to a database classified as production; "
                             "must repeat the DATABASE name exactly")
    parser.add_argument("--allow-existing", action="store_true",
                        help="permit a target table that already has rows "
                             "(duplicate primary keys are then skipped)")
    parser.add_argument("--request-types", metavar="PATH",
                        help="JSON object {legacy service_requests id: "
                             "'service'|'supply'} holding the request-type "
                             "decision for every legacy request that the legacy "
                             "evidence cannot decide. Ambiguous rows refuse the "
                             "run rather than being classified as 'service'")
    parser.add_argument("--quote-pending-status", choices=["submitted", "draft", "under_review"],
                        help="target status for legacy quotes.status='pending' "
                             "(no equivalent exists in QuoteStatus; required only "
                             "if such rows are present)")
    parser.add_argument("--accept-catalogue-regrouping", action="store_true",
                        help="allow legacy service_categories rows that already "
                             "exist by name to keep the seeded category_group "
                             "(the legacy grouping is then NOT preserved)")
    parser.add_argument("--adopt-catalogue-ids", action="store_true",
                        help="when a legacy service_categories row matches a "
                             "seeded row by NAME but not by ID, re-point the "
                             "seeded row at the legacy UUID instead of dropping "
                             "it. The run refuses if the legacy UUID already "
                             "belongs to another row, or if any foreign key "
                             "references service_categories.id. Without this "
                             "flag such an id conflict REFUSES the run")
    args = parser.parse_args(argv)

    quote_map = _quote_status_map(args.quote_pending_status)
    try:
        request_decisions = (load_request_type_map(args.request_types)
                             if args.request_types else {})
    except MigrationError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1

    # Refuse a production TARGET before opening any connection. A dry run is
    # read-only and only warns.
    try:
        guard_target(
            args.target_url,
            write=not args.dry_run,
            confirmation=args.confirm_target,
            production_confirmation=args.confirm_production_target,
        )
    except MigrationError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1

    legacy = psycopg2.connect(args.legacy_url)
    target = psycopg2.connect(args.target_url)
    legacy.set_session(readonly=True)
    target.autocommit = False

    problems: list[tuple] = []
    divergences: list[tuple] = []
    id_conflicts: list[tuple] = []
    report: list[tuple[str, int, int]] = []
    unresolved_quote_status: set = set()

    try:
        # PHASE 0 - prove the two databases are the ones SPECS describes, before
        # reading a single row. A wrong target revision or a legacy column the
        # spec does not know about is refused here, not discovered afterwards.
        revision_problem = copy_revision_problem(target_revision(target))
        if revision_problem:
            raise MigrationError(revision_problem)

        actual_columns = {
            spec["table"]: _fetch_columns(legacy, spec["table"])
            for spec in SPECS
        }
        column_problems = legacy_column_problems(actual_columns)
        if column_problems:
            target.rollback()
            print("REFUSED: the legacy database does not match the copy spec. "
                  "Nothing was written.\n", file=sys.stderr)
            for problem in column_problems:
                print(f"  {problem}", file=sys.stderr)
            return 1

        # PHASE 0b - the legacy schema has no request_type column, so decide each
        # row from evidence or from the operator's explicit decision file. An
        # ambiguous row stops the run: silently calling it "service" is exactly
        # the classification error this check exists to prevent.
        request_rows = _all_dicts(legacy, "service_requests")
        roles_by_request: dict = {}
        for request_id, role in _all(
                legacy,
                "SELECT q.request_id, u.role::text FROM quotes q "
                "JOIN users u ON u.id = q.provider_id"):
            roles_by_request.setdefault(str(request_id), []).append(role)

        (request_types, inferred, ambiguous,
         disagreements, unknown) = request_type_plan(
            request_rows, roles_by_request, request_decisions)

        for request_id, chosen, suggested, why in disagreements:
            print(f"NOTE: --request-types set request {request_id} to {chosen!r}, "
                  f"but the legacy evidence suggests {suggested!r} ({why}).",
                  file=sys.stderr)
        for request_id, chosen, why in inferred:
            print(f"REQUEST TYPE inferred request {request_id}: {chosen} ({why})")

        if unknown:
            target.rollback()
            print("REFUSED: --request-types names id(s) that are not legacy "
                  "service_requests. Nothing was written.\n", file=sys.stderr)
            for request_id, value in unknown:
                print(f"  {request_id}: {value}", file=sys.stderr)
            return 1

        if ambiguous:
            target.rollback()
            print(f"REFUSED: {len(ambiguous)} legacy request(s) cannot be "
                  "classified as service or supply. Nothing was written.\n",
                  file=sys.stderr)
            for request_id, service_type, why in ambiguous:
                print(f"  request {request_id}: service_type={service_type!r} "
                      f"- {why}", file=sys.stderr)
            print("\nThe legacy service_requests table has no request_type column "
                  "and service_type is free text, so these rows have no reliable "
                  "discriminator. Inspect them and record the decision in a JSON "
                  "object like {\"<legacy request id>\": \"service\"} (or "
                  "\"supply\"), then re-run with --request-types <file>. "
                  "Nothing was written.", file=sys.stderr)
            return 1

        print(f"REQUEST TYPES: {len(request_types)} request(s) decided "
              f"({len(inferred)} from evidence).")

        # PHASE 1 - read and translate every table before writing anything, so
        # one unmapped value cannot leave a half-migrated database behind.
        staged = []
        with legacy.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            for spec in SPECS:
                table = spec["table"]
                cur.execute(f'SELECT * FROM "{table}"')
                rows = cur.fetchall()

                if not spec.get("match_on"):
                    with target.cursor() as tcur:
                        tcur.execute(f'SELECT count(*) FROM "{table}"')
                        existing = tcur.fetchone()[0]
                    if existing and not args.allow_existing:
                        raise MigrationError(
                            f'target table "{table}" already contains {existing} rows; '
                            f"refusing to touch a non-empty table (use --allow-existing "
                            f"only on a rehearsal database)"
                        )

                if spec.get("match_on"):
                    divergences.extend(_merge_divergences(spec, rows, target))
                    # A name match is not proof the ids are interchangeable.
                    id_conflicts.extend(_catalogue_id_conflicts(spec, rows, target))

                prepared = [(row.get("id"),
                             _resolve(spec, row, quote_map, problems, table,
                                      row.get("id"), unresolved_quote_status,
                                      request_types))
                            for row in rows]
                staged.append((spec, len(rows), prepared))

        if problems:
            target.rollback()
            print("REFUSED: unmapped values found. Nothing was written.\n", file=sys.stderr)
            for table, pk, column, raw, why in problems:
                print(f"  {table}.{column} = {raw!r} (row id {pk}): {why}",
                      file=sys.stderr)
            if unresolved_quote_status:
                print("\nLegacy quotes.status has value(s) with no QuoteStatus "
                      f"member: {sorted(unresolved_quote_status)}. "
                      "Choose their meaning explicitly with "
                      "--quote-pending-status {submitted,draft,under_review}.",
                      file=sys.stderr)
            return 1

        # Pre-copy check: uq_quotes_provider_request_live is a partial unique
        # index over live quotes, and a legacy pair that collides would abort the
        # transaction mid-insert with a bare integrity error. Name the rows first.
        duplicates: list = []
        for spec, _n, prepared in staged:
            if spec["table"] != "quotes":
                continue
            columns = list(spec["columns"])
            candidates = [dict(zip(columns, values)) for _pk, values in prepared]
            if args.allow_existing:
                candidates.extend(
                    {"id": r[0], "provider_id": r[1], "request_id": r[2],
                     "status": r[3]}
                    for r in _all(
                        target, 'SELECT id, provider_id, request_id, status::text '
                                'FROM "quotes"'))
            duplicates = live_quote_duplicates(candidates)

        if duplicates:
            target.rollback()
            print(f"REFUSED: {len(duplicates)} (provider, request) pair(s) would "
                  "hold more than one live quote, which "
                  "uq_quotes_provider_request_live (status in submitted, "
                  "under_review, accepted) rejects. Nothing was written.\n",
                  file=sys.stderr)
            for (provider, request), members in duplicates:
                print(f"  provider {provider} x request {request}:", file=sys.stderr)
                for member in members:
                    print(f"    quote {member.get('id')} "
                          f"status={member.get('status')}", file=sys.stderr)
            print("\nDecide which quote to keep and set the others to 'rejected' in "
                  "the legacy rows (a rejected quote may be re-submitted), or "
                  "exclude them before copying. Then re-run. Nothing was written.",
                  file=sys.stderr)
            return 1

        if id_conflicts and not args.adopt_catalogue_ids:
            target.rollback()
            print(f"REFUSED: {len(id_conflicts)} legacy row(s) share a name with "
                  "an existing target row but not its ID. Nothing was written.\n",
                  file=sys.stderr)
            for table, key, legacy_id, retained_id in id_conflicts:
                print(f"  {table} name={key!r}: legacy id {legacy_id} but the "
                      f"target row has id {retained_id}", file=sys.stderr)
            print("\nA matching name does not mean the IDs are interchangeable, and "
                  "skipping the row would silently discard the legacy UUID. Re-run "
                  "with --adopt-catalogue-ids to keep the legacy UUID on the "
                  "seeded row, or map the catalogue explicitly first.", file=sys.stderr)
            return 1

        if id_conflicts and args.adopt_catalogue_ids:
            # Adoption is NOT assumed safe. Refuse here, before any write, when
            # the legacy UUID is taken by another row or a foreign key points at
            # the catalogue PK. The write loop repeats the check per row so a
            # change during the copy still aborts and rolls back.
            specs_by_table = {spec["table"]: spec for spec, _n, _p in staged}
            unsafe: list = []
            with target.cursor() as ccur:
                for table, key, legacy_id, _retained_id in id_conflicts:
                    unsafe.extend(_adoption_problems(
                        ccur, specs_by_table[table], legacy_id, key))
            if unsafe:
                target.rollback()
                print("REFUSED: --adopt-catalogue-ids is not safe on this "
                      "target. Nothing was written.\n", file=sys.stderr)
                for problem in unsafe:
                    print(f"  {problem}", file=sys.stderr)
                print("\nAn id may only be adopted when no other target row holds "
                      "it and nothing references service_categories.id. "
                      "Resolve the conflict by hand, or drop "
                      "--adopt-catalogue-ids to keep the seeded ids.",
                      file=sys.stderr)
                return 1

        if divergences and not args.accept_catalogue_regrouping:
            target.rollback()
            print("REFUSED: merged rows would keep the seeded values and lose "
                  "legacy ones. Nothing was written.\n", file=sys.stderr)
            for table, key, column, legacy_value, retained in divergences:
                print(f"  {table} name={key!r}.{column} = {legacy_value!r} in the "
                      f"legacy row, but the seeded row has {retained!r}",
                      file=sys.stderr)
            print(f"\n{len(divergences)} value(s) across "
                  f"{len({d[0] for d in divergences})} table(s). Confirm that the "
                  "seeded catalogue supersedes the legacy values with "
                  "--accept-catalogue-regrouping, or map them explicitly first.",
                  file=sys.stderr)
            return 1

        # PHASE 2 - insert in FK-safe order, one transaction.
        # psycopg2 hands jsonb back as a Python object, which it would adapt as
        # an ARRAY; the target columns are `json`, so those values are
        # re-serialized through psycopg2's Json adapter.
        json_columns = {
            (t, c) for t, c in _all(
                target,
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND data_type IN ('json','jsonb')")
        }
        adoptions: list[tuple] = []
        for spec, n_rows, prepared in staged:
            table = spec["table"]
            columns = list(spec["columns"].keys())
            placeholders = ", ".join(["%s"] * len(columns))
            sql = (f'INSERT INTO "{table}" ({", ".join(columns)}) '
                   f'VALUES ({placeholders})')
            if args.allow_existing:
                sql += " ON CONFLICT (id) DO NOTHING"

            inserted = matched = adopted = 0
            match_on = spec.get("match_on")
            if not args.dry_run:
                with target.cursor() as tcur:
                    for _pk, values in prepared:
                        values = [
                            psycopg2.extras.Json(v)
                            if (table, col) in json_columns and isinstance(v, (dict, list))
                            else v
                            for col, v in zip(columns, values)
                        ]
                        if match_on:
                            idx = list(spec["columns"]).index(match_on)
                            # Read the retained row's ID, not merely "does a row
                            # exist": existence is not id equivalence.
                            tcur.execute(
                                f'SELECT id FROM "{table}" WHERE "{match_on}" = %s',
                                (values[idx],))
                            retained = tcur.fetchone()
                            if retained is not None:
                                matched += 1
                                if args.adopt_catalogue_ids and "id" in spec["columns"]:
                                    legacy_id = values[list(spec["columns"]).index("id")]
                                    if (_catalogue_id_decision(
                                            table, legacy_id, retained[0], True)
                                            == "adopt"):
                                        # Same guard as the pre-write check, now
                                        # inside the write transaction: a
                                        # failure raises, the outer handler
                                        # rolls back, nothing is committed.
                                        updated = _adopt_catalogue_id_guarded(
                                            tcur, spec, legacy_id, values[idx])
                                        adopted += updated
                                        if updated:
                                            adoptions.append(
                                                (table, values[idx], retained[0],
                                                 legacy_id))
                                continue
                        tcur.execute(sql, values)
                        inserted += tcur.rowcount
            report.append((table, n_rows, inserted if not args.dry_run else 0, matched))

        if args.dry_run:
            target.rollback()
            print("DRY RUN - nothing written")
        else:
            target.commit()
            print("COMMITTED")

        print(f"\n{'table':22} {'legacy':>7} {'inserted':>9} {'matched':>8}")
        for table, n_src, n_ins, n_match in report:
            print(f"{table:22} {n_src:>7} {n_ins:>9} {n_match:>8}")
        print(f"{'TOTAL':22} {sum(r[1] for r in report):>7} "
              f"{sum(r[2] for r in report):>9} {sum(r[3] for r in report):>8}")
        if id_conflicts and args.adopt_catalogue_ids:
            if args.dry_run:
                print(f"\nCATALOGUE ID ADOPTION (planned; dry run wrote nothing): "
                      f"{len(id_conflicts)} row(s) would be re-pointed at the "
                      "legacy id.")
                for table, key, legacy_id, retained_id in id_conflicts:
                    print(f"  {table} name={key!r}: id {retained_id} -> {legacy_id}")
            elif adoptions:
                print(f"\nCATALOGUE ID ADOPTION: {len(adoptions)} row(s) re-pointed "
                      "at the legacy id.")
                for table, key, retained_id, legacy_id in adoptions:
                    print(f"  {table} name={key!r}: id {retained_id} -> {legacy_id}")
            else:
                print(f"\nNOTE: --adopt-catalogue-ids was given but no row was "
                      f"re-pointed, although {len(id_conflicts)} id conflict(s) "
                      "were found before the copy. Verify the catalogue by hand.")
        if divergences:
            print(f"\nACCEPTED DIVERGENCE: {len(divergences)} legacy value(s) were "
                  "superseded by the seeded catalogue (--accept-catalogue-regrouping):")
            for table, key, column, legacy_value, retained in divergences:
                print(f"  {table} name={key!r}.{column}: {legacy_value!r} -> {retained!r}")
        return 0
    except Exception as exc:  # noqa: BLE001 - must roll back and fail loudly
        target.rollback()
        print(f"FAILED: {exc}\nNothing was written.", file=sys.stderr)
        return 1
    finally:
        legacy.close()
        target.close()


if __name__ == "__main__":
    sys.exit(main())
