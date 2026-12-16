# PostgreSQL migration runbook — legacy schema → Alembic head

Operational procedure for moving Nhaav from the legacy production database
(nine tables, no `alembic_version`) to the current model schema.

**Nothing in this runbook has been executed against production.** Every step was
rehearsed against disposable local PostgreSQL 16 databases.

Two revisions matter, and the order between them is not optional:

| Revision | What it is |
| --- | --- |
| `f2b3c4d5e6a7` | Schema/model alignment for PostgreSQL. The legacy rows are copied **at this revision**. |
| `a8b9c0d1e2f3` | 2B identity verification (runs a backfill). |
| `b7c1d2e3f4a5` | Current head. Adds one open listing payment per listing (data cleanup + index). |

**This sequence is for the legacy database only.** A database that is already
managed by Alembic takes the ordinary path, exactly as any release does:

```bash
python -m alembic upgrade head      # one step to b7c1d2e3f4a5
python -m alembic current           # expect b7c1d2e3f4a5
```

The legacy path is different because two revisions carry data backfills that
must see the copied rows:

```bash
python -m alembic upgrade f2b3c4d5e6a7   # 1. schema only, rows absent
migrate_legacy.py                        # 2. copy
validate_migration.py                    # 3. legacy-copy stage
python -m alembic upgrade head           # 4. 2A/2B backfills now see the rows
validate_migration.py --stage final      # 5. final stage
```

---

## 1. Why a rebuild instead of `alembic stamp`

The production database matches no revision in the migration chain:

| Fact | Consequence |
| --- | --- |
| No `alembic_version` table | Alembic has no position to continue from |
| 9 live tables, 44 rows | 26 of the 35 model tables do not exist |
| `documents` has `ocr_extracted` + `status` | Column names differ from the models |
| Legacy `quotestatus` includes `pending` | No target enum member exists for it |

Stamping a revision onto that schema would make Alembic believe columns, enums
and indexes exist that do not. Later migrations would then fail or, worse,
succeed partially. The chain is therefore repaired to build correctly from
empty, and the 44 rows are copied across explicitly.

---

## 2. What was changed in the repository

### Migration chain (repaired in place)

The chain was written for SQLite and had never run on PostgreSQL. Fixes:

* `3241ce641a7d` — creates `users` before tables that reference it; the
  `quotes ↔ service_requests` circular FK is inline on SQLite and a deferred
  `create_foreign_key` on PostgreSQL; downgrade breaks the cycle first and drops
  the enum types it created.
* `38ddbd5d268f`, `3f3cfac91e8a` — `NUMERIC → UUID` casts are SQLite-only.
* `9c1d2e3f4a5b` — creates `requesttype` / `supplylistingstatus` explicitly
  before `ADD COLUMN` (PostgreSQL does not create a type from a column
  default); downgrade drops both types.
* `a1b2c3d4e5f6` — creates `servicelistingstatus`; uses `is_active = true`
  instead of `= 1`; downgrade drops the type.
* `c3d4e5f6a7b8`, `b8c9d0e1f2a3`, `b5a6c7d8e9f4` — enum member additions use
  `ALTER TYPE … ADD VALUE IF NOT EXISTS` on PostgreSQL (a downgrade cannot remove
  an enum member, so those downgrades are no-ops there).
* `d0e1f2a3b4c5` — boolean comparison fixed; `interval` arithmetic on
  PostgreSQL vs `datetime()` on SQLite.

### New revision `f2b3c4d5e6a7` (PostgreSQL only)

A single alignment revision brings the migrated schema to model parity: FK
`ON DELETE` rules, index renames and additions, `NOT NULL` tightening with an
explicit NULL backfill, `users.username` uniqueness, and `refresh_sessions`
timestamp types. It is guarded by dialect, so SQLite behaviour is unchanged.
`alembic check` on a freshly built PostgreSQL database reports
**"No new upgrade operations detected."**

### Revisions after it — and why they must run AFTER the copy

`e7f8a9b0c1d2` (2A, company identities) and `a8b9c0d1e2f3` (2B, identity
verification) each run a **data backfill inside `upgrade()`**:

* 2A's `backfill_deterministic_identities` creates one `company_identities` row
  per vendor profile, using `users.role` to decide the identity type;
* 2B's `backfill_legacy_profile_verification` attributes each profile-level
  verdict to the one identity that `users.role` can establish.

