#!/usr/bin/env python
"""Validate a legacy -> new schema migration without changing either database.

Read-only. Compares the nine legacy tables against the migrated schema and
prints PASS/FAIL per check; exits non-zero if anything fails.

Checks
  1. row counts per table (legacy vs target) and the 44-row total
  2. primary-key identity: the same set of ids survives, and key business fields
     (email, amount, file_url, rating, ...) are unchanged
  3. foreign-key integrity in the target (no orphans) plus every expected FK
     constraint present
  4. enum columns: every stored value is a member of the model's enum
  5. schema objects: required indexes/constraints exist
  6. Alembic bookkeeping: alembic_version equals the expected head
  7. full row fidelity: for EVERY mapped column of EVERY row the target value
     equals the source value (translated through the enum maps), and columns
     with no legacy source are NULL or the documented constant. This is what
     proves nothing was silently altered — row counts alone would not.
  8. request types: every legacy request has a service/supply decision. The
     legacy table has no discriminator, so the copier's own classification is
     re-run here (with the same --request-types file); an ambiguous row fails.

STAGES
    The validator runs twice in a cutover, against two different schemas:

    ``legacy-copy``  (DEFAULT) the target is at revision f2b3c4d5e6a7: the
                     legacy rows have been copied but the 2A/2B revisions have
                     NOT run yet. Use this immediately after migrate_legacy.py.
    ``final``        the target is at b7c1d2e3f4a5: ``alembic upgrade head``
                     completed after the copy, so identities/verifications
                     exist and the chain is complete. This stage additionally
                     checks the 2A identity backfill and the 2B verification
                     backfill. (b7c1d2e3f4a5 is the current head; it revises
                     a8b9c0d1e2f3 and adds the open-listing-payment partial
                     unique index, which changes no rows.)

    The expected head is fixed per stage and is never guessed: a database at the
    wrong revision fails the check with a message naming the stage.

USAGE
    python ops/legacy_migration/validate_migration.py \
        --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL"            # after the copy
    python ops/legacy_migration/validate_migration.py \
        --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL" --stage final   # after upgrade head

The two URLs may point at the same database if the legacy tables live there.
Read-only: both sessions are opened with ``readonly=True`` and nothing is
written. A production target only produces a warning here.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import psycopg2
import psycopg2.extras

# The copy spec is the single source of truth for what was migrated, so the
# validator checks exactly the columns the copier writes rather than a hand-
# maintained second list.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from migrate_legacy import (  # noqa: E402
    ENUM_MAPS,
    SPECS,
    _quote_status_map,
    MigrationError,
    guard_target,
    load_request_type_map,
    request_type_plan,
)

#: Validation stage names, and the Alembic head each one MUST see.
STAGE_LEGACY_COPY = "legacy-copy"
STAGE_FINAL = "final"
STAGE_HEADS = {
    STAGE_LEGACY_COPY: "f2b3c4d5e6a7",
    STAGE_FINAL: "b7c1d2e3f4a5",
}
#: Unambiguous and safe: the first, row-fidelity validation of a cutover happens
#: right after the copy, before 2A/2B run.
DEFAULT_STAGE = STAGE_LEGACY_COPY


def resolve_expected_head(stage: str) -> str:
    """The head this stage requires, or ValueError for an unknown stage."""
    try:
        return STAGE_HEADS[stage]
    except KeyError:
        raise ValueError(
            f"unknown validation stage {stage!r}; expected one of "
            f"{sorted(STAGE_HEADS)}"
        ) from None


def head_mismatch_message(stage: str, found: str | None) -> str:
    """Which head the stage wanted, and why that stage wants it."""
    expected = STAGE_HEADS[stage]
    if stage == STAGE_LEGACY_COPY:
        why = (
            "legacy-copy validation runs BEFORE the 2A/2B revisions: run "
            "`alembic upgrade f2b3c4d5e6a7`, copy, then validate. If this "
            "database is already at the final head, use --stage final."
        )
    else:
        why = (
            "final validation runs only AFTER `alembic upgrade head` has "
            "completed the 2A/2B revisions. If the copy has not been validated "
            "yet, use --stage legacy-copy first."
        )
    return f"stage {stage!r} expects alembic head {expected}, found {found}. {why}"

# table -> (legacy table, [(target expression, legacy expression, label)])
KEY_FIELDS = {
    "users": ("users", [("email", "email", "email")]),
    "profiles": ("profiles", [("user_id", "user_id", "profile owner")]),
    "documents": ("documents", [("file_url", "file_url", "file url"),
                                ("ocr_extracted_data", "ocr_extracted", "ocr payload")]),
    "quotes": ("quotes", [("amount", "amount", "amount"),
                          ("currency", "currency", "currency")]),
    "jobs": ("jobs", [("quote_id", "quote_id", "accepted quote")]),
    "reviews": ("reviews", [("rating", "rating", "rating")]),
    "notifications": ("notifications", [("title", "title", "title")]),
    "service_requests": ("service_requests", [("service_type", "service_type", "service type")]),
    "service_categories": ("service_categories", [("name", "name", "name")]),
}

# Enum columns in the target and the members the ORM can deserialize.
TARGET_ENUMS = {
    ("users", "role"): {"provider", "client", "admin", "supplier"},
    ("profiles", "availability_status"): {"available", "busy", "unavailable"},
    ("profiles", "verification_status"): {"pending", "verified", "rejected"},
    ("documents", "document_type"): {
        "cdc", "coc", "surveyor_license", "vendor_registration",
        "kyc_due_diligence", "form_10f", "no_pe_declaration", "tax_invoice",
        "quotation", "other"},
    ("documents", "verification_status"): {"pending", "verified", "rejected", "extracted"},
    ("jobs", "status"): {"active", "completed", "cancelled"},
    ("jobs", "current_stage"): {"accepted", "scheduled", "engineer_assigned",
                                "in_progress", "waiting_approval", "completed",
                                "cancelled"},
    ("notifications", "type"): {"quote", "quotation", "procurement", "job",
                                "review", "verification", "request", "system",
                                "support", "moderation", "payment"},
    ("quotes", "status"): {"draft", "submitted", "under_review", "accepted",
                           "rejected", "expired"},
    ("service_requests", "urgency"): {"low", "medium", "high"},
    ("service_requests", "status"): {"open", "quoted", "assigned", "awarded",
                                     "completed", "cancelled"},
    ("service_requests", "request_type"): {"service", "supply"},
}

# FK (table, column, referenced table). ON DELETE is asserted separately.
EXPECTED_FKS = [
    ("documents", "user_id", "users"),
    ("jobs", "provider_id", "users"),
    ("jobs", "quote_id", "quotes"),
    ("jobs", "request_id", "service_requests"),
    ("notifications", "user_id", "users"),
    ("profiles", "user_id", "users"),
    ("profiles", "organization_id", "organizations"),
    ("quotes", "provider_id", "users"),
    ("quotes", "request_id", "service_requests"),
    ("reviews", "job_id", "jobs"),
    ("reviews", "reviewed_user_id", "users"),
    ("reviews", "reviewer_id", "users"),
    ("service_requests", "client_id", "users"),
    ("service_requests", "selected_quotation_id", "quotes"),
    ("refresh_sessions", "user_id", "users"),
]

#: FKs that only exist once the 2A/2B revisions have run. Checked in the
#: ``final`` stage only, because the tables are absent at ``legacy-copy``.
#:
#: Each row is ``(table, column, referenced_table, referenced_column,
#: expected confdeltype)``: the fourth element is the referenced COLUMN, and
#: the fifth is the expected ``pg_constraint.confdeltype`` code - ``c`` =
#: CASCADE, ``n`` = SET NULL. ``reviewed_by`` is SET NULL by design (a deleted
#: reviewer must not delete the verification history).
EXPECTED_FKS_FINAL = [
    ("identity_verifications", "company_identity_id", "company_identities", "id", "c"),
    ("identity_verifications", "reviewed_by", "users", "id", "n"),
    ("identity_verification_documents", "verification_id", "identity_verifications", "id", "c"),
    ("identity_verification_documents", "document_id", "documents", "id", "c"),
]

#: Indexes that only exist once the 2A/2B revisions have run. Checked in the
#: ``final`` stage only.
EXPECTED_INDEXES_FINAL = [
    "ix_company_identities_id",
    "ix_company_identities_profile_id",
    "ix_company_identities_identity_type",
    "ix_company_identities_status",
    "ix_company_identities_type_status",
    "ux_company_identities_profile_type",
    "ix_identity_verifications_id",
    "ix_identity_verifications_company_identity_id",
    "ix_identity_verifications_status",
    "ix_identity_verifications_reviewed_by",
    "ix_identity_verifications_identity_submitted",
    "ux_identity_verifications_open",
    "ix_identity_verification_documents_id",
    "ix_identity_verification_documents_verification_id",
    "ix_identity_verification_documents_document_id",
    "ux_identity_verification_documents_link",
]

#: Detailed (name + table + columns + uniqueness + partial predicate) definitions
#: for the identity-related indexes, so the validator can detect a wrong shape,
#: not just a missing name. Predicates are compared after lower-casing/trimming.
EXPECTED_INDEX_DEFINITIONS = [
    {"table": "company_identities", "name": "ux_company_identities_profile_type",
     "columns": ["profile_id", "identity_type"], "unique": True, "predicate": None},
    {"table": "company_identities", "name": "ix_company_identities_type_status",
     "columns": ["identity_type", "status"], "unique": False, "predicate": None},
    {"table": "identity_verifications", "name": "ux_identity_verifications_open",
     "columns": ["company_identity_id"], "unique": True,
     "predicate": "status IN ('pending', 'under_review')"},
    {"table": "identity_verifications", "name": "ix_identity_verifications_identity_submitted",
     "columns": ["company_identity_id", "submitted_at"], "unique": False, "predicate": None},
    {"table": "identity_verification_documents", "name": "ux_identity_verification_documents_link",
     "columns": ["verification_id", "document_id"], "unique": True, "predicate": None},
]

#: Tables/columns backed by a sequence or identity column in this schema.
#: (None: every primary key is a UUID populated by the application/migration.)
SEQUENCE_BACKED_TABLES: set = set()


def sequence_validation_applicable() -> bool:
    return bool(SEQUENCE_BACKED_TABLES)


def _sequence_issues(found_sequences) -> list:
    """Any sequence/identity column is unexpected for this schema."""
    issues = []
    for item in (found_sequences or []):
        issues.append(f"unexpected sequence/identity column: {item}")
    return issues


EXPECTED_IDENTITY_VERIFICATION_DOCUMENT_COUNT = 0

EXPECTED_INDEXES = [
    "ix_users_email", "ix_users_username",
    "uq_quotes_provider_request_live",
    "uq_access_tokens_active_per_owner", "uq_access_tokens_active_per_user",
    "ux_payments_live_utr", "ux_bank_credits_live_utr",
    "ix_services_status", "ix_services_service_id", "ix_services_port_id",
    "ix_refresh_sessions_jti",
    "ix_rate_limit_events_identity_category_created",
]

EXPECTED_COUNTS = {
    "users": 7, "profiles": 3, "documents": 4, "jobs": 2, "notifications": 1,
    "quotes": 3, "reviews": 1, "service_categories": 19, "service_requests": 4,
}


class Checker:
    def __init__(self) -> None:
        self.failures = 0

    def ok(self, label: str, detail: str = "") -> None:
        print(f"PASS  {label}" + (f"  ({detail})" if detail else ""))

    def fail(self, label: str, detail: str) -> None:
        self.failures += 1
        print(f"FAIL  {label}  ({detail})")


def _scalar(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    return row[0] if row else None


def _norm(value):
    """Comparable form of a value read from either database."""
    if isinstance(value, (dict, list)):
        # jsonb comes back as Python objects; compare structurally.
        return repr(value)
    return value


def _expected_value(how, row, quote_map, request_types=None):
    """What the target column must hold, per the copier's own spec."""
    if how is None:
        return None
    kind, *rest = how
    if kind == "src":
        return row.get(rest[0])
    if kind == "const":
        return rest[0]
    if kind == "rowmap":
        # Request type: the copier wrote the explicit/evidence-based decision.
        return (request_types or {}).get(str(row.get("id")))
    enum_name, source_column = rest
    raw = row.get(source_column)
    mapping = quote_map if enum_name == "quotestatus" else ENUM_MAPS[enum_name]
    return mapping.get(raw)


