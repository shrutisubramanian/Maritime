# Nhaav V1 — Backup and Disaster Recovery Readiness

Prepared: 2026-12-19 · Scope: local documentation only.

> **Status: NOT ENABLED BY THIS REPOSITORY.**
> No backup job, schedule, replication rule, retention policy or restore test
> was created, executed or verified by this document. Provider-side protection
> (Supabase backups/PITR, Storage versioning, off-site object copies, Hostinger
> backups, GitHub retention) must be enabled and verified by the owner. Nothing
> here claims that any schedule is active.
>
> Alembic head at the time of writing: **`b7c1d2e3f4a5`**. No production
> database, bucket, credential or cloud resource was accessed while preparing
> this document.

Related existing documents:

- `ops/PRODUCTION_CHECKLIST.md` — release gate, storage/CORS/email checks.
- `ops/POSTGRES_MIGRATION_RUNBOOK.md` — migration procedure.
- `ops/supabase_read_only_inspection.sql` / `ops/supabase_storage_inspection.sql`
  — read-only aggregate checks.
- `ops/check_production_config.py` — production configuration preflight.

---

## 1. What must be protected

Nhaav has **two independent data stores** and a third source of truth (code).

| Asset | Where it lives | Why it matters | Backup owner |
|---|---|---|---|
| PostgreSQL database | Supabase PostgreSQL (`DATABASE_URL`, direct port 5432 for dumps) | Users, profiles, requests, quotes, jobs, reviews, payments, passes, listing fees, verification state, notifications, audit logs, rate-limit counters | Owner / DB operator |
| Private object storage | Supabase Storage S3-compatible bucket (`S3_BUCKET`, optional `S3_PREFIX`, default recommended `nhaav`) | Verification/KYC documents, company brochures, payment/listing-fee/visibility receipts | Owner / storage operator |
| Application configuration | Railway variables, Hostinger/`.htaccess` + build-time `VITE_API_URL`, GitHub settings, Supabase keys/policies | TLS, auth cookies, CORS, email, storage credentials, security headers | Owner |
| Source code and deployment artifacts | GitHub repository + GitHub Actions | Reproducible rebuild and rollback | Owner |
| Frontend static build | Hostinger `public_html` (or equivalent) + disposable build from a known commit | Public site availability | Owner |

### 1.1 Database is not an object backup

Supabase PostgreSQL backups/PITR contain **database rows only**. They do not
contain uploaded file bytes. Conversely, copying the Storage bucket does not
back up rows. A restore of only the database leaves every document/brochure/
receipt link pointing at files that may no longer exist, and a restore of only
the bucket restores files nobody can authorize or find. **Both must be backed
up and restore-tested separately, then reconciled.**

No database table stores raw file bytes. The database stores **storage keys**
(generated server-side) or, for legacy rows, filesystem paths:

| Object group | Key pattern in code | Database references |
|---|---|---|
| Verification / KYC documents | `documents/<user-id>/<uuid4>.<ext>` (`document_service.py`) | `documents.file_url` (key); links in `identity_verification_documents` |
| Payment receipts (subscriptions) | `receipts/<user-id>/<uuid4>.<ext>` (`payment_service.py`) | `payments.receipt_path` |
| Listing-fee receipts | `receipts/<user-id>/<uuid4>.<ext>` (`listing_fee_service.py`) | `listing_fees.receipt_path` |
| Profile-visibility receipts | `receipts/<user-id>/<uuid4>.<ext>` (`profile_visibility_service.py`) | `profile_visibilities.receipt_path` |
| Company brochures | `brochures/<profile-id>.pdf` (`profile_brochure_service.py`) | `profiles.brochure_path` |

When `S3_PREFIX` is set, the physical object key is
`<S3_PREFIX>/<storage key>` (for example `nhaav/documents/<user-id>/<uuid>.pdf`).
Keys are validated on every read; legacy filesystem paths are still readable by
`read_stored()` during a transition.

