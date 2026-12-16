# Migration rehearsal readiness assessment (read-only)

**Scope:** readiness for rehearsing the legacy production database migration
against an isolated scratch PostgreSQL database. This document is an audit and
plan only. No database, bucket, or service was contacted, no migration was
executed, and no source file was modified to produce it.

**Git HEAD:** `9b008d27ba7c0c49db26606b1a90d28420160455`
**Workspace status:** 37 uncommitted/untracked entries (unchanged; see §7/§8).

---

## 1. Executive readiness verdict

**READY WITH BLOCKERS.**

The migration chain, copy tooling, validators, guards, and backfill logic are in
place and internally consistent, and the offline safety tests pass. The rehearsal
itself cannot be declared fully safe to execute until the unresolved
prerequisites in §7 are closed (real dump format, document-storage object
inventory, PostgreSQL version confirmation, and scratch-environment
provisioning). None of those can be verified from the repository alone, so they
are documented as blockers rather than assumed.

---

## 2. Verified migration sequence and revision IDs

Verified from `alembic/versions/*.py` (revision/down_revision fields) and
`ops/POSTGRES_MIGRATION_RUNBOOK.md`:

| Step | Action | Revision / artifact |
| --- | --- | --- |
| 1 | Create empty scratch legacy DB; restore dump | `ops/legacy_migration/legacy_schema.sql` (nine tables) |
| 2 | Create empty scratch target DB | `createdb nhaav_new` |
| 3 | Build target **only** to copy revision | `alembic upgrade f2b3c4d5e6a7` |
| 4 | Confirm position | `alembic current` → `f2b3c4d5e6a7` |
| 5 | Dry run of copy (reads/writes nothing) | `migrate_legacy.py --dry-run` |
| 6 | Real copy (single transaction) | `migrate_legacy.py` (flags per §4/§7) |
| 7 | Legacy-copy validation | `validate_migration.py` (default `--stage legacy-copy`, requires head `f2b3c4d5e6a7`) |
| 8 | Complete chain so 2A/2B backfills see real rows | `alembic upgrade head` |
| 9 | Confirm position | `alembic current` → `b7c1d2e3f4a5` |
| 10 | Final validation (adds 2A + 2B checks) | `validate_migration.py --stage final` (requires head `b7c1d2e3f4a5`) |

Revision chain (verified by `down_revision`):

```
... -> f1a2b3c4d5e6 -> f2b3c4d5e6a7 (copy revision; align PG schema with models)
                      -> e7f8a9b0c1d2 (2A company identities + backfill_deterministic_identities)
                      -> a8b9c0d1e2f3 (2B identity verification + backfill_legacy_profile_verification)
                      -> b7c1d2e3f4a5 (open listing payment; partial unique index)  [HEAD]
```

- `f2b3c4d5e6a7` `down_revision = f1a2b3c4d5e6` (`alembic/versions/f2b3c4d5e6a7_align_pg_schema_with_models.py`).
- `e7f8a9b0c1d2` `down_revision = f2b3c4d5e6a7` (`alembic/versions/e7f8a9b0c1d2_company_identities.py`).
- `a8b9c0d1e2f3` `down_revision = e7f8a9b0c1d2` (`alembic/versions/a8b9c0d1e2f3_identity_verification.py`).
- `b7c1d2e3f4a5` revises `a8b9c0d1e2f3`, so the head is now `b7c1d2e3f4a5` (the open-listing-payment revision).

**2A/2B ordering (verified):** Both backfills run inside `upgrade()` of their
revisions and read `profiles`/`users`:
- `e7f8a9b0c1d2.upgrade()` calls `backfill_deterministic_identities(op.get_bind())`,
  which reads `profiles` JOIN `users` and inserts `company_identities`.
- `a8b9c0d1e2f3.upgrade()` calls `backfill_legacy_profile_verification(op.get_bind())`,
  which reads `company_identities` JOIN `profiles` LEFT JOIN `users`.

Therefore the copy must complete **before** `alembic upgrade head`. If `upgrade
head` runs on an empty target, both backfills satisfy themselves with zero rows
and never run again (they are migration steps, not startup hooks), leaving
`company_identities` and `identity_verifications` empty permanently. This is
verified by the migration source and is the central ordering constraint.