def fidelity_skipped_columns(spec, accept_regrouping, adopt_ids=False) -> set:
    """Columns a merged table may legitimately differ on.

    ``id`` is skipped only when adoption did not run (the seeded id is kept by
    design); with ``--adopt-catalogue-ids`` it must match the legacy value.
    """
    skip: set = set()
    if spec.get("match_on") and not adopt_ids:
        skip.add("id")
    if spec.get("match_on") and accept_regrouping:
        skip.add("category_group")
    return skip


def _check_full_fidelity(c, legacy, target, quote_map, accept_regrouping,
                         adopt_ids=False, request_types=None):
    """Every mapped column of every row must round-trip exactly.

    Merged tables are matched on their key (``name``). Their ``id`` is skipped
    only when the copier did NOT adopt the legacy ids - the seeded catalogue row
    is then kept, so the target id is the seeded one by design. With
    ``--adopt-catalogue-ids`` the legacy id was written onto the seeded row, so
    the id IS compared: an adoption that silently did not happen fails here.
    ``category_group`` is only skipped when the operator explicitly accepted the
    regrouping in the copier.
    """
    for spec in SPECS:
        table = spec["table"]
        key = spec.get("match_on") or "id"
        skip = fidelity_skipped_columns(spec, accept_regrouping, adopt_ids)
        columns = [c for c in spec["columns"] if c not in skip]

        with legacy.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f'SELECT "{key}", * FROM "{table}"')
            src_rows = cur.fetchall()
        projection = ", ".join(f'"{c2}"' for c2 in [key, *columns])
        with target.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f'SELECT {projection} FROM "{table}"')
            dst_rows = cur.fetchall()

        by_key = {_norm(r[key]): r for r in dst_rows}
        mismatches: list[str] = []
        compared = 0
        for row in src_rows:
            k = _norm(row[key])
            found = by_key.get(k)
            if found is None:
                mismatches.append(f"{key}={k}: row missing from target")
                continue
            for column in columns:
                expected = _expected_value(spec["columns"][column], row, quote_map,
                                           request_types)
                actual = found[column]
                if _norm(expected) != _norm(actual):
                    mismatches.append(
                        f"{key}={str(k)[:8]}.{column}: expected {expected!r}, "
                        f"found {actual!r}")
                compared += 1

        if mismatches:
            c.fail(f"row fidelity {table}",
                   f"{len(mismatches)} mismatch(es); first: {mismatches[0]}")
        else:
            c.ok(f"row fidelity {table}",
                 f"{len(src_rows)} rows x {len(columns)} columns")