---

## 2. Protection status: repository vs provider

| Protection | Implemented in repo? | Requires external provider setup? | Notes |
|---|---|---|---|
| Private bucket enforcement in app | Yes — production refuses `STORAGE_BACKEND=local`; files served only through authorized API routes | Bucket must also be created **private** in Supabase; no public policy or signed public URLs | Both sides required |
| Keys generated server-side, path traversal checks, atomic local writes, type sniffing | Yes (`app/services/storage_service.py`) | No | Reduces corruption/orphan risk, not a backup |
| Production fail-fast for storage/email/JWT | Yes (`app/config.py`) | Correct values must be set | See `ops/PRODUCTION_CHECKLIST.md` |
| Read-only storage inspection SQL | Yes (`ops/supabase_storage_inspection.sql`) | Run by owner with a role that can read `storage` | Aggregate only |
| PostgreSQL automated backups / PITR | No | Yes — Supabase plan setting | Must be enabled, scoped and restore-tested |
| Logical `pg_dump` schedule and off-site copy | No | Yes — scheduler/operator workstation/secure storage | Pre-deploy snapshot is mandatory |
| Storage object backup / versioning / replication | No | Yes — Supabase Storage / independent copy | DB backups do not cover this |
| Encryption keys and backup access control | No | Yes — owner-held key and restricted backup location | Never store keys with backups |
| Restore drills and evidence log | No | Yes — owner/operator | Quarterly minimum before launch |
| GitHub branch protection and history | Partially (workflow added for secret scanning) | Yes — GitHub settings | Owner enables rules/2FA |
| Hostinger file/config backup | No | Yes — Hostinger plan/backup or manual archive | Keep previous build for rollback |

---

## 3. Recommended backup strategy

The values below are **recommendations for owner approval**, not active jobs.
Adjust to the Supabase plan and the business's tolerance for data loss.

### 3.1 PostgreSQL (logical + managed)

