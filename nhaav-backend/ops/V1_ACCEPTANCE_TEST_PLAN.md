# Nhaav V1 — End-to-End Acceptance Test Plan

Prepared: 2026-12-19 · Scope: manual acceptance test plan for a **disposable
staging/test environment**. Do not execute these cases against production.

> **Do not use production credentials, real customer data, the production
> database, the production Storage bucket, or real email addresses.** Use
> synthetic accounts, a disposable PostgreSQL database, a scratch private
> bucket, and mock/console email delivery (or a controlled test mailbox with
> owner approval). Do not send real emails during testing. Do not run
> migrations on production. Production Alembic revision at the time of
> writing: `b7c1d2e3f4a5`.

## How to execute

- Run each case in a fresh or documented test state. Record the exact build
  commit, environment, date/time and tester.
- Fill **Actual result** and **Pass/fail** (`Pass`, `Fail`, `Blocked`) for each
  case. Attach evidence (redacted screenshots/log references) without secrets,
  tokens or personal data.
- A `Blocked` result is correct when a prerequisite or feature is not
  implemented. Do not mark a case Pass by assumption or weaken assertions.
- Priority: **P1** = launch-critical path; **P2** = important but with a
  documented workaround; **P3** = edge case / follow-up.
- Cleanup steps assume a disposable environment. Never delete production data.
- Known unavailable/incomplete items are marked **UNAVAILABLE** in the case.
  Test only the real implemented behaviour and record the gap.

## Known gaps (verify at execution time; do not fabricate)

| Area | Gap found in local source review | Handling |
|---|---|---|
| Admin support tickets | Only `POST /support/tickets` and `POST /support/contact` exist. No admin list/detail/reply API or admin UI was found. | D-07 is **UNAVAILABLE** (record as gap/decision). |
| Admin audit history | Tables `moderation_audit_logs` and `payment_audit_logs` exist, but no admin read API/UI was found. | D-08 is **UNAVAILABLE** (record as gap/decision). |
| Job execution reports | `jobs` routes support list/detail/complete/cancel. No report upload or final report download endpoint was found. | Note in A-09/C-06; do not test nonexistent report flow. |
| User management | Admin `/admin/profiles`, `/admin/accounts`, `/admin/overview` are read-only. No role-change, password-reset-on-behalf or account deletion route was found. | D-06 covers read-only review; flag extra actions unavailable. |
| Subscription purchase | Flow is offline bank transfer + receipt upload + admin approval, not card checkout. Payment bank details are environment-configured. | A-06 and D-04 test the real manual flow. |
| Admin identity verification UI | API routes exist (`/admin/identity-verifications...`). Confirm the admin UI coverage for company identity cases during execution. | D-09 tests API/UI as available; flag UI gap if missing. |
| Legacy `pages/Notifications/index.tsx` | Unrouted legacy page with dead controls; routed page is `pages/Notifications/Notifications.tsx`. | Do not test the legacy page; use `/notifications`. |
| Admin login separate session | Admin uses a separate admin JWT/cookie. | D-01 and E-08 verify separation. |

---

## A. Client (buyer / ship owner)

### A-01 — Client registration and email verification

- **Test ID:** A-01
- **Priority:** P1
- **Required account role:** New client account (synthetic)
- **Preconditions:** Fresh test environment; email delivery mocked or captured by the test harness; no existing account for the test address.
- **Steps:**
  1. Open `/register` and choose the client role.
  2. Enter valid synthetic details and agree to the required terms/consent controls.
  3. Submit registration.
  4. Capture the verification email/token from the mock/test mail sink.
  5. Open the verification link (or `/verify-email` and submit the code/token).
  6. Log in as the new client.
- **Expected result:** Account is created in `users`; registration returns a pending-verification state until verified; the verification link uses the configured `FRONTEND_URL`; after verification, login succeeds and the user lands on the role-appropriate page. No real email is sent.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete/mark the synthetic user and related rows in the disposable DB; clear test mailbox; clear cookies/localStorage.

### A-02 — Client login, logout and session state

- **Test ID:** A-02
- **Priority:** P1
- **Required account role:** Verified client
- **Preconditions:** A verified synthetic client account exists.
- **Steps:**
  1. Open `/login`, enter valid credentials.
  2. Verify redirect to `/ship-owner` (or client dashboard) and that `/auth/me` returns the client.
  3. Refresh the page and verify the session persists.
  4. Click Logout.
  5. Try an authenticated page or call `/auth/me` again.
- **Expected result:** Login sets an HttpOnly secure session cookie (no token exposed in the browser bundle/localStorage); refresh keeps the session; logout revokes the session and redirects to a public page; protected routes redirect to login; no password or token appears in logs.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Clear cookies/storage; delete test session rows if needed in disposable DB.

### A-03 — Client password recovery

- **Test ID:** A-03
- **Priority:** P1
- **Required account role:** Verified client
- **Preconditions:** Verified synthetic client; email delivery mocked/captured; known starting password.
- **Steps:**
  1. Open `/forgot-password`, submit the client email.
  2. Capture the reset code/link from the test mail sink.
  3. Open `/reset-password` (or the link), set a new strong password, submit.
  4. Log in with the old password (expect failure).
  5. Log in with the new password (expect success).
  6. Reuse the reset link/code (expect rejection/expiry).
- **Expected result:** Reset request returns a generic response that does not reveal account existence; reset email link uses `FRONTEND_URL`; old password stops working; new password works; link/code is single-use/expiring; existing sessions are revoked per current implementation; no real email is sent.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Restore/delete synthetic account; clear mailbox; clear cookies.

### A-04 — Client profile completion

- **Test ID:** A-04
- **Priority:** P1
- **Required account role:** Verified client
- **Preconditions:** Verified client with an empty/minimal profile.
- **Steps:**
  1. Open `/profile` and `/profile/edit` (company profile).
  2. Fill required company/profile fields and save.
  3. Navigate away and return; reload the browser.
  4. Check `/profiles/me` response and public profile where applicable.
- **Expected result:** Save succeeds only when required fields are valid; values persist after reload and match the API; validation errors are clear; no false "saved successfully" message when the API fails; profile is visible to the owner and to authorized viewers only.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic profile/user in disposable DB; clear storage.

### A-05 — Client marketplace browsing