**Stage heads (verified from `validate_migration.py`):**
- `STAGE_HEADS["legacy-copy"] = "f2b3c4d5e6a7"` (default stage).
- `STAGE_HEADS["final"] = "b7c1d2e3f4a5"`.

---

## 3. Rehearsal prerequisites

### PostgreSQL
- Version: runbook states PostgreSQL 13+ (rehearsed on 16). **Verified as a
  documented requirement only; the installed version is not verified here.**
- Extensions: none explicitly required beyond core PostgreSQL. The chain uses
  native enums, UUID, JSON/JSONB, partial indexes, and `pg_constraint` introspection;
  all are core. **Assumption:** standard PostgreSQL build.
- Scratch databases: two empty databases (`nhaav_legacy`, `nhaav_new`), plus a
  separate restore target for the dump.

### Python / dependencies
- Python 3.13 (observed in this workspace; the runbook does not pin a version).
  **Verified fact:** tests ran on Python 3.13.
- Dependencies: `psycopg2`/`psycopg2-binary`, `sqlalchemy>=2.0.23`, `alembic>=1.12.1`
  (from `requirements.txt`). `migrate_legacy.py` and `validate_migration.py` import
  `psycopg2`, `psycopg2.extras`, `sqlalchemy.engine.make_url`.

### Environment variables (names only; no values printed)
- `ENVIRONMENT` — must be exactly `development` for a loopback rehearsal target
  to be classified as safe (fail-closed; unset/empty/unrecognized → production).
- `LEGACY_URL`, `TARGET_URL` — plain `postgresql://` DSNs (not
  `postgresql+psycopg2://`), passed to `psycopg2`.
- `DATABASE_URL` — target DB for `alembic` (SQLAlchemy dialect prefix accepted
  by Alembic/SQLAlchemy; the copy scripts themselves want plain DSNs).
- `MIGRATION_ALLOW_PRODUCTION` and `--confirm-production-target <dbname>` —
  both required only if a write to a production-classified target is truly intended.
- `TEST_POSTGRES_URL` — only for `tests/test_migrations_postgres.py`.

### Source database
- Read-only access; `legacy.set_session(readonly=True)` is set in both scripts.
- Must be a restored copy of production, never production itself.
- Must contain the nine legacy tables with their enums/FKs (see
  `ops/legacy_migration/legacy_schema.sql`).

### Scratch target database
- Empty database built with Alembic to `f2b3c4d5e6a7` (not head) before copy.
- Must be isolated from production (host/db name, and `ENVIRONMENT=development`
  for loopback).

### Permissions
- Source: read-only SELECT on all nine tables and their enums.
- Target: DDL (create tables/indexes/constraints) for Alembic, DML (insert/update)
  for the copy, and read on `information_schema`/`pg_constraint`/`pg_indexes`/
  `alembic_version` for validation.
- No production write permission should be available to the rehearsal role.

### Command-line arguments (verified from `argparse` in both scripts)
- `migrate_legacy.py`: `--legacy-url` (required), `--target-url` (required),
  `--dry-run`, `--confirm-production-target DATABASE`,
  `--allow-existing`, `--quote-pending-status {submitted,draft,under_review}`,
  `--accept-catalogue-regrouping`, `--adopt-catalogue-ids`.
- `validate_migration.py`: `--legacy-url`, `--target-url`, `--stage {legacy-copy,final}`,
  `--expect-total-rows` (default 44), `--quote-pending-status`,
  `--accept-catalogue-regrouping`.

### Production-target safeguards (verified in `migrate_legacy.production_reasons` /
`guard_target`)
- `environment_name()` returns `"development"` only for the exact value
  `"development"`; everything else (including unset, empty, unrecognized) →
  `"production"`.
- Supabase host heuristic: `"supabase" in host` → production regardless of
  `ENVIRONMENT`.
- Loopback hostnames (`LOOPBACK_HOSTS`) are **not** a safe exemption; kept only
  for reference.