| Item | Recommendation |
|---|---|
| Managed automated backup | Enable the strongest backup/PITR option the Supabase plan provides (confirm current plan's retention and PITR add-on status) |
| Logical dump frequency | At least daily (off-peak) plus a **mandatory manual dump immediately before every migration, backend deploy or bulk data action** |
| Retention | 7 daily, 4 weekly, 12 monthly (or per business/compliance policy); keep pre-deploy dumps until the next successful release is stable |
| Method | `pg_dump` custom format (`-Fc`) against the **direct/session** connection (port 5432, `sslmode=require`), not the transaction pooler (6543) |
| Integrity check | `pg_restore --list <dump>` succeeds; record size, SHA-256 and row counts of critical tables |
| Storage of backups | Separate encrypted location from the primary project (different bucket/account/provider) |
| Encryption | Provider encryption at rest + archive-level encryption (age/GPG) with a key held offline by the owner; TLS in transit |
| Access | Dedicated backup credential/role with least privilege; no application runtime credentials used for backups; MFA on provider accounts |

Example logical dump shape (run by owner in a secure environment; not executed
in this phase — passwords must not appear in shell history or logs):

```bash
# Direct connection from Supabase (port 5432). Read the URL from the secret
# store, never hardcode it.
pg_dump -Fc --no-owner --no-privileges "$DATABASE_URL_DIRECT" -f "nhaav_$(date +%Y%m%d_%H%M%S).dump"
pg_restore --list "nhaav_YYYYMMDD_HHMMSS.dump" > /dev/null
```

### 3.2 Storage objects (independent of the database)

Supabase Storage objects must be protected **separately** from PostgreSQL.

| Item | Recommendation |
|---|---|
| Versioning / soft delete | Enable provider object versioning or equivalent protection if available; otherwise rely on independent copies |
| Independent object copy | At least daily copy of the private bucket/prefix to a **separate** encrypted bucket or provider (e.g. `rclone copy --immutable`/versioned sync into their infrastructure) |
| Frequency | Daily incremental + weekly full manifest; more often during heavy verification/payment periods |
| Retention | 30–90 days of versions/copies; never delete the last copy on a failed sync (use copy/versioning, not destructive mirror without versioning) |
| Scope | Entire bucket prefix (`<S3_PREFIX>/documents/`, `/receipts/`, `/brochures/`); include object metadata/manifest (key, size, checksum) |
| Encryption/access | Separate storage credentials limited to read (source) and write (backup target); private backup bucket; owner-only access |
| Verification | Monthly compare object count and checksums against the manifest; test reading sample documents/receipts/brochures from the backup |
| Cost awareness | Estimate storage volume (documents up to 25 MB, brochures up to 15 MB, receipts up to 5 MB) and egress for copies |

### 3.3 Configuration and secrets recovery

- Keep a **sealed** inventory of required variables for Railway backend and the
  Hostinger build environment (names and purpose, not values in Git):
  `DATABASE_URL`, `JWT_SECRET`, `JWT_ALGORITHM`, `ENVIRONMENT`,
  `COOKIE_SECURE`, `CORS_ORIGINS`, `FRONTEND_URL`, `TRUST_PROXY_HEADERS`,
  `TRUSTED_PROXIES` (if used), `STORAGE_BACKEND`, `S3_*`, `MAX_UPLOAD_SIZE_MB`,
  `EMAIL_BACKEND`, `EMAIL_FROM`, `EMAIL_HOST`/`EMAIL_PORT`/`EMAIL_HOST_USER`/
  `EMAIL_HOST_PASSWORD`, or `RESEND_API_KEY`, `SUPPORT_EMAIL`, `CONTACT_EMAIL`,
  payment bank details, `RUN_MIGRATIONS_ON_START`, `VITE_API_URL`.
- Store secret values in a password manager / secret vault with owner-only
  access and recovery codes. Never in Git, tickets, screenshots or this file.
- Keep a copy of `nhaav-frontend/public/.htaccess` and the production build
  settings in the repository (already tracked) and record the exact frontend
  release commit/build used on Hostinger.
- Supabase: record bucket name, `S3_PREFIX`, bucket policy (private), S3 access
  key IDs, allowed MIME types/size limits and CORS rules (no secrets in docs).
- Railway: record service name, start command, health-check path
  (`/health/ready`), region and volume usage (production should not depend on a
  container volume for uploads).
- GitHub: record required checks, branch protection, environments and the
  secret-scanning workflow; enable 2FA for all admins.

### 3.4 Source and deployment rollback

- GitHub is the source of truth. Protect `main` (no force-push, PR review),
  enable 2FA, restrict admin access, and keep release tags/commits.
- For each production release record: commit SHA, backend image digest/version,
  frontend build artifact identifier, migration revision, and approver.
- Keep at least the previous known-good Railway deployment and the previous
  Hostinger static build available for rollback.
- Never rewrite Git history to remove an accidental secret. Rotate the secret
  first, then follow incident handling.

### 3.5 Hostinger frontend recovery

- Rebuild from the recorded release commit with the production `VITE_API_URL`
  (build-time value; changing it later has no effect), verify no `localhost`
  URLs and verify the CSP `connect-src`.
- Keep a timestamped archive of the current `public_html` (or equivalent
  document root) before each upload, including `.htaccess`.
- Verify `.htaccess` security headers and `AddType image/webp .webp` plus the
  build's CSP meta tag after any restore or upload.
- If Hostinger is unavailable: restore the last known-good archive or rebuild
  from GitHub and re-upload. This restores the UI only; backend and Supabase
  remain separate dependencies.

---

## 4. Recovery objectives (recommended, owner to confirm)

| Scenario | Target RPO (max data loss) | Target RTO (time to service) | Notes |
|---|---|---|---|
| Database corruption/accidental delete | ≤ 24 h (≤ 15 min with PITR if enabled) | 2–4 h | Depends on provider restore speed |
| Single uploaded file deleted/missing | ≤ 24 h (object copy) | 1–2 h for one file | Use versioning/backup copy; do not block the whole app |
| Whole bucket loss | ≤ 24 h | 4–8 h | Requires independent object backup |
| Failed backend deployment | 0 data loss (rollback) | 15–30 min | Redeploy previous image; restore only if migration is destructive |
| Failed frontend deployment | 0 data loss | 15–30 min | Restore previous static archive or rebuild |
| Credential compromise | Unknown until contained | 1–4 h to rotate | Rotate first, then investigate; database rollback rarely needed |

These are planning targets, not measured results. Measure them during restore
drills and update after each drill.

---

## 5. Restore testing (disposable environments only)

**Never restore over production.** Use a disposable Supabase project / scratch
PostgreSQL and a scratch private bucket. Do not point test restores at real
users or send real email.

### Drill checklist (quarterly before launch, then at least quarterly)

1. Create a disposable PostgreSQL database/project and a scratch private
   bucket. Use test credentials only.
2. Restore the latest database dump (or PITR restore in the disposable
   project). Confirm `alembic current` reports `b7c1d2e3f4a5` (or the expected
   release revision) and critical row counts are plausible.
3. Copy a sample of objects from the independent object backup into the scratch
   bucket under the same keys/prefix.
4. Start a disposable backend instance pointed at the restored DB and scratch
   bucket, with `EMAIL_BACKEND=console`, `ENVIRONMENT=development` or a
   non-production staging configuration without real secrets. Never send real
   email.
5. Sign in as a synthetic account and open:
   - a verification document (owner and admin paths),
   - a company brochure,
   - a subscription/listing-fee/profile-visibility receipt (owner and admin),
   checking the files open and match size/type.
6. Run the reconciliation checks from section 7 and record missing/orphaned
   counts.
7. Record: backup ID, dump/checksum, restore start/end, RPO/RTO achieved,
   failures, owner sign-off. Destroy the disposable environment afterwards.
8. Fix any failure before relying on this backup.

---

## 6. Reconciliation between database keys and objects

Operational drift (missing files, orphaned objects, legacy paths) must be
detected without exposing PII or object names in shared logs.

### 6.1 Key inventory concept

For each database reference column, collect only counts (and optionally
key hashes) of non-null references:

- `documents.file_url` with prefix `documents/` (and `identity_verification_documents.document_id` links),
- `payments.receipt_path`, `listing_fees.receipt_path`,
  `profile_visibilities.receipt_path` with prefix `receipts/`,
- `profiles.brochure_path` with prefix `brochures/`.

On the storage side, list objects under `<S3_PREFIX>/` by prefix and compare
the key sets. Run this with read-only credentials in a controlled environment;
write results only as aggregate counts and redacted hashes to shared logs.

### 6.2 Interpreting drift

| Finding | Meaning | Action |
|---|---|---|
| DB row has key, object absent | Missing uploaded file (data loss or failed upload cleanup) | Restore the object from backup/versioning if possible; otherwise mark unavailable and contact the user for re-upload; never fabricate the file |
| Object exists, no DB row | Orphan (failed transaction, replaced brochure) | Confirm no row references it; quarantine/retain per retention, then delete only with approval |
| Legacy filesystem path in DB | Pre-S3 upload still referenced | Copy matching legacy file into the bucket under the stored key/path and verify, or preserve the legacy volume until resolved |
| Multiple DB refs to one key | Shared key or duplicate link | Check business rule; do not delete the object until all refs are resolved |
| Brochure key `brochures/<profile>.pdf` | One key per company, replaced on re-upload | Versioning/backups are the only way to recover a previous brochure |

Note: reconciliation is recommended tooling to build/run; it is not automated
in the repository today.

---

## 7. Recovery runbooks

### 7.1 Accidental deletion of a user or row / mass delete

1. Freeze the affected area or put the app into maintenance if writes could
   make recovery harder.
2. Identify deletion time and scope. Do not restore the whole database
   immediately.
3. Prefer PITR to a new disposable database if enabled; otherwise restore the
   latest dump to a scratch database.
4. Export only the affected rows from the scratch database after checking
   referential integrity (users, profiles, payments, jobs, etc.). Re-import
   under owner approval with audit.
5. Reconcile object keys for the restored rows.
6. Verify login, verification status, payment history and downloads.
7. Document cause and corrective action.

### 7.2 Accidental deletion of uploaded files

1. Confirm whether the DB key still exists.
2. Restore `documents/`, `receipts/` or `brochures/` object(s) from the
   independent object backup or provider versioning into the same `S3_PREFIX`
   key. Preserve filenames/content types as stored in the DB metadata rows.
3. If the object is unrecoverable, notify the affected user with a clear
   request to re-upload; mark the item unavailable with honest API/UI state.
   Do not delete the DB record, payment, verification record or audit trail.
4. Record the incident and add monitoring/reconciliation frequency if this was
   caught late.

### 7.3 Failed deployment or migration

1. Stop rollout / shift traffic back. Check `/health` and `/health/ready`.
2. If only application code/config changed: redeploy the previous Railway
   image/revision with the previous env vars; restore the previous Hostinger
   build if the frontend failed. No data restore is needed.
3. If a migration partially applied or data was corrupted: do not run an
   unapproved downgrade on production. Restore the pre-deploy DB dump/PITR to
   a **disposable** database, verify the previous revision and row counts, then
   follow the approved recovery procedure with the owner.
4. Confirm uploads/receipts are still readable (storage is independent of
   backend redeploy; production must not use local storage).
5. Re-run smoke checks: login, registration/verification (console/mock only in
   test), upload/download, payment list, admin login.

### 7.4 Credential compromise (DB, S3, Resend, SMTP, JWT, GitHub, Railway, Hostinger)

1. **Contain and rotate first**; do not wait for a database restore. Rotate
   the affected credential in the provider, update Railway/Hostinger/GitHub
   secret stores, redeploy, and revoke old tokens/keys.
2. For `JWT_SECRET` rotation: all active sessions become invalid; confirm
   session expiry/re-login behavior and audit logs. (Current JWT access expiry
   default is 24 h; admin 30 min; refresh/session handling also applies.)
3. For storage keys: revoke the old key pair, create a new least-privilege key,
   verify bucket policy is private, check object inventory for unexpected
   uploads/deletions and restore from object backup if needed.
4. For database credentials: rotate the role password, restrict network
   access, review active sessions/audit tables (`moderation_audit_logs`,
   `payment_audit_logs`, if populated) and check for unauthorized data changes.
   Restore from backup only if integrity is actually damaged.
5. For email credentials: rotate the key/app password, verify sending domain
   records, check for abuse.
6. Check GitHub for unauthorized commits/actions; rotate tokens; review
   secret-scanning workflow results.
7. Preserve evidence, notify per policy/legal obligations, and document
   timeline. Never paste secrets into tickets/chat.

### 7.5 Full environment loss (region/provider outage)

1. Declare incident and notify owner/stakeholders.
2. Rebuild backend from the pinned release image/commit in a working Railway
   region/project, with secrets from the vault and `ENVIRONMENT=production`,
   `TRUST_PROXY_HEADERS` decision repeated, and no local storage.
3. Restore PostgreSQL from the latest managed/logical backup to a new Supabase
   project. Verify revision/row counts.
4. Restore the private storage bucket from the independent object backup into
   the new project; keep the same object keys/prefix. Update S3 endpoint/keys.
5. Rebuild/deploy frontend from the release commit with the correct
   `VITE_API_URL`, update DNS if origins changed, update `CORS_ORIGINS` and
   `FRONTEND_URL`, verify cookies (secure/domain/same-site) and email links.
6. Run reconciliation and smoke tests before opening traffic.

---

## 8. Rollback checklist (release-level)

Use before/after every production deployment; keep with the release record.

- [ ] Release commit SHA and artifact/image digest recorded.
- [ ] Previous Railway deployment ID and previous Hostinger archive retained.
- [ ] Pre-deploy DB dump taken and `pg_restore --list` verified; checksum
      recorded. Object backup/versioning current.
- [ ] Migration revision recorded before/after (`alembic current` = expected
      head, currently `b7c1d2e3f4a5`).
- [ ] `RUN_MIGRATIONS_ON_START=false`; migration run as a reviewed step.
- [ ] Rollback owner and decision window agreed.
- [ ] Rollback procedure understood: application redeploy first; DB restore
      only on verified corruption with owner approval; no unapproved downgrade.
- [ ] Frontend rollback: upload previous build archive (including `.htaccess`)
      or rebuild from previous commit with the production `VITE_API_URL`.
- [ ] Post-rollback smoke checks: `/health`, `/health/ready`, login/logout,
      registration/verification, upload/download of a test document, payment
      receipt access, brochure access, admin login.
- [ ] Evidence recorded: timestamps, operators, outcomes, follow-up items.

---

## 9. Owner responsibilities

| Role | Responsibility |
|---|---|
| Owner / accountable operator | Approve RPO/RTO and retention; enable Supabase backups/PITR and Storage versioning; own encryption keys, vault and recovery codes; enable GitHub/Railway/Hostinger MFA and restrict admin access; approve restore/rotation incidents; sign off restore drills |
| DB operator | Schedule/verify dumps; verify restores in disposable projects; run reconciliation; keep migration/rollback records |
| Storage operator | Schedule independent object copies; monitor object count/checksums; restore individual objects; review bucket privacy |
| Release operator | Maintain release records, pre-deploy snapshots, rollback artifacts; run smoke tests |
| Support / business contact | Coordinate user communication when a file must be re-uploaded after confirmed loss |

---

## 10. Estimated operational requirements

Estimates only; confirm with actual usage and provider pricing.

| Activity | Effort / frequency | Notes |
|---|---|---|
| Managed DB backup/PITR enablement | 30–60 min, once + plan cost | Supabase plan feature; verify retention |
| Daily logical dump + off-site encrypted copy | 15–45 min setup; automated minutes/day | Script + secret store + scheduler; verify weekly |
| Independent storage copy + manifest | 1–2 h setup; automated incremental afterwards | Requires separate credentials/location; include versioning |
| Restore drill | 2–4 h per drill, quarterly | Include app boot, downloads, reconciliation, evidence |
| Pre-deploy snapshot + rollback record | 15–30 min per release | Mandatory gate |
| Secret/config inventory review | 1–2 h, quarterly or on staff change | Vault hygiene, 2FA review |
| Reconciliation review | 30–60 min/month | Resolve missing/orphaned objects |
| Cost | Storage for DB dumps + object copies + egress + provider plan features | Depends on upload volume/retention; monitor growth |

---

## 11. Open provider setup items (must be done by owner)

- [ ] Enable Supabase PostgreSQL automated backups and/or PITR; confirm
      retention; perform and record a restore in a disposable project.
- [ ] Confirm the Storage bucket is private; enable versioning/soft delete if
      available; configure an independent encrypted backup target and schedule.
- [ ] Store backup credentials and encryption keys separately from backups;
      restrict access and enable MFA.
- [ ] Configure Railway deployment history/retention and secret storage.
- [ ] Configure Hostinger backup/archive workflow for the document root and
      previous build artifacts.
- [ ] Configure GitHub branch protection, 2FA and required checks (including
      the secret-scanning workflow).
- [ ] Approve RPO/RTO, retention and incident ownership; record in the release
      evidence table.
- [ ] Perform the first restore drill before public launch and record results.