Both read `profiles` and `users`. Running `alembic upgrade head` on an **empty**
target therefore satisfies them with zero rows and does it permanently: the
backfills are migration steps, not startup hooks, so they never run again once
the revision is stamped. The result would be a database with 7 users, 3
profiles and **no identities at all**, and the identity/verification features
would be empty in production.

Hence the sequence in §5: build only up to `f2b3c4d5e6a7`, copy the legacy rows,
validate them, and *then* upgrade to head so the backfills see real data.

### Tooling under `ops/legacy_migration/`

| File | Purpose |
| --- | --- |
| `legacy_schema.sql` | The nine production tables, for building a rehearsal fixture |
| `make_legacy_fixture.py` | Seeds a scratch database with a 44-row legacy fixture |
| `migrate_legacy.py` | Explicit, column-by-column copy of the 44 rows |
| `validate_migration.py` | Read-only PASS/FAIL validation, in two stages |

`tests/test_migrations_postgres.py` runs the chain against real PostgreSQL
(fresh build, enum handling, FK rules, partial indexes, downgrade round-trip)
and skips unless `TEST_POSTGRES_URL` is set.

---

## 3. Preconditions

* PostgreSQL 13+ (rehearsed on 16).
* A copy of the production dump, restored into a **scratch** database. Never
  work directly against production.
* Object storage (document files) is out of scope for the SQL copy:
  `documents.file_url` values are copied verbatim. **The files themselves need
  their own verification — see §10.**
* **Environment label.** The tooling follows the project's fail-closed
  convention (`app/seed_demo.py`, `app/seed_admin.py`): an unset `ENVIRONMENT`
  counts as `production`. Set it explicitly for a rehearsal:

  ```bash
  export ENVIRONMENT=development
  ```

* **Production-target guard.** `migrate_legacy.py` refuses a target it
  classifies as production *before opening a connection*:
  * a loopback host is NOT proof of a non-production database — a local tunnel
    can front production, so classification follows `ENVIRONMENT` and host
    heuristics instead. A loopback target is safe only when `ENVIRONMENT` is
    exactly `development`; any other value (including unset, empty, or
    unrecognized) is treated as production;
  * otherwise `ENVIRONMENT=production` (or unset) and any `*.supabase.*` host
    are treated as production;
  * **every write** must repeat the target database name with
    `--confirm-target <database name>`. This is required even when
    `ENVIRONMENT=development`: the environment label describes the process, not
    which database the URL names, so it never authorises a write by itself;
  * a production target additionally needs `MIGRATION_ALLOW_PRODUCTION=1` **and**
    `--confirm-production-target <database name>` (the name must match exactly);
  * the target's `alembic_version` is asserted to be `f2b3c4d5e6a7` before any
    row is read; any other revision refuses the run;
  * `--dry-run` writes nothing and is allowed with a warning;
  * `validate_migration.py` is read-only, so it warns instead of refusing;
  * messages name only the host and database — never a URL or a password.

Set the two URLs for the session:

```bash
export LEGACY_URL="postgresql://USER:PASS@HOST:PORT/legacy_copy"
export TARGET_URL="postgresql://USER:PASS@HOST:PORT/nhaav_new"
```

Pass **plain** `postgresql://` DSNs to these scripts: they hand the string to
`psycopg2`, which does not understand SQLAlchemy's `postgresql+psycopg2://`
dialect prefix.

---

## 4. Stage 0 — back up before anything

```bash
pg_dump --format=custom --no-owner --no-privileges \
        --file="nhaav_prod_$(date +%Y%m%dT%H%M%S).dump" "$PROD_URL"
```

Also export the server-side `pg_dump --schema-only` output and keep it with the
release notes: it is the reference for the old shape. Do not proceed until a
restore of this dump into a scratch database succeeds.

---

## 5. Stage 1 — rehearse (always), in this exact order