def _check_identity_backfill(c: "Checker", target) -> None:
    """2A: each vendor profile owns exactly the identity its role declares.

    ``backfill_deterministic_identities`` runs inside ``alembic upgrade head``,
    so this can only be meaningful once the legacy users/profiles are present.
    """
    rows = _all(
        target,
        "SELECT p.id, u.role::text, count(ci.id) "
        "FROM profiles p JOIN users u ON u.id = p.user_id "
        "LEFT JOIN company_identities ci ON ci.profile_id = p.id "
        "WHERE u.role::text IN ('supplier', 'provider') "
        "GROUP BY p.id, u.role::text",
    )
    missing = [str(r[0]) for r in rows if r[2] == 0]
    duplicated = [str(r[0]) for r in rows if r[2] > 1]
    if missing:
        c.fail("2A identities backfilled",
               f"{len(missing)} vendor profile(s) have no identity; first {missing[0]}")
    elif duplicated:
        c.fail("2A identities backfilled",
               f"{len(duplicated)} profile(s) hold more than one identity; "
               f"first {duplicated[0]}")
    else:
        c.ok("2A identities backfilled", f"{len(rows)} vendor profile(s)")

    wrong = _scalar(
        target,
        "SELECT count(*) FROM profiles p JOIN users u ON u.id = p.user_id "
        "JOIN company_identities ci ON ci.profile_id = p.id "
        "WHERE u.role::text IN ('supplier', 'provider') "
        "AND ci.identity_type::text <> u.role::text",
    )
    if wrong:
        c.fail("2A identity types match user role", f"{wrong} mismatch(es)")
    else:
        c.ok("2A identity types match user role")


def classify_verification_backfill(profile_verification_status, user_role, identity_type):
    """Expected verification status for a backfilled identity, or None if unresolved.

    Mirrors ``backfill_legacy_profile_verification`` in
    ``a8b9c0d1e2f3_identity_verification.py`` exactly: a verdict is copied only
    when the identity is the one the account's ``users.role`` already declares.
    """
    if user_role != identity_type:
        return None
    status = (
        "" if profile_verification_status is None
        else str(profile_verification_status).strip().lower()
    )
    if status == "verified":
        return "approved"
    if status == "rejected":
        return "rejected"
    return None