- **Test ID:** A-05
- **Priority:** P1
- **Required account role:** Verified client
- **Preconditions:** Disposable environment contains at least one approved provider service listing, one approved supplier listing, and one company profile with optional brochure.
- **Steps:**
  1. Open `/marketplace` and browse service and supply tabs/categories.
  2. Search/filter by category and port (where supported).
  3. Open a provider profile `/provider/:id`, a supplier profile `/supplier/:id`, and a company profile `/company/:profileId`.
  4. Open the company brochure (if present).
  5. Open supply/service details pages and check navigation/back behaviour.
- **Expected result:** Only approved/public listings and profiles appear; filters and pagination work; map on company profile loads on demand without breaking other pages; brochure downloads through the authorized API endpoint (no public bucket URL); no console errors or dead links; no fabricated stats.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Remove synthetic listings/profiles in disposable DB and object storage.

### A-06 — Client subscription purchase workflow (manual bank transfer)

- **Test ID:** A-06
- **Priority:** P1
- **Required account role:** Verified client + admin for approval step
- **Preconditions:** Payment bank details are configured in the disposable environment (not empty); subscription plans are visible (`GET /subscription/plans`); test receipt file (pdf/jpg/png under 5 MB) ready.
- **Steps:**
  1. Open `/pricing` and select a plan; verify the app leads to `/payments`.
  2. Open `/payments` and read instructions; confirm `configured` is true and bank details match environment config (no hardcoded bank info).
  3. Submit a payment with amount/UTR and upload the test receipt.
  4. Verify the receipt appears as pending and the receipt can be downloaded by the owner.
  5. As admin, approve the payment (D-04).
  6. Return to the client account and check `/payments/my`, `/subscription/status` and `/access/status`.
- **Expected result:** This is an offline bank-transfer flow (no card gateway); instructions show configured bank details; receipt is stored privately under `receipts/<user-id>/<uuid>`; pending payment shows honestly; approval issues the plan's passes and updates subscription/access status; rejected payment shows the rejection reason; no false success before approval.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Remove synthetic payment/receipt/object, pass and audit rows in disposable DB; reset client plan state.

### A-07 — Procurement request creation

- **Test ID:** A-07
- **Priority:** P1
- **Required account role:** Verified client
- **Preconditions:** Verified client; at least one active service category/port exists.
- **Steps:**
  1. Open `/create-request`.
  2. Fill required fields (title/description, category/service, port, dates, quantity/budget where present).
  3. Verify the removed fake toolbar/"Save as Draft" controls are absent; use only real controls.
  4. Submit the request.
  5. Open `/ship-owner` (client dashboard), `/orders` and `/request/:id` to view it.
  6. Attempt an invalid submission (missing required field) to check validation.
- **Expected result:** Request is created via `POST /requests/` with valid data; it appears in the client's request list/details with correct values; invalid input shows field errors and creates nothing; help icon goes to `/contact`; no dead "draft" or formatting buttons; no fabricated confirmations.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic request/quotes/notifications in disposable DB.

### A-08 — Client quotation comparison and acceptance

- **Test ID:** A-08
- **Priority:** P1
- **Required account role:** Verified client + verified provider for quote setup
- **Preconditions:** A client request exists with at least two submitted quotations from verified providers (create via C-05).
- **Steps:**
  1. Open `/compare-quotations` or the request details `/request/:id`.
  2. Compare quotations; open quotation details.
  3. Accept one quotation via the real accept control (`PATCH /client/quotations/{id}/accept`).
  4. Reject or leave the other quotation; verify its status.
  5. Check `/orders`, `/jobs` and provider job view.
- **Expected result:** The client sees only quotations for their own request; acceptance moves the selected quote to accepted, creates/links a job, updates request status and notifies the provider; rejected quote is marked rejected; a quote cannot be accepted twice or for another user's request; unauthorized requests return 403/404.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic quotes/jobs/notifications/request in disposable DB.

### A-09 — Job completion and review

- **Test ID:** A-09
- **Priority:** P1
- **Required account role:** Verified client + provider assigned to the job
- **Preconditions:** An accepted quotation has produced a job in active state.
- **Steps:**
  1. Open `/jobs` and `/jobs/:id` as the client; confirm job details and status.
  2. As the assigned provider, mark the job complete (`PUT /jobs/{id}/complete`).
  3. As the client, refresh job/order views and confirm completed status.
  4. Submit a review (`POST /reviews/`) from the client UI for the provider.
  5. Check the provider profile/rating and duplicate-review behavior.
  - Note: job report upload/final report download is **not implemented**; do not expect those controls.
- **Expected result:** Job status transitions are enforced by role; completing the job updates status and notifications; review is allowed only by the authorized client for a completed job (per backend rules) and updates rating/review listing; duplicate/invalid reviews are rejected; no fake report download exists.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic reviews/jobs/order links in disposable DB; recompute or remove test provider rating.

### A-10 — Client document upload and verification status

- **Test ID:** A-10
- **Priority:** P2
- **Required account role:** Verified client (document upload as allowed by role) + admin
- **Preconditions:** Disposable storage bucket; test files: valid PDF/JPG under 25 MB, an unsupported `.exe`-like file, and an oversized file (optional).
- **Steps:**
  1. Open `/verification` (or the document section available to the client).
  2. Upload a valid document; confirm it appears in the list with pending status.
  3. Open/download the uploaded file through the authorized endpoint.
  4. Upload an invalid type/content-mismatch file and verify rejection.
  5. As admin, review/approve or reject the document (D-03).
  6. Return to the client and check status.
- **Expected result:** Valid upload is stored under `documents/<user-id>/<uuid>.<ext>`; metadata row created; private file is readable only by owner/admin; invalid type/empty/mismatched content is rejected with 415/400 and leaves no orphan object; admin decision updates status and is visible to the client; no public URL is exposed.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic document rows/objects and verification records in disposable DB/storage.

---

## B. Supplier (vendor)

### B-01 — Supplier registration and onboarding