```bash
# 1. legacy-shaped scratch database from the dump
createdb nhaav_legacy
pg_restore --no-owner --no-privileges -d "$LEGACY_URL" nhaav_prod_YYYYMMDD.dump

# 2. empty target database, built ONLY to the copy revision
createdb nhaav_new
export DATABASE_URL="$TARGET_URL"
python -m alembic upgrade f2b3c4d5e6a7
python -m alembic current          # expect f2b3c4d5e6a7

# 3. dry run of the copy — reads and translates everything, writes nothing
#    The dry run still REFUSES an ambiguous request type: add --request-types
#    when it reports one (see §6.1), then run it again.
python ops/legacy_migration/migrate_legacy.py \
    --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL" --dry-run \
    --request-types "$DECISIONS_JSON"     # omit only if every row is decidable

# 4. the real copy (single transaction; any failure writes nothing)
python ops/legacy_migration/migrate_legacy.py \
    --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL" \
    --confirm-target nhaav_new \
    --request-types "$DECISIONS_JSON"      # must match the dry run (see §6.1)
    # add --accept-catalogue-regrouping only after the decision in §7
    # add --quote-pending-status … if the dry run reported pending quotes
    # add --adopt-catalogue-ids if the dry run reported id conflicts
    # (repeat --confirm-target with the real target database name at cutover)

# 5. validate the COPIED ROWS while still at f2b3c4d5e6a7
python ops/legacy_migration/validate_migration.py \
    --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL" \
    --request-types "$DECISIONS_JSON"     # must match the copier's flags
    # add --accept-catalogue-regrouping only if the copy used it
    # add --adopt-catalogue-ids if the copy used it, so adopted legacy ids are
    # verified rather than assumed
    # --stage defaults to legacy-copy; it requires head f2b3c4d5e6a7

# 6. only now complete the chain, so 2A/2B backfills see the real rows
python -m alembic upgrade head
python -m alembic current          # expect b7c1d2e3f4a5

# 7. verify the 2A identity backfill (see the SQL below)
# 8. verify the 2B verification backfill, then final validation
python ops/legacy_migration/validate_migration.py \
    --legacy-url "$LEGACY_URL" --target-url "$TARGET_URL" \
    --stage final --request-types "$DECISIONS_JSON"   # flags must match the copy
```

Expected final line for both validations: `RESULT: PASSED (all checks)`.

### Step 7 — verify the 2A identity backfill

```sql
-- every vendor profile must own exactly one identity, of its own role
SELECT count(*) FILTER (WHERE ci.id IS NULL)                      AS missing,
       count(*) FILTER (WHERE ci.identity_type::text <> u.role::text) AS wrong_type
FROM profiles p
JOIN users u ON u.id = p.user_id
LEFT JOIN company_identities ci ON ci.profile_id = p.id
WHERE u.role::text IN ('supplier', 'provider');
-- expect missing = 0, wrong_type = 0
```

`validate_migration.py --stage final` performs both checks automatically and
reports `2A identities backfilled` / `2A identity types match user role`.

### Step 8 — verify the 2B verification backfill

```sql
SELECT status, count(*) FROM identity_verifications GROUP BY status;
SELECT count(*) FROM identity_verifications iv
LEFT JOIN company_identities ci ON ci.id = iv.company_identity_id
WHERE ci.id IS NULL;                     -- expect 0 (FK also enforces it)
```

What to expect: an `approved` row only where the profile's
`verification_status = 'verified'` **and** `users.role` equals the identity
type; a `rejected` row only for `rejected`; profile `pending` and
role-mismatched identities stay `not_submitted` (2B never guesses a verdict for
the second identity). Counts that differ from that rule mean the copy ran after
the upgrade instead of before it — see §6.

### Copy refusals (by design, not bugs)

* **Unmapped value** — an enum value with no mapping aborts the run and names
  table/column/value/row count. Known case: legacy `quotestatus = 'pending'`.
  The current model has no `pending` member, so the operator must state the
  meaning with `--quote-pending-status {submitted,draft,under_review}`.
* **Catalogue regrouping** — `service_categories` is seeded by the chain (67
  rows) while production has its own 19, using the older four-group taxonomy
  (`Repairs`, `Inspections`, `Marine Operations`, `Cleaning`). Legacy rows are
  matched by `name`, so the seeded row (and its group) is kept. The copy refuses
  until that replacement is acknowledged, then prints each accepted difference
  as `ACCEPTED DIVERGENCE`.
* **Catalogue id conflict** — a name match whose id differs refuses too, because
  skipping the row would discard the legacy UUID. `--adopt-catalogue-ids`
  re-points the seeded row at the legacy id (safe: nothing references
  `service_categories.id`).

`migrate_legacy.py` also refuses a target whose tables are non-empty unless
`--allow-existing` is passed (rehearsal only), so a half-populated target is
never silently merged.

---

## 6. Why the copy runs at `f2b3c4d5e6a7`, not at head