def _verification_backfill_issues(legacy_profiles, target_identities, target_verifications):
    """Pure check of the 2B legacy verification backfill.

    Returns ``(issues, counts)`` where ``issues`` is a list of human-readable
    problems (empty means the backfill is correct) and ``counts`` summarises
    expected vs. found backfilled rows.

    Inputs are lists of dicts:
      legacy_profiles: profile_id, user_role, verification_status, metadata
      target_identities: id, profile_id, identity_type, status, origin
      target_verifications: id, identity_id, status, rejection_reason,
                            review_notes
    """
    issues: list[str] = []

    legacy_by_profile = {str(r["profile_id"]): r for r in legacy_profiles}
    identity_by_id = {str(i["id"]): i for i in target_identities}
    verif_by_identity: dict[str, list[dict]] = {}
    for v in target_verifications:
        verif_by_identity.setdefault(str(v["identity_id"]), []).append(v)

    expected_approved = 0
    expected_rejected = 0

    for ident in target_identities:
        ident_id = str(ident["id"])
        profile_id = str(ident["profile_id"])
        leg = legacy_by_profile.get(profile_id)
        records = verif_by_identity.get(ident_id, [])
        backfilled = [
            v for v in records
            if str(v.get("review_notes") or "").startswith("Backfilled")
        ]

        if leg is None:
            # No legacy profile: nothing may be backfilled onto this identity.
            if backfilled:
                issues.append(
                    f"identity {ident_id}: invented verification record "
                    "(no legacy profile)"
                )
            continue

        expected = classify_verification_backfill(
            leg.get("verification_status"), leg.get("user_role"),
            ident.get("identity_type"),
        )

        if expected is None:
            # No record may be fabricated for an unresolved identity.
            if backfilled:
                issues.append(
                    f"identity {ident_id}: invented verification record "
                    f"(expected unresolved; found {len(backfilled)})"
                )
            continue

        if len(backfilled) != 1:
            issues.append(
                f"identity {ident_id}: expected 1 backfilled verification, "
                f"found {len(backfilled)}"
            )
            continue

        rec = backfilled[0]
        if str(rec.get("status")) != expected:
            issues.append(
                f"identity {ident_id}: expected {expected}, "
                f"found {rec.get('status')}"
            )
        if expected == "rejected":
            meta = leg.get("metadata") or {}
            exp_reason = meta.get("verification_reason") if isinstance(meta, dict) else None
            if exp_reason is not None and rec.get("rejection_reason") != exp_reason:
                issues.append(
                    f"identity {ident_id}: rejection reason mismatch "
                    f"(expected {exp_reason!r}, found {rec.get('rejection_reason')!r})"
                )
        if expected == "approved":
            expected_approved += 1
        else:
            expected_rejected += 1

        # Backfilled approved/rejected records must not flip the identity
        # lifecycle status: 2A left backfilled identities 'active'.
        if ident.get("origin") == "backfill_user_role" and str(ident.get("status")) != "active":
            issues.append(
                f"identity {ident_id}: lifecycle status is "
                f"{ident.get('status')!r}, expected 'active' for a backfilled identity"
            )

    # No verdict may be copied onto an identity whose role does not match.
    for v in target_verifications:
        if not str(v.get("review_notes") or "").startswith("Backfilled"):
            continue
        ident = identity_by_id.get(str(v.get("identity_id")))
        if ident is None:
            issues.append(f"verification {v.get('id')}: orphan identity reference")
            continue
        leg = legacy_by_profile.get(str(ident.get("profile_id")))
        if leg is None or leg.get("user_role") != ident.get("identity_type"):
            issues.append(
                f"verification {v.get('id')}: incorrectly attributed to a "
                "non-matching identity"
            )

    # Duplicated backfilled records on one identity.
    for ident_id, recs in verif_by_identity.items():
        bf = [v for v in recs if str(v.get("review_notes") or "").startswith("Backfilled")]
        if len(bf) > 1:
            issues.append(
                f"identity {ident_id}: duplicated backfilled records ({len(bf)})"
            )

    # Expected vs. found counts for backfilled rows.
    actual_approved = sum(
        1 for v in target_verifications
        if str(v.get("status")) == "approved"
        and str(v.get("review_notes") or "").startswith("Backfilled")
    )
    actual_rejected = sum(
        1 for v in target_verifications
        if str(v.get("status")) == "rejected"
        and str(v.get("review_notes") or "").startswith("Backfilled")
    )
    if actual_approved != expected_approved:
        issues.append(
            f"backfilled approved count: expected {expected_approved}, "
            f"found {actual_approved}"
        )
    if actual_rejected != expected_rejected:
        issues.append(
            f"backfilled rejected count: expected {expected_rejected}, "
            f"found {actual_rejected}"
        )

    # An active CompanyIdentity is not automatically a verified identity: when
    # more than one identity exists, at least one active lifecycle identity must
    # remain without an approved verification record.
    active_ids = {
        str(i["id"]) for i in target_identities if str(i.get("status")) == "active"
    }
    approved_ids = {
        str(v.get("identity_id")) for v in target_verifications
        if str(v.get("status")) == "approved"
    }
    if len(target_identities) > 1 and active_ids and not (active_ids - approved_ids):
        issues.append(
            "every active identity carries an approved verification; "
            "active lifecycle status is not verification"
        )

    counts = {
        "expected_approved": expected_approved,
        "expected_rejected": expected_rejected,
        "actual_approved": actual_approved,
        "actual_rejected": actual_rejected,
    }
    return issues, counts


def _identity_verification_document_issues(links, verifications, documents):
    """Pure check of the identity_verification_documents initial backfill state.

    The legacy backfill never populates this table, so the initial migrated
    state must contain zero links. Inputs are lists of dicts:
      links: id, verification_id, document_id
      verifications: id
      documents: id
    """
    issues: list[str] = []
    verification_ids = {str(v.get("id")) for v in (verifications or [])}
    document_ids = {str(d.get("id")) for d in (documents or [])}
    seen: set[tuple[str, str]] = set()
    for link in (links or []):
        link_id = link.get("id")
        vid = str(link.get("verification_id"))
        did = str(link.get("document_id"))
        if vid not in verification_ids:
            issues.append(
                f"identity verification document link {link_id}: "
                "orphan verification reference"
            )
        if did not in document_ids:
            issues.append(
                f"identity verification document link {link_id}: "
                "orphan document reference"
            )
        key = (vid, did)
        if key in seen:
            issues.append(
                f"identity verification document link {link_id}: duplicate link"
            )
        seen.add(key)

    if len(links or []) != EXPECTED_IDENTITY_VERIFICATION_DOCUMENT_COUNT:
        issues.append(
            f"identity_verification_documents row count: expected "
            f"{EXPECTED_IDENTITY_VERIFICATION_DOCUMENT_COUNT}, "
            f"found {len(links or [])}"
        )
    return issues


def _strip_outer_parentheses(text: str) -> str:
    """Remove balanced outer parentheses only."""
    current = text
    while current.startswith("(") and current.endswith(")"):
        depth = 0
        balanced_outer = True
        for index, char in enumerate(current):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0 and index != len(current) - 1:
                    balanced_outer = False
                    break
            if depth < 0:
                balanced_outer = False
                break
        if not balanced_outer or depth != 0:
            break
        current = current[1:-1]
    return current