- **Test ID:** B-01
- **Priority:** P1
- **Required account role:** New supplier account (synthetic)
- **Preconditions:** Fresh disposable environment; mock/captured email; vendor agreement route available.
- **Steps:**
  1. Open `/register` and choose the supplier role; complete registration and email verification (mock email).
  2. Read the vendor agreement at `/vendor-agreement` before accepting; verify the consent control is reachable and readable.
  3. Accept the vendor agreement; reload the page and confirm acceptance persists (localStorage key `nhaav_vendor_agreement_acceptance_v1`).
  4. Open the supplier dashboard `/supplier-dashboard` and check onboarding prompts/status from `/access/onboarding`.
  5. Log out and back in; confirm onboarding state is unchanged.
- **Expected result:** Supplier account is created and verified; vendor agreement is readable and acceptance is stored locally as designed; onboarding status shows the real next step; no forced fake completion; navigation is role-appropriate.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic user/profile/onboarding rows in disposable DB; clear localStorage/cookies.

### B-02 — Supplier company profile and brochure

- **Test ID:** B-02
- **Priority:** P1
- **Required account role:** Verified supplier
- **Preconditions:** Supplier account with a minimal company profile; valid PDF brochure under 15 MB and a non-PDF file ready.
- **Steps:**
  1. Create/update the company profile via `/profile/edit` and check `/profiles/me`.
  2. Upload the valid brochure from the company profile UI (`PUT /profiles/me/brochure`).
  3. Download the brochure from the public company profile `/company/:profileId` or marketplace company endpoint.
  4. Upload a non-PDF and an oversized PDF (if testable) to check rejection.
  5. Re-upload a different valid PDF; confirm it replaces the previous brochure.
  6. Delete the brochure via the UI control (`DELETE /profiles/me/brochure`).
- **Expected result:** Profile fields persist and validate; brochure is stored at `brochures/<profile-id>.pdf`; replacement updates metadata/file; non-PDF is rejected with a clear error; delete removes the brochure and metadata; brochure is served only through the authorized endpoint; public profile shows accurate metadata.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Remove synthetic profile/brochure object and metadata rows.

### B-03 — Supplier document submission

- **Test ID:** B-03
- **Priority:** P1
- **Required account role:** Verified supplier
- **Preconditions:** Supplier account; valid test PDF/JPG; invalid file for negative check; disposable storage.
- **Steps:**
  1. Open `/verification` and upload each required supplier verification document type.
  2. Confirm documents appear in the owner document list with pending status.
  3. Download a submitted document via the authorized endpoint.
  4. Submit a company identity verification for the supplier identity type via `/company/identities` (`POST /company/identities/{identity_type}/verification`), where shown in the UI.
  5. Check `/documents/me` and verification state.
- **Expected result:** Uploads succeed with extension allowlist, size cap and content sniffing; keys are `documents/<user-id>/<uuid>.<ext>`; identity verification is linked to the uploaded documents; owner sees pending status; invalid files are rejected without orphan objects; no public object URL is shown.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic document/identity verification rows and objects in the disposable environment.

### B-04 — Supplier verification status

- **Test ID:** B-04
- **Priority:** P1
- **Required account role:** Verified supplier + admin
- **Preconditions:** Supplier has submitted required documents and identity verification; admin approval done in D-02/D-03/D-09.
- **Steps:**
  1. Before admin approval, check verification status in the supplier dashboard/profile.
  2. As admin, approve the supplier verification/identity (D-02/D-09).
  3. Refresh the supplier views and check `/profiles/me`, `/documents/me`, `/company/identities/{identity_type}/verification`, and `/access/status`.
  4. Check whether supplier listing/create actions are gated by verification as designed.
  5. Test a rejected document/verification state and check the reason shown to the supplier.
- **Expected result:** Pending, approved and rejected states are shown honestly with rejection reasons where provided; approval updates the visible status and any listing permissions; no UI claims verification when the backend state is not approved.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Reset synthetic supplier verification state/audit rows in disposable DB.

### B-05 — Supply listing creation and submission

- **Test ID:** B-05
- **Priority:** P1
- **Required account role:** Verified supplier
- **Preconditions:** Verified supplier; at least one supply category exists.
- **Steps:**
  1. Open `/supplier/catalog` and `/supplier/add-listing`.
  2. Create a listing with title, category, description, price/quantity/unit/location fields shown in the form, and save.
  3. Edit the draft via `PATCH /supplies/{id}` and verify persistence.
  4. Submit the listing for moderation (`POST /supplies/{id}/submit`).
  5. Check `/supplies/mine` and `/supplies/dashboard` states.
  6. Try invalid/negative values and check validation.
- **Expected result:** Listing is created in draft, edits persist, submit moves it to pending moderation; invalid data shows errors; the form does not promise immediate publication; no dead buttons or fake success notices; owner can view own listing details.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic supply listing and moderation records in disposable DB.

### B-06 — Supplier listing fee

- **Test ID:** B-06
- **Priority:** P1
- **Required account role:** Verified supplier + admin
- **Preconditions:** Supplier has a listing requiring/eligible for a listing fee; listing-fee instructions available (`GET /listing-fees/instructions`); test receipt file ready.
- **Steps:**
  1. Open the listing fee prompt/page from the supplier dashboard (or `/payments` if that is the routed UI).
  2. Read the fee amount/instructions and submit a transfer reference + receipt (`POST /listing-fees/submit`).
  3. Check `/listing-fees/mine` and `/listing-fees/status` show pending.
  4. Download the submitted receipt as owner (`GET /listing-fees/{fee_id}/receipt`).
  5. As admin, approve the fee (D-05).
  6. Refresh the supplier listing/status and check the listing becomes eligible/visible per business rules.
- **Expected result:** Fee submission stores the receipt privately under `receipts/<user-id>/<uuid>.<ext>`; pending state is shown; only the owner/admin can download the receipt; approval updates fee status and listing eligibility/visibility; rejection shows a reason without granting visibility.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic listing fee/receipt/object and audit rows; reset listing state.

### B-07 — Supplier payment proof submission and privacy

- **Test ID:** B-07
- **Priority:** P1
- **Required account role:** Verified supplier (owner) + another supplier account + admin
- **Preconditions:** At least one submitted payment/listing-fee/visibility receipt exists for supplier 1; supplier 2 exists.
- **Steps:**
  1. Submit a proof receipt as supplier 1 through the real UI/API (subscription, listing fee or profile visibility as applicable).
  2. Try to download supplier 1's receipt URL while logged in as supplier 2 (expect denial).
  3. Try to download while logged out (expect 401/redirect).
  4. Download as supplier 1 and as admin (expect success, correct content type/filename).
  5. Submit an invalid receipt type/oversized receipt and verify rejection.