The backfills in `e7f8a9b0c1d2` / `a8b9c0d1e2f3` are **data migrations**, and
they run once, at the moment their revision is applied.

| Order | Result |
| --- | --- |
| `upgrade head` → copy (the old instruction) | Backfills run on empty tables. 7 users and 3 profiles are copied afterwards, but no `company_identities` or `identity_verifications` rows exist and none will ever be created. Identity features are empty in production. |
| copy at `f2b3c4d5e6a7` → `upgrade head` (this runbook) | Backfills run against the real rows: one identity per vendor profile, per-identity verification attributed only where `users.role` proves the identity. |

If a database has already been copied at the wrong time, the fix is to re-run the
backfill deliberately — not to edit or re-stamp migrations. Treat that as a
separate, reviewed operation.

### 6.1 Confirmed V1 mapping decisions

Nhaav V1 supports both service requests and supply/procurement requests, and it
does **not** track job execution. Two columns have no legacy source, so the
mapping follows these confirmed decisions rather than the model defaults:

* **`service_requests.request_type` is decided per row.** The legacy table has
  no discriminator, and `service_type` is free text (3 of the 4 production
  values are not catalogue names). The copier classifies a row only when the
  legacy evidence agrees: supply wording in `service_type` and/or quotes from
  supplier accounts mean `supply`; quotes only from provider accounts mean
  `service`. Any other row (no quotes and no supply wording, or signals that
  disagree) is printed and **refused**. Record those decisions in a JSON object
  (`{legacy request id: "service"|"supply"}`) and pass it as
  `--request-types <file>` to both scripts. A decision always wins; a
  disagreement with the evidence is printed.
* **`jobs.current_stage` is derived from the legacy status** (the only real
  progress fact): `active` → `Accepted`, `completed` → `Completed`,
  `cancelled` → `Cancelled`. `completion_percentage` stays `0` and `progress`
  stays NULL for every row. V1 has no job progress or completion stages, so no
  percentage, stage or progress event is invented. Timestamps and ids are
  copied verbatim.

Consequence for the UI: the request `request_type` decides which marketplace
lists the request (provider dashboards filter `service`, supplier dashboards and
procurement opportunities filter `supply`). A wrong type hides the request from
the right audience, which is why ambiguous rows are refused.

---

## 7. Stage 2 — cutover

Roughly 10–20 minutes of downtime.

1. Put the API into maintenance mode / scale the web service to zero so no
   writes land during the copy.
2. Take a final `pg_dump` of production (Stage 0) — this is the new rollback
   point.
3. Restore that dump into a fresh scratch database and repeat **Stage 1** end to
   end against it. A rehearsal on the *old* dump proves nothing about rows added
   since. Do not skip this on the day of cutover.
4. Create the new production database and run
   `alembic upgrade f2b3c4d5e6a7` — **not** `head`.
5. Run `migrate_legacy.py` (dry run, then real) with the flags confirmed in the
   rehearsal, then `validate_migration.py` (default `--stage legacy-copy`).
6. Run `alembic upgrade head`, then `validate_migration.py --stage final`.
7. Point `DATABASE_URL` at the new database.
8. Deploy the application. `RUN_MIGRATIONS_ON_START` **stays unset** — schema is
   applied by Alembic explicitly, never at process start.
9. Smoke test: sign in, load a profile, open a request, view a quote, open a
   document link (and see §10 for that last one).
10. Keep the old database running and read-only for at least one week.

### Decisions that must be made before this stage

| # | Decision | Why it cannot be defaulted |
| --- | --- | --- |
| 1 | Legacy `quotestatus = 'pending'` → `submitted` \| `draft` \| `under_review` | No equivalent member exists. Not needed for the December dump (all three quotes are `accepted`), but re-check the final dump. |
| 2 | Accept the seeded catalogue's grouping for the 19 legacy rows, or map them explicitly | Replaces production data. |
| 3 | `--adopt-catalogue-ids` or keep the seeded UUIDs | Changes the ids of 19 production rows. |
| 4 | Approve the copy-at-`f2b3c4d5e6a7` sequence (§6) | Otherwise identity backfills silently produce nothing. |
| 5 | Document-storage plan (§10) | The SQL copy preserves rows, not files or their accessibility. |
| 6 | Enrichment for columns with no legacy source (`profiles.primary_category_id`, brochure/contacts/locations) | Migrated profiles are sparse; marketplace grouping will show them unassigned until enriched. |
| 7 | Admin usernames, or admin login by email | The legacy schema has no `username`; the console asks for one but falls back to email. |
| 8 | Cutover window, backup retention, sign-off on the divergence transcript | Operational. |
| 9 | The `service`/`supply` decision for every legacy request the evidence cannot decide (see §6.1) | The legacy schema has no discriminator and `service_type` is free text. The copier infers only from agreeing evidence and refuses ambiguous rows; supply those decisions as `--request-types <file>`. |
| 10 | Accept the confirmed job mapping: stage derived from legacy status, `completion_percentage = 0`, `progress = NULL` (see §6.1) | V1 does not track job execution. The mapping uses only the stored legacy status and invents no progress. |