def _normalize_predicate_form(predicate) -> str | None:
    """Normalize a supported partial-index predicate to a compact form.

    Only two shapes are supported:
      * ``status IN ('pending', 'under_review')``
      * ``status = ANY (ARRAY['pending', 'under_review'])``

    Known PostgreSQL casts and redundant parentheses are removed. Anything
    else returns ``None``.
    """
    if predicate is None:
        return None
    text = str(predicate).lower().strip()
    if not text:
        return None

    # Remove only known PostgreSQL casts; do not consume following SQL tokens.
    text = re.sub(
        r"::(?:character varying|[a-z_][\w. ]*)(?:\[\])?", "", text
    )
    text = re.sub(r"\s+", "", text)
    # Normalize a parenthesized status column produced by PostgreSQL.
    text = text.replace("(status)", "status")
    # Peel redundant outer parentheses only when they are balanced.
    text = _strip_outer_parentheses(text)
    return text


def _parse_predicate_status_values(normalized: str | None) -> list[str] | None:
    """Parse status values from a normalized supported predicate."""
    if not normalized:
        return None

    # Form 1: status IN ('a', 'b')
    match = re.fullmatch(r"statusin\((.+)\)", normalized)
    if match:
        inner = match.group(1)
        if not re.fullmatch(r"'[^']*'(?:,'[^']*')*", inner):
            return None
        return re.findall(r"'([^']*)'", inner)

    # Form 2: status = ANY (ARRAY['a', 'b']) (PostgreSQL may add parens)
    match = re.fullmatch(r"status=any\(+array\[(.+)\]\)+", normalized)
    if match:
        inner = match.group(1)
        if not re.fullmatch(r"'[^']*'(?:,'[^']*')*", inner):
            return None
        return re.findall(r"'([^']*)'", inner)

    return None


def _predicate_status_values(predicate) -> set[str] | None:
    normalized = _normalize_predicate_form(predicate)
    values = _parse_predicate_status_values(normalized)
    if values is None or len(values) != 2:
        return None
    value_set = set(values)
    if value_set != {"pending", "under_review"}:
        return None
    return value_set


def _partial_index_predicate_matches(expected, actual) -> bool:
    """Compare two partial-index predicates by admitted status values.

    ``None`` on either side means "no predicate". An expected predicate is
    compared to PostgreSQL's normalized output by the set of status values it
    admits, plus a structural check that both are simple inclusions over
    ``status``. This avoids fragile whitespace/cast formatting comparisons
    while still rejecting a predicate that admits a different set of values.
    """
    expected_values = _predicate_status_values(expected)
    actual_values = _predicate_status_values(actual)

    # Both sides must either be "no predicate" or the same inclusion set.
    if expected is None or (isinstance(expected, str) and not expected.strip()):
        return actual is None or (isinstance(actual, str) and not actual.strip())
    if actual is None or (isinstance(actual, str) and not actual.strip()):
        return False
    return expected_values is not None and expected_values == actual_values


def _fk_delete_action_issues(expected, actual) -> list[str]:
    """Verify complete single-column FK constraints and delete actions.

    ``actual`` rows are complete constraint records:
    ``(constraint_id, source_table, source_columns, referenced_table,
    referenced_columns, delete_code)``.
    """
    issues: set[str] = set()
    expected_relationships = {
        (str(row[0]), str(row[1]), str(row[2]), str(row[3]))
        for row in (expected or [])
    }

    for expected_row in (expected or []):
        table, column, ref, ref_column, expected_code = expected_row
        exact = [
            row for row in (actual or [])
            if row[1] == table
            and tuple(row[2]) == (column,)
            and row[3] == ref
            and tuple(row[4]) == (ref_column,)
            and row[5] == expected_code
        ]
        same_shape = [
            row for row in (actual or [])
            if row[1] == table
            and tuple(row[2]) == (column,)
            and row[3] == ref
            and tuple(row[4]) == (ref_column,)
        ]
        composite = [
            row for row in (actual or [])
            if row[1] == table
            and row[3] == ref
            and column in tuple(row[2])
            and ref_column in tuple(row[4])
            and len(tuple(row[2])) > 1
        ]

        if len(exact) > 1:
            issues.add(
                f"duplicate foreign key {table}.{column} -> "
                f"{ref}.{ref_column}"
            )
        elif len(exact) == 1:
            continue
        elif same_shape:
            issues.add(
                f"foreign key {table}.{column} -> {ref}.{ref_column}: "
                f"delete action mismatch (expected {expected_code}, "
                f"found {same_shape[0][5]})"
            )
        elif composite:
            issues.add(
                f"foreign key {table}.{column} -> {ref}.{ref_column}: "
                f"found only in composite constraint {composite[0][0]}"
            )
        else:
            issues.add(
                f"missing foreign key {table}.{column} -> {ref}.{ref_column}"
            )

    # Reject any composite constraint on an expected table/reference pair.
    for row in (actual or []):
        if (
            (row[1], row[3]) in {(r[0], r[2]) for r in (expected or [])}
            and len(tuple(row[2])) > 1
        ):
            issues.add(
                f"unexpected composite foreign key {row[1]}{tuple(row[2])} "
                f"-> {row[3]}{tuple(row[4])}"
            )

    return sorted(issues)


def _index_definition_issues(expected, actual) -> list[str]:
    """Compare expected index definitions against actual DB index metadata.

    ``expected`` / ``actual`` are lists of dicts with keys: name, table,
    columns (list), unique (bool), predicate (str or None).
    """
    issues: list[str] = []
    actual_by_name = {str(i.get("name")): i for i in (actual or [])}
    for exp in (expected or []):
        name = str(exp.get("name"))
        act = actual_by_name.get(name)
        if act is None:
            issues.append(f"missing index {name} on {exp.get('table')}")
            continue
        if str(act.get("table")) != str(exp.get("table")):
            issues.append(
                f"index {name}: table mismatch "
                f"(expected {exp.get('table')}, found {act.get('table')})"
            )
        if list(act.get("columns") or []) != list(exp.get("columns") or []):
            issues.append(
                f"index {name}: columns mismatch "
                f"(expected {exp.get('columns')}, found {act.get('columns')})"
            )
        if bool(act.get("unique")) != bool(exp.get("unique")):
            issues.append(
                f"index {name}: uniqueness mismatch "
                f"(expected {exp.get('unique')}, found {act.get('unique')})"
            )
        if not _partial_index_predicate_matches(
            exp.get("predicate"), act.get("predicate")
        ):
            issues.append(
                f"index {name}: predicate mismatch "
                f"(expected {exp.get('predicate')!r}, found {act.get('predicate')!r})"
            )
    return issues