- **Expected result:** Receipt endpoints enforce owner/admin authorization; unauthenticated or other-user access is denied (403/404); responses do not leak bucket paths; invalid/oversized receipts are rejected and leave no orphan object; filename is sanitized in `Content-Disposition`; no false "payment approved" message on upload alone.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic receipts/payment rows and objects in disposable environment.

### B-08 — Supplier marketplace visibility

- **Test ID:** B-08
- **Priority:** P1
- **Required account role:** Verified supplier + client viewer
- **Preconditions:** Supplier listing approved by moderation; listing visibility fee/verification conditions satisfied per current business rules (prepare in disposable env).
- **Steps:**
  1. Open `/marketplace/supplies` and `/marketplace/stores` as a client.
  2. Search/filter for the approved supply listing and supplier company.
  3. Open the supply details `/supplies/:id` and supplier profile `/supplier/:id`.
  4. Check an unapproved/draft listing does not appear.
  5. Archive/pause the listing as supplier and refresh the marketplace.
- **Expected result:** Approved, visible listings appear with accurate data and no fabricated metrics; draft/pending/archived listings do not appear publicly; supplier profile and brochure links work; search/filter results match the listing; opening details works for authorized users.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic listings/profile/brochure and moderation/visibility rows.

### B-09 — Company profile visibility add-on (if offered in UI)

- **Test ID:** B-09
- **Priority:** P2
- **Required account role:** Verified supplier/provider + admin
- **Preconditions:** Profile visibility plans exist (`GET /profile-visibility/plans`); test receipt ready; UI entry point confirmed.
- **Steps:**
  1. Open the profile visibility purchase/entry screen (verify URL/UI during execution).
  2. Submit the required receipt via `POST /profile-visibility/submit`.
  3. Check `/profile-visibility/mine` shows pending and download the receipt as owner.
  4. As admin, verify or reject via D-05.
  5. Check whether company profile visibility changes in the marketplace/company profile.
- **Expected result:** Manual receipt flow works like other payments; receipt is private; admin decision updates status; visibility changes only after approval; no fabricated success before approval. If no UI entry exists, record the gap and test the API flow only in the disposable environment.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic visibility payment/receipt/object and reset profile visibility state.

---

## C. Service provider

### C-01 — Provider registration and onboarding

- **Test ID:** C-01
- **Priority:** P1
- **Required account role:** New provider account (synthetic)
- **Preconditions:** Fresh disposable environment; mock/captured email.
- **Steps:**
  1. Open `/register`, choose the service provider role and complete registration/verification (mock email).
  2. Read and accept `/vendor-agreement`; verify acceptance persists after reload.
  3. Open `/provider-dashboard` and check onboarding state from `/access/onboarding`.
  4. Open `/settings` and verify account-settings controls reflect real features only (e.g. Change Password goes to `/forgot-password`; unavailable 2FA/sessions/deactivate are labelled "Not available yet").
- **Expected result:** Provider account is created/verified; onboarding shows the real next step; role-based redirects work; settings do not show false-success actions; vendor agreement is readable and accessible.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic provider user/profile/onboarding rows; clear localStorage/cookies.

### C-02 — Provider company identity verification

- **Test ID:** C-02
- **Priority:** P1
- **Required account role:** Verified provider + admin
- **Preconditions:** Provider account; valid test documents; identity types available from `GET /company/identities`.
- **Steps:**
  1. Open `/verification` or the company identity verification UI.
  2. Upload required documents and submit the verification for an identity type (`POST /company/identities/{identity_type}/verification`).
  3. Check `GET /company/identities/{identity_type}/verification` shows submitted/pending.
  4. As admin, review and approve/reject (D-09/D-02).
  5. Return to provider and verify status/reason and whether service listing actions unlock as designed.
- **Expected result:** Submitted verification links uploaded documents; status persists; rejection shows a reason requesting re-upload where applicable; approval reflects accurately; private documents are not exposed publicly; no fake "verified" badge while pending.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic identity verification/documents/objects in disposable environment.

### C-03 — Provider service listing creation and moderation

- **Test ID:** C-03
- **Priority:** P1
- **Required account role:** Verified provider
- **Preconditions:** Verified provider; service categories exist; at least two ports exist.
- **Steps:**
  1. Open `/add-service` (or `/provider/services` -> add).
  2. Create a service listing with name, category, description, ports and pricing fields shown.
  3. Save draft; edit via `/provider-dashboard` My Services (`PATCH /services/{id}`) and verify persistence.
  4. Submit the service for moderation (`POST /services/{id}/submit`).
  5. Check `/services/mine` and `/services/dashboard` show the correct state.
  6. Verify the dashboard Delete action calls the real delete API, prompts/confirms where implemented, removes the listing, and surfaces API errors honestly.
- **Expected result:** CRUD and submit-for-moderation work against real endpoints; draft/pending/approved/rejected states are honest; delete removes the listing owned by the provider only; no fabricated market recommendations, fake verification percentages or revenue charts are shown; navigation links go to real pages (`/payments`, `/contact`, `/submit-quotation`).
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic services/moderation records in disposable DB.

### C-04 — Provider port selection

- **Test ID:** C-04
- **Priority:** P1
- **Required account role:** Verified provider + admin (for port catalog)
- **Preconditions:** Ports exist (`GET /ports`); admin can view ports (`GET /ports/admin`).
- **Steps:**
  1. Open `/add-service` and select one or more ports from the port selector.
  2. Save the listing and reload; verify selected ports persist.
  3. Open the service/company profile and confirm ports display correctly.
  4. Search/filter marketplace services by port (where supported) and confirm the listing matches.
  5. Confirm non-admin users cannot create/edit the port catalog (admin-only routes reject them).
- **Expected result:** Port selection saves and reloads correctly; marketplace port filtering returns matching services; port catalog management is restricted to admin; no stray "Add port" control for non-admin; no empty/dummy port placeholders.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Remove synthetic service listing; leave shared port fixture unchanged or remove only test port created for the case.

### C-05 — Provider quotation submission