- Write to a production-classified target requires **both**
  `MIGRATION_ALLOW_PRODUCTION=1` and `--confirm-production-target <dbname>` with
  an exact name match; otherwise `MigrationError` is raised and nothing is written.
- `--dry-run` writes nothing and is allowed with a warning.
- `validate_migration.py` is read-only: it warns instead of refusing.

### Backup and rollback
- Stage 0: `pg_dump --format=custom --no-owner --no-privileges` of production
  into a dated `.dump`; restore into scratch and confirm before proceeding.
- Rollback is a configuration change: point `DATABASE_URL` back to the old DB;
  do not run `alembic downgrade` on the new DB (runbook §8).
- Old DB stays running read-only for at least one week.

---

## 4. Data-integrity coverage matrix

Legend: **C** covered, **P** partially covered, **M** missing.

| Check | Status | Where verified |
| --- | --- | --- |
| Nine legacy tables present | C | `SPECS` (9 entries) in `migrate_legacy.py`; `KEY_FIELDS` in `validate_migration.py` |
| Expected row counts per table (44 total) | C | `validate_migration.py` main loop; `EXPECTED_COUNTS` (users 7, profiles 3, documents 4, jobs 2, notifications 1, quotes 3, reviews 1, service_categories 19, service_requests 4) |
| Primary-key identity (same id sets) | C | md5 digest comparison of sorted ids per table in validator |
| Foreign keys (no orphans) | C | `EXPECTED_FKS` (14 entries) orphan checks |
| Expected FK constraints present | C | `present` set from `pg_constraint` |
| Enum compatibility / transformations | C | `ENUM_MAPS` in copier; `TARGET_ENUMS` in validator; unmapped value = hard error |
| Timestamps preserved | C | full row fidelity compares every mapped column including timestamps |
| Nullable fields | C | full row fidelity + `_check_full_fidelity` |
| User roles | C | copied verbatim via enum map; spot-checked |
| Password hashes | C | copied verbatim (`password_hash` in `users` spec); not in spot-check list but covered by full fidelity |
| Profile ownership | C | `profiles.user_id` in `KEY_FIELDS` spot check + full fidelity |
| Quote relationships | C | full fidelity + FK checks (request_id, provider_id) |
| Job relationships | C | full fidelity + FK checks (request_id, provider_id, quote_id) |
| Review relationships | C | full fidelity + FK checks (job_id, reviewer_id, reviewed_user_id) |
| Notification relationships | C | full fidelity + FK checks (user_id) |
| 2A CompanyIdentity backfill | C | `_check_identity_backfill` (final stage): one identity per vendor profile; type matches role |
| 2B IdentityVerification backfill | C | `_check_verification_backfill` + `_verification_backfill_issues` + `classify_verification_backfill` |
| Sequence values | C | No sequence/identity columns exist in this schema (all PKs are UUIDs); `_sequence_issues` documents this and fails if any are found. |
| Indexes | P | `EXPECTED_INDEXES` (11 names) checked in final stage, but the list is hand-maintained and may not cover all model indexes |
| Final Alembic revision | C | `alembic_version.version_num` vs `args.expected_head` |
| Full row fidelity (every mapped column) | C | `_check_full_fidelity` |
| Catalogue regrouping divergence | C | `_merge_divergences`, `--accept-catalogue-regrouping` |
| Catalogue id conflicts | C | `_catalogue_id_conflicts`, `--adopt-catalogue-ids` |
| Quote pending-status resolution | C | `_quote_status_map`, `--quote-pending-status` |
| Unmapped enum value → hard error | C | `_resolve` appends problem; run aborts before write |
| Empty/unexpected target table → refuse | C | `allow_existing` guard |
| Non-empty target merge safety | C | `ON CONFLICT (id) DO NOTHING` only with `--allow-existing` |

**Missing / gaps identified (not invented counts):**
- No check that `company_identities` rows created by 2A are the *only* rows and that
  self-service identities are absent (rehearsal starts empty, so acceptable).
- `identity_verification_documents` is now checked in the final stage: table
  existence, FKs, orphan/duplicate links, and an initial row count of 0
  (the legacy backfill never populates it).