def _fetch_index_definitions(target) -> list[dict]:
    """Read index metadata from PostgreSQL (final stage)."""
    rows = _all(
        target,
        "SELECT t.relname, i.relname, ix.indisunique, "
        "COALESCE((SELECT array_agg(a.attname ORDER BY k.ord) "
        "  FROM unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ord) "
        "  JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum), "
        "  ARRAY[]::text[]), "
        "pg_get_expr(ix.indpred, ix.indrelid) "
        "FROM pg_index ix "
        "JOIN pg_class i ON i.oid = ix.indexrelid "
        "JOIN pg_class t ON t.oid = ix.indrelid "
        "JOIN pg_namespace n ON n.oid = t.relnamespace "
        "WHERE n.nspname = 'public' AND NOT ix.indisprimary",
    )
    return [
        {"table": r[0], "name": r[1], "unique": r[2],
         "columns": list(r[3]) if r[3] is not None else [],
         "predicate": r[4]}
        for r in rows
    ]


def _check_index_definitions(c: "Checker", target) -> None:
    actual = _fetch_index_definitions(target)
    issues = _index_definition_issues(EXPECTED_INDEX_DEFINITIONS, actual)
    if issues:
        for issue in issues:
            c.fail("index definition", issue)
    else:
        c.ok("index definitions (identity)",
             f"{len(EXPECTED_INDEX_DEFINITIONS)} checked")


def _check_identity_verification_documents(c: "Checker", target) -> None:
    exists = _scalar(target, "SELECT to_regclass('public.identity_verification_documents')")
    if exists is None:
        c.fail("identity_verification_documents table exists", "missing")
        return
    c.ok("identity_verification_documents table exists")

    links = [
        {"id": r[0], "verification_id": r[1], "document_id": r[2]}
        for r in _all(
            target,
            "SELECT id, verification_id, document_id "
            "FROM identity_verification_documents",
        )
    ]
    verifications = [
        {"id": r[0]} for r in _all(target, "SELECT id FROM identity_verifications")
    ]
    documents = [{"id": r[0]} for r in _all(target, "SELECT id FROM documents")]

    issues = _identity_verification_document_issues(links, verifications, documents)
    if issues:
        for issue in issues:
            c.fail("identity_verification_documents", issue)
    else:
        c.ok(
            "identity_verification_documents backfill state",
            f"{len(links)} links (expected "
            f"{EXPECTED_IDENTITY_VERIFICATION_DOCUMENT_COUNT})",
        )


def _check_sequences(c: "Checker", target) -> None:
    found = [r[0] for r in _all(
        target,
        "SELECT table_name || '.' || column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND is_identity = 'YES'",
    )]
    found += [r[0] for r in _all(
        target,
        "SELECT sequence_name FROM information_schema.sequences "
        "WHERE sequence_schema = 'public'",
    )]
    issues = _sequence_issues(found)
    if issues:
        for issue in issues:
            c.fail("sequences", issue)
    else:
        c.ok("sequences", "none (not applicable to this schema)")