---

## 8. Rollback

Rollback is a configuration change, not a schema operation.

1. Set `DATABASE_URL` back to the old database's URL and redeploy.
2. The old database was never migrated or written to, so it is intact.
3. Do **not** run `alembic downgrade` against the new database as part of the
   rollback; it holds post-cutover writes that the old schema cannot represent.
   Leave it in place for analysis.

If data was written to the new database during the window and must be kept,
export the affected tables with `pg_dump --data-only --table=…` and reconcile
them manually. There is no automated reverse migration.

The migration scripts never touch production without an explicit override
(§3), and validation is read-only, so a rollback rehearsal cannot damage either
database.

---

## 9. Verification reference

```bash
export TEST_POSTGRES_URL="postgresql+psycopg2://postgres:PASS@127.0.0.1:5432"
pytest tests/test_migrations_postgres.py tests/test_migrations.py -q
pytest tests/test_legacy_migration_safety.py -q     # offline: stages + guards
```

Rehearsed results on PostgreSQL 16 at the time the chain was repaired:

* fresh `upgrade head` → 33 tables (32 + `alembic_version`), 20 enum types
* `alembic check` → no new upgrade operations
* `downgrade base` → 0 tables, 0 enum types; re-upgrade returns to head
* 44 legacy rows copied and validated: `RESULT: PASSED (all checks)`

Those figures predate revisions `e7f8a9b0c1d2` / `a8b9c0d1e2f3`, which add
three tables (`company_identities`, `identity_verifications`,
`identity_verification_documents`). The authoritative expectation now is the one
encoded in `tests/test_migrations_postgres.py`: **36 tables** including
`alembic_version`, head `b7c1d2e3f4a5`, and the validator's `--stage` head per
phase. Re-run and re-record the numbers before cutover.

Validator stages, at a glance:

| Stage | Required head | When |
| --- | --- | --- |
| `legacy-copy` (default) | `f2b3c4d5e6a7` | Immediately after `migrate_legacy.py`, before `upgrade head` |
| `final` | `b7c1d2e3f4a5` | After `alembic upgrade head`; adds the 2A identity checks and the 2B verification-backfill checks |

A database at the other stage's head fails with a message naming the stage and
what to do next; the expected head is never inferred from the database.

---

## 10. Document storage verification (separate from the SQL copy)

The copy preserves `documents.file_url` **verbatim** and nothing else. Whether
the application can then *read* those files is a separate question, and it has
not been verified.

Why it matters: `storage_service.read_stored` accepts exactly two forms — a
**relative storage key** (`is_safe_storage_key`: no `:`, no leading `/`, no
backslashes, no `.`/`..` segments) or a **local filesystem path** that exists on
the server. Anything else, including `https://…` URLs, raises
`StorageError`, which `GET /documents/{id}/file` turns into `404 Stored file not
found`. So a row can migrate perfectly and still be unreadable.

### 10.1 Establish the format of existing `file_url` values

Against the **restored scratch copy** (never production):

```sql
SELECT CASE
         WHEN file_url ~ '^[a-z]+://'          THEN 'url'
         WHEN file_url LIKE '/%'                THEN 'absolute-path'
         WHEN file_url LIKE '%\%'               THEN 'windows-path'
         ELSE 'relative-key'
       END AS form,
       count(*) AS rows
FROM documents GROUP BY 1 ORDER BY 2 DESC;

SELECT id, left(file_url, 80) AS sample FROM documents ORDER BY created_at LIMIT 10;
```

`left()` keeps the output small; do not paste storage credentials anywhere.

### 10.2 Identify the bucket the values belong to