- `EXPECTED_INDEXES` is a fixed list of 11; indexes added by later migrations
  beyond that list are not enumerated. **Unknown whether the list is exhaustive.**
- No check of `profile_metadata` rejection-reason propagation beyond the backfill
  validator (covered for 2B only).
- No check of `organizations`, `ports`, `services`, `supply_listings` etc.
  (out of scope — not in the nine legacy tables).
- No automated check that the copy transaction actually rolled back on failure
  (by design: single transaction + `target.rollback()` on exception).
- No check of storage object existence (see §5).

---

## 5. Storage migration status and unresolved questions

**Verified facts (from code):**
- `documents.file_url` is copied verbatim by `migrate_legacy.py` (`"file_url": _src("file_url")`).
- `storage_service.read_stored(reference)` accepts exactly two forms:
  1. A relative storage key passing `is_safe_storage_key` (no `:`, no leading `/`,
     no backslashes, no empty/`.`/`..` segments, segments matching
     `^[A-Za-z0-9._-]+$`), read via the configured backend (local or S3).
  2. A local filesystem path that exists on the server (`os.path.isfile`).
  Anything else (including `https://…` URLs) raises `StorageError` → `404 Stored file not found`.
- Backend config: `STORAGE_BACKEND` (`local`/`s3`), `S3_BUCKET`, `S3_ENDPOINT_URL`,
  `S3_PREFIX`, `UPLOAD_DIR` (`app/config.py`). Production requires `s3`.
- Legacy fixture uses `file_url = f"documents/user{i}.pdf"` (relative key form)
  in `make_legacy_fixture.py`, so fixture documents are readable. Production
  format is **not** established by the fixture.
- `ops/supabase_storage_inspection.sql` provides a read-only bucket/object-count
  inspection (no object names/paths).

**Unresolved (cannot be verified without DB/bucket access):**
- Whether production `documents.file_url` values are relative keys, absolute
  paths, or full URLs (including Supabase public/S3 form).
- Which bucket/prefix the values belong to.
- Whether every referenced object exists in the destination bucket.
- Whether private/public bucket settings or signed URLs affect access.
- Whether legacy filesystem paths (if any) survive the container redeploy.

**Conclusion:** Storage migration is **unverified**; the SQL copy preserves rows
but not file accessibility. This is a blocker for declaring cutover readiness.

---

## 6. Safety and rollback assessment

**Verified:**
- Source sessions are read-only in both scripts (`legacy.set_session(readonly=True)`).
- Target sessions: `autocommit=False` in copier; `rollback()` on any exception or
  problem; `commit()` only after all inserts succeed.
- Production-target guard refuses writes before any connection is opened, unless
  both safeguards are satisfied.
- `--dry-run` writes nothing.
- `validate_migration.py` is read-only and only warns on a production target.
- No script silently drops/truncates/unmapped values: unmapped enum → abort;
  non-empty target without `--allow-existing` → abort; catalogue divergence →
  abort unless acknowledged; catalogue id conflict → abort unless adopted.
- Messages name only host and database, never URLs/passwords (`describe_target`).
- Rollback procedure documented in runbook §8 (config change; old DB untouched).

**Ambiguous / to note:**
- `--allow-existing` permits merging into a non-empty target; must be restricted
  to rehearsal DBs (documented).
- `--accept-catalogue-regrouping` replaces legacy `category_group` values with
  seeded ones; a deliberate, acknowledged choice, printed as
  `ACCEPTED DIVERGENCE`.
- `--adopt-catalogue-ids` re-points seeded rows at legacy UUIDs; safe only
  because nothing references `service_categories.id` (verified by code comment).
- Downgrades of `e7f8a9b0c1d2`/`a8b9c0d1e2f3` are destructive for data
  (documented in migration docstrings).

---

## 7. Blockers that must be resolved before rehearsal

1. **Real dump inspection** — restore the production dump into an isolated
   scratch DB and run the §10.1 SQL to establish `file_url` format; verify enum
   labels, FKs, row counts, and columns added since the December dump.