def _check_verification_backfill(c: "Checker", legacy, target) -> None:
    """2B: legacy profile verdicts are attributed per identity, correctly."""
    legacy_rows = _all(
        legacy,
        "SELECT p.id, u.role, p.verification_status "
        "FROM profiles p JOIN users u ON u.id = p.user_id",
    )
    legacy_profiles = [
        {"profile_id": r[0], "user_role": r[1], "verification_status": r[2],
         "metadata": None}
        for r in legacy_rows
    ]
    # profile_metadata lives on the migrated (target) profile; pull it for the
    # rejection-reason comparison. Row fidelity already guarantees the rest.
    target_profile_meta = {
        str(r[0]): r[1]
        for r in _all(target, "SELECT id, profile_metadata FROM profiles")
    }
    for lp in legacy_profiles:
        raw = target_profile_meta.get(str(lp["profile_id"]))
        if isinstance(raw, (dict, str)):
            try:
                import json as _json
                lp["metadata"] = _json.loads(raw) if isinstance(raw, str) else raw
            except Exception:  # noqa: BLE001
                lp["metadata"] = None
        else:
            lp["metadata"] = raw if isinstance(raw, dict) else None

    identities = [
        {"id": r[0], "profile_id": r[1], "identity_type": r[2],
         "status": r[3], "origin": r[4]}
        for r in _all(
            target,
            "SELECT id, profile_id, identity_type, status, origin "
            "FROM company_identities",
        )
    ]
    verifications = [
        {"id": r[0], "identity_id": r[1], "status": r[2],
         "rejection_reason": r[3], "review_notes": r[4]}
        for r in _all(
            target,
            "SELECT id, company_identity_id, status, rejection_reason, "
            "review_notes FROM identity_verifications",
        )
    ]

    issues, counts = _verification_backfill_issues(
        legacy_profiles, identities, verifications,
    )

    if issues:
        for issue in issues:
            c.fail("2B verification backfill", issue)
    else:
        c.ok(
            "2B verification backfill",
            f"approved {counts['actual_approved']}, "
            f"rejected {counts['actual_rejected']}",
        )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--legacy-url", required=True)
    ap.add_argument("--target-url", required=True)
    ap.add_argument("--stage", choices=[STAGE_LEGACY_COPY, STAGE_FINAL],
                    default=DEFAULT_STAGE,
                    help=f"validation stage (default: {DEFAULT_STAGE}) - each stage "
                         "requires its own alembic head")
    ap.add_argument("--expect-total-rows", type=int, default=44)
    ap.add_argument("--request-types", metavar="PATH",
                    help="must match migrate_legacy.py: the JSON object of "
                         "legacy request id -> 'service'|'supply' decisions used "
                         "for rows the legacy evidence cannot classify")
    ap.add_argument("--quote-pending-status", choices=["submitted", "draft", "under_review"],
                    help="must match the value given to migrate_legacy.py if any "
                         "legacy quotes.status='pending' rows exist")
    ap.add_argument("--accept-catalogue-regrouping", action="store_true",
                    help="must match migrate_legacy.py: legacy category_group "
                         "values were replaced by the seeded taxonomy")
    ap.add_argument("--adopt-catalogue-ids", action="store_true",
                    help="must match migrate_legacy.py: the legacy catalogue "
                         "ids were written onto the seeded rows, so every "
                         "legacy id must now appear in the target")
    args = ap.parse_args(argv)
    quote_map = _quote_status_map(args.quote_pending_status)
    args.expected_head = resolve_expected_head(args.stage)
    try:
        request_decisions = (load_request_type_map(args.request_types)
                             if args.request_types else {})
    except MigrationError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1

    # Read-only: a production target is allowed (post-cutover checks matter) but
    # never silent. No write confirmation is needed because nothing is written.
    guard_target(args.target_url, write=False)

    c = Checker()
    legacy = psycopg2.connect(args.legacy_url)
    legacy.set_session(readonly=True)
    target = psycopg2.connect(args.target_url)
    target.set_session(readonly=True)

    try:
        # 0. request-type decisions ---------------------------------------
        # The legacy schema has no request_type column. Re-run the copier's own
        # classification so a request the copier had to infer is checked too,
        # and an ambiguous row fails validation instead of passing silently.
        request_rows = [
            {"id": r[0], "service_type": r[1]}
            for r in _all(legacy, "SELECT id, service_type FROM service_requests")
        ]
        roles_by_request: dict = {}
        for request_id, role in _all(
                legacy,
                "SELECT q.request_id, u.role::text FROM quotes q "
                "JOIN users u ON u.id = q.provider_id"):
            roles_by_request.setdefault(str(request_id), []).append(role)
        (request_types, _inferred, ambiguous, _disagreements,
         unknown) = request_type_plan(
            request_rows, roles_by_request, request_decisions)
        for request_id, service_type, why in ambiguous:
            c.fail("request types decided",
                   f"request {request_id} (service_type={service_type!r}) is "
                   f"ambiguous: {why}. Decide it with --request-types")
        for request_id, value in unknown:
            c.fail("request types decided",
                   f"--request-types names {request_id}, which is not a legacy "
                   f"request ({value!r})")
        if not ambiguous and not unknown:
            c.ok("request types decided", f"{len(request_types)} request(s)")

        # 1. counts -------------------------------------------------------
        total_src = total_dst = 0
        for table in KEY_FIELDS:
            n_src = _scalar(legacy, f'SELECT count(*) FROM "{table}"')
            if table == "service_categories":
                # Merged by name into the seeded catalogue: preservation means
                # every legacy NAME exists, not that counts are equal.
                legacy_names = {r[0] for r in _all(legacy, "SELECT name FROM service_categories")}
                dst_names = {r[0] for r in _all(target, "SELECT name FROM service_categories")}
                missing = sorted(legacy_names - dst_names)
                total_src += n_src
                total_dst += n_src
                if not missing:
                    c.ok(f"count {table}", f"all {n_src} legacy names present in catalogue")
                else:
                    c.fail(f"count {table}", f"missing names: {missing[:5]}")
                continue
            n_dst = _scalar(target, f'SELECT count(*) FROM "{table}"')
            total_src += n_src
            total_dst += n_dst
            if n_src == n_dst:
                c.ok(f"count {table}", f"{n_dst} rows")
            else:
                c.fail(f"count {table}", f"legacy {n_src} != target {n_dst}")

        if total_dst == args.expect_total_rows:
            c.ok("total rows preserved", str(total_dst))
        else:
            c.fail("total rows preserved",
                   f"expected {args.expect_total_rows}, found {total_dst}")
        if total_src != total_dst:
            c.fail("totals equal", f"legacy {total_src} vs target {total_dst}")
        else:
            c.ok("totals equal", f"{total_src} -> {total_dst}")

        # 2. identity + key fields ---------------------------------------
        for table in KEY_FIELDS:
            if table == "service_categories":
                missing = _scalar(
                    legacy,
                    "SELECT count(*) FROM service_categories l WHERE NOT EXISTS "
                    "(SELECT 1 FROM service_categories t WHERE t.name = l.name)")
                (c.ok if missing == 0 else c.fail)(
                    "names preserved service_categories",
                    "" if missing == 0 else f"{missing} legacy names missing")
                continue
            # ids must be the identical set: compare a digest of the sorted ids
            src_ids = _scalar(legacy,
                              f"SELECT coalesce(md5(string_agg(id::text, ',' ORDER BY id::text)),'') "
                              f'FROM "{table}"')
            dst_ids = _scalar(target,
                              f"SELECT coalesce(md5(string_agg(id::text, ',' ORDER BY id::text)),'') "
                              f'FROM "{table}"')
            if src_ids == dst_ids:
                c.ok(f"ids preserved {table}")
            else:
                c.fail(f"ids preserved {table}", "id sets differ")

        # field-level equality for the columns that matter most
        spot_checks = [
            ("users email", "users", "email", "email"),
            ("quotes amount", "quotes", "amount", "amount"),
            ("documents file_url", "documents", "file_url", "file_url"),
            ("reviews rating", "reviews", "rating", "rating"),
        ]
        for label, table, tcol, lcol in spot_checks:
            src = _scalar(legacy,
                          f'SELECT coalesce(md5(string_agg({lcol}::text, \'|\' ORDER BY id)), \'\') '
                          f'FROM "{table}"')
            dst = _scalar(target,
                          f'SELECT coalesce(md5(string_agg({tcol}::text, \'|\' ORDER BY id)), \'\') '
                          f'FROM "{table}"')
            (c.ok if src == dst else c.fail)(
                f"values preserved {label}", "" if src == dst else "digest mismatch")

        # 2b. full row fidelity: every mapped column of every row ----------
        _check_full_fidelity(c, legacy, target, quote_map,
                             args.accept_catalogue_regrouping,
                             args.adopt_catalogue_ids, request_types)

        # service_categories is merged into the seeded catalogue, so compare the
        # legacy pairs only (the target legitimately holds more rows).
        src_pairs = set(_all(legacy, "SELECT name, category_group FROM service_categories"))
        dst_pairs = set(_all(target, "SELECT name, category_group FROM service_categories"))
        shared = {p for p in dst_pairs if p[0] in {n for n, _ in src_pairs}}
        differing = src_pairs - shared
        if args.accept_catalogue_regrouping:
            missing_names = {n for n, _ in src_pairs} - {p[0] for p in shared}
            (c.ok if not missing_names else c.fail)(
                "values preserved service_categories",
                f"{len(differing)} regrouped by explicit opt-in; "
                f"{len(missing_names)} name(s) missing")
        else:
            (c.ok if not differing else c.fail)(
                "values preserved service_categories",
                "" if not differing else f"{len(differing)} legacy values differ "
                "(re-run the copier without --accept-catalogue-regrouping to see them)")

        # 3. FK integrity -------------------------------------------------
        for table, column, ref in EXPECTED_FKS:
            orphans = _scalar(
                target,
                f'SELECT count(*) FROM "{table}" c LEFT JOIN "{ref}" r '
                f'ON c."{column}" = r.id WHERE c."{column}" IS NOT NULL AND r.id IS NULL')
            (c.ok if orphans == 0 else c.fail)(
                f"no orphans {table}.{column} -> {ref}", f"{orphans} orphan rows")

        present = {
            (r[0], r[1], r[2])
            for r in _all(target,
                          "SELECT c.conrelid::regclass::text, a.attname, "
                          "c.confrelid::regclass::text FROM pg_constraint c "
                          "JOIN unnest(c.conkey) k(attnum) ON true "
                          "JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum "
                          "WHERE c.contype='f' AND c.connamespace='public'::regnamespace")
        }
        for table, column, ref in EXPECTED_FKS:
            if (table, column, ref) in present:
                c.ok(f"fk exists {table}.{column} -> {ref}")
            else:
                c.fail(f"fk exists {table}.{column} -> {ref}", "missing")

        # 4. enum domains -------------------------------------------------
        for (table, column), allowed in TARGET_ENUMS.items():
            bad = _all(target,
                       f'SELECT DISTINCT "{column}"::text FROM "{table}"')
            unknown = sorted({r[0] for r in bad} - allowed)
            (c.ok if not unknown else c.fail)(
                f"enum values valid {table}.{column}",
                "" if not unknown else f"unknown: {unknown}")

        # 4b. 2A/2B identity backfill (final stage only) -------------------
        if args.stage == STAGE_FINAL:
            _check_identity_backfill(c, target)
            _check_verification_backfill(c, legacy, target)
            _check_identity_verification_documents(c, target)

            # Final-stage FKs (identity tables are absent at legacy-copy).
            for table, column, ref, ref_column, _del in EXPECTED_FKS_FINAL:
                orphans = _scalar(
                    target,
                    f'SELECT count(*) FROM "{table}" c LEFT JOIN "{ref}" r '
                    f'ON c."{column}" = r."{ref_column}" '
                    f'WHERE c."{column}" IS NOT NULL AND r."{ref_column}" IS NULL')
                (c.ok if orphans == 0 else c.fail)(
                    f"no orphans {table}.{column} -> {ref}", f"{orphans} orphan rows")

            actual_fks = [
                (
                    r[0], r[1], tuple(r[4]), r[2], tuple(r[5]), r[3]
                )
                for r in _all(
                    target,
                    "SELECT c.oid, c.conrelid::regclass::text, "
                    "c.confrelid::regclass::text, c.confdeltype::text, "
                    "array_agg(a.attname ORDER BY k.ord), "
                    "array_agg(ra.attname ORDER BY rk.ord) "
                    "FROM pg_constraint c "
                    "JOIN unnest(c.conkey) WITH ORDINALITY "
                    "  AS k(attnum, ord) ON true "
                    "JOIN pg_attribute a "
                    "  ON a.attrelid = c.conrelid "
                    " AND a.attnum = k.attnum "
                    "JOIN unnest(c.confkey) WITH ORDINALITY "
                    "  AS rk(attnum, ord) ON rk.ord = k.ord "
                    "JOIN pg_attribute ra "
                    "  ON ra.attrelid = c.confrelid "
                    " AND ra.attnum = rk.attnum "
                    "WHERE c.contype = 'f' "
                    "AND c.connamespace = 'public'::regnamespace "
                    "GROUP BY c.oid, c.conrelid, c.confrelid, "
                    "c.confdeltype",
                )
            ]
            fk_issues = _fk_delete_action_issues(EXPECTED_FKS_FINAL, actual_fks)
            if fk_issues:
                for issue in fk_issues:
                    c.fail("foreign key", issue)
            else:
                c.ok(
                    "foreign keys (identity)",
                    f"{len(EXPECTED_FKS_FINAL)} checked with delete actions",
                )

            # Final-stage indexes (identity tables are absent at legacy-copy).
            idx = {r[0] for r in _all(target,
                                      "SELECT indexname FROM pg_indexes WHERE schemaname='public'")}
            for name in EXPECTED_INDEXES_FINAL:
                (c.ok if name in idx else c.fail)(
                    f"index {name}", "" if name in idx else "missing")

            _check_index_definitions(c, target)
            _check_sequences(c, target)

        # 5. indexes ------------------------------------------------------
        idx = {r[0] for r in _all(target,
                                  "SELECT indexname FROM pg_indexes WHERE schemaname='public'")}
        for name in EXPECTED_INDEXES:
            (c.ok if name in idx else c.fail)(
                f"index {name}", "" if name in idx else "missing")

        # 6. alembic bookkeeping -----------------------------------------
        version = _scalar(target, "SELECT version_num FROM alembic_version")
        if version == args.expected_head:
            c.ok(f"alembic head ({args.stage})", version)
        else:
            c.fail(
                f"alembic head ({args.stage})",
                head_mismatch_message(args.stage, version),
            )

        print()
        if c.failures:
            print(f"RESULT: FAILED ({c.failures} checks)")
            return 1
        print("RESULT: PASSED (all checks)")
        return 0
    finally:
        legacy.close()
        target.close()


def _all(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


if __name__ == "__main__":
    sys.exit(main())