* Read `S3_BUCKET`, `S3_ENDPOINT_URL` and `S3_PREFIX` from the production
  configuration (names only — never print secret values).
* If the values are URLs, parse them: Supabase's public form is
  `/storage/v1/object/public/<bucket>/<key>`, the S3 form is
  `/<bucket>/<key>` under the project endpoint. Record bucket and prefix.
* `ops/supabase_storage_inspection.sql` is the read-only starting point for
  inspecting the storage schema; the bucket itself is inspected in the Supabase
  dashboard or with an S3-compatible client (`aws s3 ls s3://<bucket> --endpoint-url …`).

### 10.3 Check that the referenced objects exist

Compare the key sets, not just counts:

1. Export the database side: `SELECT file_url FROM documents;`
2. Export the bucket side (client listing, or dashboard export).
3. Normalise both to "key after bucket/prefix", then diff.
4. Record the number of rows whose object is **missing**, and the number
   **present but with a different key shape** (e.g. URL vs key).

### 10.4 Check that the application can read them after migration

On the staging deployment (new schema, real bucket credentials):

* sign in as a document's owner, call `GET /documents/{id}/file`, expect `200`
  with a non-empty body and a sensible `Content-Type`;
* repeat as an admin through `/admin/verification/documents/{id}/file`;
* confirm an unauthenticated request still fails and another company's document
  is still `403/404` — access control must not have loosened;
* sample at least one document per `document_type` and per storage era.

A `404 Stored file not found` for a row whose object exists in the bucket means
the `file_url` form is not acceptable to `read_stored` — fix by deciding on a
mapping (re-upload, or rewrite `file_url` to keys) **before** cutover, as a
reviewed step. This runbook deliberately does not rewrite URLs, move files or
re-upload anything.

### 10.5 Limitations

* The `file_url` format cannot be established from the SQL dump alone; it needs
  the restore in §5 step 1.
* Object existence needs bucket access (Supabase dashboard / S3 credentials).
* Neither was performed during the audit or the correction work: **no database
  and no bucket has been contacted.** Until §10.1–§10.4 have been run against
  the real dump, document downloads after cutover are unproven.

---

## 11. Verified against the production dump

The read-only `pg_dump` supplied for this work was inspected (never connected
to, never modified). It confirms:

* **Every enum label is covered.** Production defines `userrole`
  (provider/client/admin/supplier), `availabilitystatus`, `verificationstatus`,
  `documentstatus` (pending/verified/rejected), `documenttype`
  (cdc/coc/surveyor_license/other), `jobstatus`, `notificationtype`
  (quote/job/review/verification), `quotestatus` (pending/accepted/rejected),
  `requeststatus` and `urgencylevel`. Each one has a complete entry in
  `ENUM_MAPS`.
* **No quote currently uses `pending`.** All three production quotes are
  `accepted`, so `--quote-pending-status` is not needed for this dump; it stays
  as a guard for rows created before cutover.
* **All 19 production service categories use the old four-group taxonomy**, and
  all 19 names already exist in the seeded catalogue with a different
  `category_group` (and id). The copy refuses until
  `--accept-catalogue-regrouping` records that the new taxonomy is intended to
  replace it.
* **All 12 legacy foreign keys are `ON DELETE CASCADE`.** The copy preserves
  rows, not constraints; the new schema keeps CASCADE on the equivalent
  relationships and adds `SET NULL` on optional organization links that did not
  exist before.
* **Every legacy column is mapped.** 76 columns across the nine tables, checked
  one by one against `SPECS`; the only renames are `documents.ocr_extracted →
  ocr_extracted_data` and `documents.status → verification_status`.
* **Nine tables, 44 rows, no `alembic_version`** — matches the plan above.

Still to confirm on the day of cutover:

* Rows added since the dump was taken (Stage 1 is re-run on the final dump for
  exactly this reason).
* Legacy columns with no target home. `migrate_legacy.py` lists every such
  column in its mapping table; review that list before cutover.
* Document files in object storage still resolve for every `file_url` — §10.

---

## 12. Handling the local dump

`backups/` at the repository root holds the production dump and its schema
(`nhaav-prod.dump`, `nhaav-prod-schema.sql`, `dump-inventory.txt`). It contains
real user data and is **not** tracked by Git. Keep it out of every commit, do
not attach it to issues or share it, and delete it locally once cutover is
complete and the in-database backups are in place.