- **Test ID:** C-05
- **Priority:** P1
- **Required account role:** Verified provider + client request
- **Preconditions:** A client procurement request that is open for quotes exists; provider is verified/eligible.
- **Steps:**
  1. Open `/procurement-opportunities` and locate the request.
  2. Open `/submit-quotation?requestId=<id>` (or the request's Submit Quote action).
  3. Enter price, timeline/delivery details and notes as shown; submit.
  4. Check `/my-quotations` and `/my-quotations/:id`.
  5. Edit the quotation while allowed (`PUT /quotes/{id}`) and verify persistence.
  6. Attempt a duplicate or invalid quote (negative price/missing fields) and check errors.
- **Expected result:** Quotation is created for the correct request/provider; validation prevents invalid data; provider sees their quote in My Quotations with real status; edit rules are enforced by backend; no quote can be submitted for another provider's identity or closed request; errors are clear.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic quote(s) and notifications; reset request state if needed.

### C-06 — Provider job lifecycle

- **Test ID:** C-06
- **Priority:** P1
- **Required account role:** Verified provider assigned to the job + client
- **Preconditions:** Client accepted the provider's quotation (A-08), creating a job.
- **Steps:**
  1. Open `/jobs` and `/jobs/:id` as the provider.
  2. Verify job details (client, request, amount/status) match the accepted quote.
  3. Progress the job using available real actions (complete via `PUT /jobs/{id}/complete`; cancel via `PUT /jobs/{id}/cancel`) as appropriate to the lifecycle.
  4. Check status on provider and client views (`/orders`, `/jobs`).
  5. Try completing/cancelling a job assigned to another provider (expect denial).
  - Note: report upload/final report download and a separate "start job" UI are **not implemented**; do not expect them.
- **Expected result:** Job is visible to the assigned provider and client; allowed transitions succeed and persist; unauthorized or invalid transitions are rejected with 403/400; notifications update; no false completion message on API failure.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic job/order/notification rows; reset related request/quote state.

### C-07 — Provider public profile and company page

- **Test ID:** C-07
- **Priority:** P2
- **Required account role:** Verified provider + client viewer
- **Preconditions:** Provider has profile data, services, ports, and optionally a brochure.
- **Steps:**
  1. Open `/profile/edit` and update company details; save.
  2. As a client, open `/provider/:id` and `/company/:profileId`.
  3. Check services, ports, ratings, completed jobs and brochure links.
  4. Use the company profile header links (Fleet `/ship-owner`, Marketplace `/marketplace`, Analytics `/analytics`, help `/contact`, profile icon `/profile`) and confirm they navigate correctly for the appropriate role.
  5. Reload the map page and verify the lazy-loaded chunk loads (brief "Loading…" allowed) without console errors.
- **Expected result:** Public profile reflects persisted data only; rating/jobs come from real data; header links route to valid pages (role-protected links redirect appropriately for unauthorized roles); brochure downloads through the authorized endpoint; map loads on demand; no dead icons/links.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Remove synthetic profile/service/brochure data.

### C-08 — Role-restricted navigation and access

- **Test ID:** C-08
- **Priority:** P1
- **Required account role:** Provider, supplier, client, anonymous (separate sessions)
- **Preconditions:** One synthetic account of each role exists; disposable environment.
- **Steps:**
  1. As provider, try `/supplier-dashboard`, `/supplier/add-listing`, `/ship-owner`, `/orders` directly by URL.
  2. As supplier, try `/provider-dashboard`, `/provider/services`, `/add-service`, `/ship-owner`.
  3. As client, try `/provider-dashboard`, `/submit-quotation`, `/my-quotations`.
  4. While anonymous, try `/provider-dashboard`, `/marketplace`, `/jobs`, `/admin`.
  5. Check navigation menus/sidebars show only role-appropriate destinations.
- **Expected result:** Unauthorized role routes redirect or show a clear denial without leaking other-role data; anonymous access redirects to login; admin routes require the separate admin session; sidebars/menus do not show dead placeholder links; legitimate role routes remain reachable.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Log out and clear cookies/localStorage; delete synthetic accounts at the end of the run.

---

## D. Admin

> Admin uses a separate admin login (`/admin/login`) and admin JWT/cookie. Use a synthetic admin account created only in the disposable environment.

### D-01 — Admin login and logout

- **Test ID:** D-01
- **Priority:** P1
- **Required account role:** Synthetic admin
- **Preconditions:** Disposable environment; synthetic admin account; admin login route available.
- **Steps:**
  1. Open `/admin/login` and sign in with valid admin credentials.
  2. Verify `/admin` loads and `/admin/auth/me` returns the admin.
  3. Open `/admin` while logged in as a normal client in the same browser profile (separate session/cookie expectations) and verify admin routes are not accessible.
  4. Log out via the admin logout control (`POST /admin/auth/logout`).
  5. Try opening `/admin` again.
  6. Enter a wrong password repeatedly to check rate limiting/lockout responses.
- **Expected result:** Admin login sets the admin session only on success; normal user sessions do not grant admin access; logout clears the admin session; `/admin` redirects to `/admin/login` when unauthenticated; wrong credentials return generic errors and are rate-limited; no tokens/credentials appear in logs.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Clear admin cookies; reset admin login rate-limit rows in disposable DB if needed.

### D-02 — Vendor verification review

- **Test ID:** D-02
- **Priority:** P1
- **Required account role:** Admin + supplier/provider with pending verification
- **Preconditions:** A synthetic vendor has submitted profile/documents for verification; admin logged in.
- **Steps:**
  1. Open `/admin/verification` (client queue) and `/admin/vendors` (vendor queue).
  2. Open the pending vendor's detail; verify profile data and documents shown match the test submissions.
  3. Approve the vendor via the real action (`POST /admin/verification/providers/{profile_id}/action`).
  4. Repeat with another vendor and reject with a reason.
  5. Return to the vendor accounts and check the visible status and listing permissions.
- **Expected result:** Queues show real pending items only; detail view loads real data; approve/reject updates status, records audit data where implemented, and informs the vendor; rejection reason is visible to the vendor; no false success on API error; action is admin-only.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic verification/audit rows; reset test vendor status in disposable DB.

### D-03 — Document review (verification and identity documents)

- **Test ID:** D-03
- **Priority:** P1
- **Required account role:** Admin + owner account with pending documents
- **Preconditions:** Pending document(s) uploaded by a synthetic user; admin logged in.
- **Steps:**
  1. Open `/admin/documents` and locate the pending document.
  2. Download/open the document through the admin file endpoint; verify content type and integrity.
  3. Approve the document (`PUT /documents/{document_id}/verify` or admin verification action as routed).
  4. Repeat with another document and reject it with a reason where supported.
  5. Check owner-side `/verification`/`/documents/me` status and rejection reason.
  6. Try opening the admin document file endpoint as a normal user (expect denial).
- **Expected result:** Admin sees pending queue with accurate metadata; admin-only file download works; approve/reject updates status and owner view; rejection reason is shown; non-admin cannot download admin/private files; audit entries created where implemented; no secret file path/bucket leaks in responses.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic documents/objects/verification rows; reset owner verification state.

### D-04 — Payment approval and rejection (subscriptions)

- **Test ID:** D-04
- **Priority:** P1
- **Required account role:** Admin + clients with pending subscription payments
- **Preconditions:** Two synthetic clients submitted subscription payments with receipts (A-06), one to approve and one to reject.
- **Steps:**
  1. Open `/admin/payments`; verify both pending payments and receipt availability.
  2. Download each receipt via admin endpoint and verify it matches the uploaded file.
  3. Approve payment 1 (`POST /admin/payments/{id}/approve`).
  4. Reject payment 2 with a reason (`POST /admin/payments/{id}/reject`).
  5. Verify clients' `/payments/my`, `/subscription/status`, `/access/status` and passes.
  6. Try approving the same payment twice (expect idempotency/conflict handling per backend).
- **Expected result:** Pending queue is accurate; admin receipt access is authorized and private; approval issues the correct plan passes and updates access/status; rejection records reason and does not issue passes; repeat approval does not double-issue; actions are audited where implemented; no secret/URL leakage.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic payments/receipts/objects/pass/audit rows; reset client entitlements.

### D-05 — Listing-fee and profile-visibility payment review

- **Test ID:** D-05
- **Priority:** P1
- **Required account role:** Admin + supplier/provider with pending fee/visibility submissions
- **Preconditions:** At least one pending listing fee (B-06) and one pending profile visibility payment (B-09) exist with receipts.
- **Steps:**
  1. Open `/admin/listing-fees` and `/admin/profile-visibility`.
  2. Open each pending item and view/download the receipt as admin.
  3. Approve one listing fee and reject another with a reason; approve/reject a profile visibility payment.
  4. Verify the vendor/company views update (listing fee status, marketplace/profile visibility, receipt availability).
  5. Try an admin action on an already-decided item to check conflict handling.
- **Expected result:** Admin queues show real pending items; receipts are readable only by owner/admin; approval/rejection updates status, eligibility/visibility and vendor-visible reasons; duplicate actions do not corrupt state; audit rows recorded where implemented.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic fee/visibility records, receipts, objects and audit rows; reset listing/profile state.

### D-06 — User management and account review (read-only scope)

- **Test ID:** D-06
- **Priority:** P2
- **Required account role:** Admin
- **Preconditions:** Several synthetic accounts across client/supplier/provider roles exist.
- **Steps:**
  1. Open `/admin/profiles`, `/admin/accounts`, `/admin/overview` and `/admin/marketplace-services`.
  2. Search/filter accounts; open a profile detail.
  3. Verify displayed data matches synthetic DB records and onboarding states.
  4. Check for any account management actions actually available.
  - Note: role change, password reset on behalf and delete-account endpoints/UI were **not found** in local source review; record as unavailable unless present at execution.
- **Expected result:** Read-only views show accurate profiles/accounts/onboarding status; no PII beyond intended admin views; no broken buttons claim unavailable actions; any action present works against a real endpoint and is admin-only; gaps are recorded as owner decisions.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic profiles/accounts and related rows in disposable DB.

### D-07 — Support tickets (admin side) — UNAVAILABLE

- **Test ID:** D-07
- **Priority:** P1
- **Required account role:** Admin (for review) + public/user (for submission)
- **Preconditions:** Disposable environment; admin logged in.
- **Steps:**
  1. Submit a support ticket via the in-app support form (`POST /support/tickets`) and a contact enquiry via the public contact form (`POST /support/contact`), using synthetic content.
  2. Verify submission returns an honest success response and stores the ticket in `support_tickets` (where applicable).
  3. Look for an admin screen or API to list, read and respond to tickets.
  4. Record what exists and what is missing.
- **Expected result:** **Currently unavailable:** no admin ticket list/detail/reply API or admin UI was found. Submission and persistence only should be verified; the missing admin workflow must be recorded as a launch gap and owner decision, not faked.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked (Unavailable — record gap)
- **Cleanup:** Delete synthetic support ticket rows; clear test mailbox.

### D-08 — Audit history viewing — UNAVAILABLE

- **Test ID:** D-08
- **Priority:** P2
- **Required account role:** Admin
- **Preconditions:** Some moderation/payment actions have been performed in the disposable environment.
- **Steps:**
  1. Look for an admin UI or API route to view `moderation_audit_logs` and `payment_audit_logs`.
  2. Check admin navigation for an audit history page.
  3. If no UI/API exists, inspect the tables read-only in the disposable DB only to confirm rows are being written by the tested actions.
  4. Record the gap.
- **Expected result:** **Currently unavailable:** tables exist and may receive audit rows, but no read API/UI was found. Record the missing visibility as a gap/owner decision; do not fabricate an audit viewer.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked (Unavailable — record gap)
- **Cleanup:** Leave disposable DB audit rows for inspection until environment teardown.

### D-09 — Company identity verification review

- **Test ID:** D-09
- **Priority:** P2
- **Required account role:** Admin + provider/supplier with submitted identity verification
- **Preconditions:** Synthetic company identity verification submitted (B-03/C-02); admin logged in; API/UI coverage confirmed.
- **Steps:**
  1. Open the admin identity verification screen (if present) or use the admin API routes from the disposable test client.
  2. Review the submitted details and linked documents.
  3. Approve one verification and reject another with a reason via the real action endpoint.
  4. Verify the owner sees the result/reason.
  5. Verify non-admin access is denied.
- **Expected result:** Review actions work through implemented API; linked documents are readable only by admin/owner; status/reason reflected on the vendor side; audit written where implemented. If no UI exists for this API yet, record the UI gap and do not claim the admin screen works.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic identity verification/document links and reset status.

### D-10 — Marketplace listing moderation

- **Test ID:** D-10
- **Priority:** P1
- **Required account role:** Admin + supplier/provider with pending listings
- **Preconditions:** Pending supply and service listings submitted (B-05/C-03); admin logged in.
- **Steps:**
  1. Open `/admin/moderation`; confirm pending supply/service listings appear.
  2. Approve one listing and reject another with a reason via the real moderation action (`POST /admin/moderation/{kind}/{listing_id}`).
  3. Verify the vendor sees status/reason and approved listings appear in the marketplace.
  4. Verify an unauthenticated/normal user cannot call the moderation endpoint.
- **Expected result:** Moderation queue is accurate; approve publishes to marketplace; reject keeps it hidden and shows a reason; status is reflected on the vendor side; admin-only authorization enforced; no fake counts/stats.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete synthetic listings/moderation/audit rows and related objects.

---

## E. General (cross-cutting)

### E-01 — Session expiry and refresh

- **Test ID:** E-01
- **Priority:** P1
- **Required account role:** Client + admin (separate checks)
- **Preconditions:** Disposable environment where short token lifetimes can be set without touching production; synthetic verified accounts; note defaults: user access 1440 min, admin access 30 min, refresh/session cookie behavior configured by backend.
- **Steps:**
  1. In the disposable environment only, set short access/refresh lifetimes (or wait for the configured expiry).
  2. Log in as a user; wait past access expiry and perform an authenticated action; observe refresh or redirect to login.
  3. Log in as admin; wait past the 30-minute (or shortened) admin expiry; verify admin action requires re-login and refresh does not bypass admin session revocation.
  4. Log out and attempt to reuse cookies.
- **Expected result:** Expired access tokens are rejected; refresh follows backend session rules; admin expiry is enforced; logout/revocation invalidates session immediately; expired sessions redirect to login with a clear message; no token leakage or indefinite session.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Restore normal lifetimes; clear cookies; delete synthetic sessions.

### E-02 — Cross-device login behaviour

- **Test ID:** E-02
- **Priority:** P2
- **Required account role:** Verified user
- **Preconditions:** One synthetic verified account; two separate browser profiles/devices.
- **Steps:**
  1. Log in on device/browser A.
  2. Log in with the same account on device/browser B.
  3. Perform a read action on both and confirm both work or fail per implemented policy.
  4. Log out on A; check whether B remains logged in per implemented refresh-session behavior.
  5. Reset password from A; check B's session behavior.
- **Expected result:** Record the actual implemented multi-device policy accurately; sessions do not leak between accounts; logout/reset revocation matches backend behavior; no unexpected token exposure; if behavior differs from desired policy, record as owner decision.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Log out both profiles; clear cookies; delete synthetic sessions.

### E-03 — Multiple browser tabs

- **Test ID:** E-03
- **Priority:** P2
- **Required account role:** Verified user
- **Preconditions:** Logged-in synthetic user; two tabs of the same origin open.
- **Steps:**
  1. Open two tabs on authenticated pages.
  2. Perform a save/upload in tab A; check tab B refresh behavior and CSRF headers/cookies.
  3. Log out in tab A; interact in tab B (fetch/action).
  4. Log in again in tab B; check tab A behavior.
- **Expected result:** Both tabs can perform valid authenticated actions with CSRF token; after logout, protected actions fail/redirect rather than showing stale private data; no CSRF 403 on normal actions; login refresh works; no console errors caused by stale state.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Clear cookies/storage; delete synthetic test data created.

### E-04 — Persistent file retrieval after deployment

- **Test ID:** E-04
- **Priority:** P1
- **Required account role:** Synthetic owner + admin
- **Preconditions:** Staging/disposable environment using **s3/Supabase Storage** (never production); uploaded test document, brochure, and receipt; ability to trigger a backend redeploy in staging.
- **Steps:**
  1. Upload a test verification document, company brochure and payment receipt; record keys/metadata only as allowed (no secrets).
  2. Trigger a backend redeploy in the staging environment (no data migration changes; do not alter production).
  3. After readiness (`/health/ready` 200), download each file through owner and admin endpoints.
  4. Compare content/size/type with the uploaded originals.
  5. Confirm `STORAGE_BACKEND=s3` in the environment (never local in production).
- **Expected result:** All uploaded files survive the redeploy and open correctly through authorized endpoints; no file is stored on the ephemeral container filesystem; private authorization still enforced; storage keys still match DB rows; no public bucket access.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Delete test objects/metadata in staging; remove test accounts.

### E-05 — Transactional emails

- **Test ID:** E-05
- **Priority:** P1
- **Required account role:** Public/new user + verified user + admin (for support notification if applicable)
- **Preconditions:** Test email delivery configured with mock/console/captured sink, or an owner-approved controlled test mailbox; **do not send real emails** otherwise.
- **Steps:**
  1. Trigger each implemented transactional email: registration verification, resend verification, password reset, and support/contact notification (where implemented).
  2. Inspect captured messages: sender (`EMAIL_FROM`), subject/body, link URLs and expiry guidance.
  3. Verify links use `FRONTEND_URL` and point to working frontend routes.
  4. Verify no password, token, secret or PII appears in backend logs.
  5. Verify a failed email provider call produces an honest error/recovery path without claiming delivery success.
- **Expected result:** Emails are composed with the configured sender/backend; verification and reset links use `FRONTEND_URL`; support/contact routing uses configured inboxes; no real emails are sent during testing; logs do not contain credentials or message secrets; failure surfaces honestly.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Clear captured mailbox; delete synthetic token rows; reset rate-limit rows.

### E-06 — Mobile and responsive usability

- **Test ID:** E-06
- **Priority:** P1
- **Required account role:** Public + verified user (dashboards)
- **Preconditions:** Disposable frontend build/preview; real browser at 320, 375, 390, 768, 1024 and 1440 px CSS widths.
- **Steps:**
  1. At each width, first visit the landing page with empty localStorage so the consent banner appears.
  2. Check the consent banner fits without overlapping footer links or primary controls; scroll to the footer and confirm links/buttons are clickable above the banner.
  3. Complete acceptance; verify the banner disappears and consent persists after reload.
  4. Check horizontal overflow (`document.documentElement.scrollWidth <= innerWidth`) on landing, login, register, pricing, terms/vendor agreement, marketplace, and dashboard pages.
  5. Open the demo request/contact modal and verify it fits and is usable; close it via keyboard and pointer.
  6. Log in with a synthetic account and check sidebar/drawer, header, profile edit form, document upload form, and key action buttons at mobile and tablet widths.
  7. Tab through consent and key forms; verify visible focus indicators.
  8. Check browser console for unexpected errors on each route.
- **Expected result:** No horizontal overflow at any target width; consent banner never blocks footer links/controls and can be read/accepted by keyboard and pointer; footer remains reachable; modals fit and close; navigation and forms remain usable; focus is visible; no unexpected console errors; branding preserved.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Clear localStorage/cookies; close browser profiles; delete synthetic test data.

### E-07 — Error messages and recovery

- **Test ID:** E-07
- **Priority:** P1
- **Required account role:** Public + verified user
- **Preconditions:** Disposable environment; test data for error cases.
- **Steps:**
  1. Submit invalid login, duplicate registration, mismatched passwords, expired/invalid verification or reset token.
  2. Upload an unsupported or oversized document/receipt and a corrupt file with a valid extension.
  3. Trigger rate limits (e.g. repeated password-reset requests) in the disposable environment.
  4. Simulate API outage in the disposable frontend (wrong API URL or blocked network) and retry a load/save.
  5. Check messages shown on forms/pages and network errors.
- **Expected result:** Errors are clear, accurate and actionable; no success confirmation on failure; no secrets, stack traces, SQL, bucket names or PII in responses/UI; rate limits return clear 429 messaging; retry works after recovery; form data is not silently lost where recoverable.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Clear rate-limit rows; remove test files; restore test config.

### E-08 — Role-appropriate navigation and access

- **Test ID:** E-08
- **Priority:** P1
- **Required account role:** Anonymous, client, supplier, provider, admin (separate sessions)
- **Preconditions:** Synthetic accounts for all roles; disposable environment.
- **Steps:**
  1. For each role, list visible navigation/sidebar links and open each one.
  2. Check footer and header links on public pages (Terms, Pricing, About, Contact, Services, Vendor Agreement, Login, Register, Marketplace as appropriate).
  3. Verify no dead links (`href="#"` that does nothing), placeholder routes, or buttons without handlers on reachable pages.
  4. Verify each dashboard only exposes its own role's main sections; shared routes work for allowed roles.
  5. Verify admin console uses its own navigation and does not appear in user menus.
- **Expected result:** Navigation is complete for implemented features and role-appropriate; every visible link/button has a real destination or handler; role-restricted routes enforce access server-side and client-side; unavailable features are labelled honestly, not linked to dead controls.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Log out all roles; clear storage; delete synthetic accounts after the test run.

### E-09 — Consent banner, terms readability and persistence

- **Test ID:** E-09
- **Priority:** P1
- **Required account role:** Anonymous first-time visitor
- **Preconditions:** Clean browser profile/localStorage; disposable frontend build with the consent banner enabled.
- **Steps:**
  1. Visit `/` as a first-time visitor; confirm the consent banner appears and the Terms link opens `/terms` in a readable form without being obstructed.
  2. At 320px/375px/390px/768px/1024px/1440px, scroll to the footer and activate footer links and primary page controls while the banner is visible.
  3. Tab through the banner controls; confirm visible focus and that Accept cannot be triggered accidentally without a clear control.
  4. Accept the terms; reload and reopen the site in a new tab; confirm the banner stays dismissed and persistence remains as designed.
  5. Clear site storage and confirm the banner returns.
- **Expected result:** Banner does not overlap footer links or block controls; terms are readable before acceptance; content has bottom clearance while the banner is shown; keyboard focus is visible; acceptance persists in the existing storage key; clearing storage restores the first-time state; no horizontal overflow at any target width.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Clear localStorage/cookies; reset browser profile.

### E-10 — Public demo/contact enquiry submission and recovery

- **Test ID:** E-10
- **Priority:** P2
- **Required account role:** Anonymous visitor
- **Preconditions:** Disposable environment with mock/captured email; public contact/demo form reachable (`/contact` and/or demo request modal on landing); synthetic details only.
- **Steps:**
  1. Open the landing demo request modal or `/contact`; check it is usable at mobile and desktop widths and closes with Escape/close control.
  2. Submit with missing/invalid fields to check validation.
  3. Submit a valid synthetic enquiry (`POST /support/contact` or the routed demo endpoint).
  4. Verify the captured notification/test inbox and UI confirmation.
  5. Simulate an API failure and submit again; verify error shown and retry works.
- **Expected result:** Validation blocks invalid input; valid submission reaches the configured contact inbox in the test environment; success message appears only after a real successful response; no real emails are sent; no PII/secrets in logs; modal/form works on mobile without overflow; closing/reopening behaves correctly.
- **Actual result:** _To be filled during execution_
- **Pass/fail:** ☐ Pass ☐ Fail ☐ Blocked
- **Cleanup:** Clear captured mailbox; delete synthetic contact/ticket rows; clear rate-limit rows.

---

## Execution record template

| Field | Value |
|---|---|
| Build commit SHA | |
| Frontend build ID / backend image digest | |
| Environment (staging/disposable) and URLs | |
| Alembic revision (`alembic current`) | |
| Database backup/PITR verified before run? | |
| Tester(s) and date/time | |
| Total cases / Pass / Fail / Blocked | |
| Failures with severity and evidence links (no secrets) | |
| Gaps confirmed (D-07, D-08, job reports, read-only user management, etc.) | |
| Owner decisions required | |
| Sign-off | |

## Notes on test data and safety

- Use clean synthetic accounts per role and record their synthetic IDs in
  the disposable environment only.
- Upload only safe test files (no real identity documents, no real bank
  receipts, no personal data).
- Never paste cookies, JWT tokens, storage keys, passwords, bank details or
  real email content into reports or chat.
- If a case fails, keep the environment in a safe state, record the exact
  request/response status (redacted), and continue only with cases that do not
  depend on the failed precondition.
- Retest all failed/blocked cases after fixes in a fresh disposable
  environment before launch sign-off.