2. **Storage object inventory** — compare DB `file_url` key set against the
   destination bucket; record missing/mismatched objects. Requires bucket
   access (Supabase dashboard / S3 credentials). No connection made in this audit.
3. **PostgreSQL version confirmation** — confirm target is 13+ (runbook) and
   that required extensions are available.
4. **Scratch environment provisioning** — two isolated databases and a role with
   the permissions in §3; `ENVIRONMENT=development` set; production credentials
   not present in the rehearsal shell.
5. **Decisions §7 of runbook** — quote pending status, catalogue regrouping,
   catalogue id adoption, document-storage plan, enrichment of sparse profile
   columns, admin username strategy, cutover window/backup retention.
6. **Re-run tests on the final dump** — `pytest tests/test_migrations_postgres.py
   tests/test_migrations.py` with `TEST_POSTGRES_URL` set; re-record table counts
   (expected now 36 tables incl. `alembic_version`, head `b7c1d2e3f4a5`).

---

## 8. Numbered, ordered rehearsal plan

1. Obtain and verify a production `pg_dump` (custom format) — do not connect to
   production from this workspace.
2. Restore into `nhaav_legacy` scratch DB; run `legacy_schema.sql` only if
   building from schema instead of a dump; confirm nine tables + 44 rows.
3. Create empty `nhaav_new`; set `ENVIRONMENT=development`.
4. `export DATABASE_URL=...; python -m alembic upgrade f2b3c4d5e6a7`;
   `python -m alembic current` (expect `f2b3c4d5e6a7`).
5. Dry run: `python ops/legacy_migration/migrate_legacy.py --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL" --dry-run`.
6. Real copy with confirmed flags
   (`--accept-catalogue-regrouping`, `--adopt-catalogue-ids`,
   `--quote-pending-status` as decided).
7. `validate_migration.py --stage legacy-copy` (expect `RESULT: PASSED`).
8. `python -m alembic upgrade head`; `alembic current` (expect `b7c1d2e3f4a5`).
9. Run 2A/2B verification SQL and `validate_migration.py --stage final`.
10. Storage checks per runbook §10 (format, bucket, object existence, app reads).
11. Application smoke tests on staging (sign in, profile, request, quote, document
    download as owner and admin; access control unchanged).
12. Record results; only then consider cutover.

---

## 9. Explicit confirmation of what has NOT been executed

- No database connection (production, scratch, or Supabase) was made.
- No migration, backfill, seed, or Alembic command was executed.
- No Supabase Storage object was listed, read, or modified.
- No environment variables were changed.
- No source file, migration, model, test, or script was modified.
- No Git stage/commit/stash/reset/checkout/restore was performed.
- The only file created by this task is
  `nhaav-backend/ops/MIGRATION_REHEARSAL_READINESS.md`.

---

## 10. Files inspected

- `nhaav-backend/ops/legacy_migration/migrate_legacy.py`
- `nhaav-backend/ops/legacy_migration/validate_migration.py`
- `nhaav-backend/ops/legacy_migration/legacy_schema.sql`
- `nhaav-backend/ops/legacy_migration/make_legacy_fixture.py`
- `nhaav-backend/ops/POSTGRES_MIGRATION_RUNBOOK.md`
- `nhaav-backend/ops/supabase_storage_inspection.sql`
- `nhaav-backend/alembic/versions/f2b3c4d5e6a7_align_pg_schema_with_models.py`
- `nhaav-backend/alembic/versions/e7f8a9b0c1d2_company_identities.py`
- `nhaav-backend/alembic/versions/a8b9c0d1e2f3_identity_verification.py`
- `nhaav-backend/app/services/storage_service.py`
- `nhaav-backend/app/config.py`
- `nhaav-backend/requirements.txt`

## 11. Verification performed

- Offline safety tests: `pytest tests/test_legacy_migration_safety.py` → 38 passed
  (from prior correction work; not re-run in this audit).
- No DB/bucket access; no migration execution.

**Git HEAD:** `9b008d27ba7c0c49db26606b1a90d28420160455`
**Working tree:** 37 uncommitted/untracked entries (unchanged).
