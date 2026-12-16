# Proposed service taxonomy (backward-compatible)

Design for expanding the service catalogue while meeting four constraints:

1. Overlaps are reviewed before any consolidation, rename or retention decision.
2. All 48 additional entries are retained — none deleted, none hidden.
3. All 19 production category IDs and their four original groupings are
   preserved.
4. The direction is backward compatibility.

**Analysis only.** Nothing in this document has been applied: no schema change,
no migration, no seed change, no code change, no category renamed, merged or
deleted. Every DDL and code item below is a proposal for approval.

---

## 1. The central problem with a single `category_group` column

`service_categories.category_group` currently carries **two different
vocabularies at once**. Production rows use four broad groups
(`Cleaning`, `Inspections`, `Marine Operations`, `Repairs`); the catalogue's own
grouping uses eleven, several of which are near-synonyms of each other
(`Inspection & Survey` vs `Inspections & Surveys`, `Repairs & Maintenance` vs
`Ship Repair & Services`).

Because the seeded catalogue assigns the *new* group to rows that already exist
in production, simply running the seed today would overwrite the four legacy
group values — which is exactly what constraint 3 forbids. A single column
cannot serve both a historical meaning and a new one; the design must separate
them.

**Proposal: keep `category_group` exactly as it is, and add a canonical axis
beside it.** No existing value is rewritten, so the legacy grouping survives by
construction rather than by promise.

---

## 2. Target model

### Columns

| Column | Type | Meaning |
|---|---|---|
| `id` | uuid | Unchanged. The 19 production IDs are preserved. |
| `name` | varchar unique | Unchanged. |
| `category_group` | varchar NOT NULL | **Frozen legacy vocabulary.** For the 19 production rows it keeps its original value (`Cleaning` / `Inspections` / `Marine Operations` / `Repairs`). For the 48 additions it holds the current catalogue group (they have no legacy value). No row's existing value is modified. |
| `canonical_group` | varchar NOT NULL (new) | The single forward-looking grouping used by all new UI, filters and reporting. Populated for all 67. |
| `origin` | varchar(16) NOT NULL DEFAULT `'catalogue'` (new) | `'legacy'` for the 19 production rows, `'catalogue'` for the 48 additions. Lets admins and reports separate inherited data from new data without parsing names. |

Optional, only if name-level aliasing is wanted later:

| Object | Purpose |
|---|---|
| `service_category_aliases(category_id, alias, source)` | Maps alternative spellings/near-duplicates to the surviving row for search and Excel import. |
| `legacy_group_map(legacy_group, canonical_group)` | Coarse four-row mapping when a caller wants legacy→canonical expansion instead of exact legacy matching. |

Names must not be treated as identifiers: services link to categories **by
name** (`_category_lookup` in `app/routers/marketplace.py` keys on
`name.strip().lower()`), which is why renaming a legacy row is riskier than it
looks and is not proposed.

---

## 3. Recommended canonical structure — 9 groups

The eleven current groups are consolidated into nine by merging the exact
near-synonym pairs only. No row is removed and no row changes its legacy
`category_group`.

| Canonical group | Rows | Absorbs |
|---|---|---|
| **Ship Repair & Maintenance** | 15 | `Ship Repair & Services` + `Repairs & Maintenance` |
| **Hull & Underwater** | 6 | `Hull & Underwater` (+ `Underwater Hull Services`) |
| **Inspections & Surveys** | 12 | `Inspection & Survey` + `Inspections & Surveys` |
| **Cleaning, Tank & Fumigation** | 6 | `Cleaning` rows + fumigation |
| **Marine Safety & Appliances** | 8 | `Marine Safety & Appliances` |
| **HVAC & Refrigeration** | 5 | `HVAC & Refrigeration` + A/C and reefer rows |
| **Fuel & Bunkering** | 5 | `Fuel and Bunkering` + bunker rows parked in cleaning |
| **Port, Logistics & Security** | 6 | `Security & Logistics` + launch/STS/security rows |
| **General Marine Services** | 4 | cargo gear, cranes, garbage, fresh water |
| **Total** | **67** | |

### Full assignment

**Ship Repair & Maintenance (15)**
Machinery Repairs · Machinery & Deck Repair · Workshop Repairs · General Ship
Repairs · Main Engine Overhaul · Propeller & Shaft Alignment · Steel & Pipe Line
Fabrication Works · Steel & Pipeline Fabrication · Hydraulic Repairs ·
Electrical Repairs · Electronic Equipment Repairs · Electronic Equipment Repairs
& Service · Motor Rewinding · Approved Service Technician · Magnetic Compass
Adjustments

**Hull & Underwater (6)**
Underwater Hull Cleaning · Underwater Hull Services · Underwater Inspection
(UWILD) · Propeller Polishing · Cathodic Protection Servicing · Cathodic
Protection and MGS

**Inspections & Surveys (12)**
BIS Survey · IRS Survey · BIS and IRS Surveys · BIS & IRS Class Surveys · Cargo
Survey · Draft Survey · Draft & Cargo Survey · Dry Cargo & Bulk Survey · Vessel
Inspection · Vessel Inspections · 3rd Party Inspections · Chemical & Gas Tanker
Inspection

**Cleaning, Tank & Fumigation (6)**
General Cleaning · General Cleaning Services · Cargo Tank Cleaning · Cargo Tank
Cleaning Expertise · Deslopping and Desludging Services · Fumigation &
Disinfecting Services

**Marine Safety & Appliances (8)**
Lifeboat Services · Lifeboat & Rescue Boat Services · Rescue Boat Maintenance ·
Life Saving Appliances Servicing · Lifeboat & FFA Appliance Servicing · Fire
Fighting Appliance Servicing · Fire Fighting Appliances Servicing · Fire Safety
Inspection

**HVAC & Refrigeration (5)**
A/C Repairs · A/C Reefer Container Repairs · A/C / Cooler Repairs of Reefer
Containers · Reefer Container Maintenance · Shipboard HVAC & Chiller Servicing

**Fuel & Bunkering (5)**
Bunker Testing · Bunker Testing – Accredited Labs · Bunker Fuel Quality Survey ·
Bunker Suppliers · Bunker Delivery & Tank Calibration

**Port, Logistics & Security (6)**
Launch Boat & Ferry Service · Launch Boat & Ferry Service Provider · STS Service ·
STS Service Providers · STS (Ship-to-Ship) Transfer Logistics · Ship Security
Services

**General Marine Services (4)**
Cargo Gear Services · Crane Lifting Services · Garbage Disposal Services · Fresh
Water Supply

Nothing in this table is a merge of two rows: near-duplicates stay as separate
rows until a decision in `CATEGORY_DECISION_REGISTER.md` says otherwise. The
table only decides **which heading they appear under**.

---

## 4. Preserving the four legacy groupings

The 19 production rows keep their stored `category_group` untouched. Their
canonical placement is a separate mapping (`canonical_group`), so history is
never overwritten:

| # | Legacy row | Legacy `category_group` (preserved) | Proposed `canonical_group` |
|---|---|---|---|
| 1 | Cargo Tank Cleaning | Cleaning | Cleaning, Tank & Fumigation |
| 2 | General Cleaning | Cleaning | Cleaning, Tank & Fumigation |
| 3 | BIS Survey | Inspections | Inspections & Surveys |
| 4 | Cargo Survey | Inspections | Inspections & Surveys |
| 5 | Draft Survey | Inspections | Inspections & Surveys |
| 6 | IRS Survey | Inspections | Inspections & Surveys |
| 7 | Vessel Inspection | Inspections | Inspections & Surveys |
| 8 | Bunker Testing | Marine Operations | Fuel & Bunkering |
| 9 | Cargo Gear Services | Marine Operations | General Marine Services |
| 10 | Fire Fighting Appliance Servicing | Marine Operations | Marine Safety & Appliances |
| 11 | Fresh Water Supply | Marine Operations | General Marine Services |
| 12 | Lifeboat Services | Marine Operations | Marine Safety & Appliances |
| 13 | Ship Security Services | Marine Operations | Port, Logistics & Security |
| 14 | STS Service | Marine Operations | Port, Logistics & Security |
| 15 | A/C Reefer Container Repairs | Repairs | HVAC & Refrigeration |
| 16 | Electrical Repairs | Repairs | Ship Repair & Maintenance |
| 17 | Electronic Equipment Repairs | Repairs | Ship Repair & Maintenance |
| 18 | Hydraulic Repairs | Repairs | Ship Repair & Maintenance |
| 19 | Motor Rewinding | Repairs | Ship Repair & Maintenance |

Note that `Marine Operations` and `Repairs` are **not** 1:1 with any canonical
group (they fan out to five and two respectively). That is precisely why the
mapping must be per row, and why old filters should match `category_group`
exactly rather than attempt a group-level translation.

---

## 5. How old and new filters coexist

Two query parameters, two vocabularies, one table:

| Caller | Parameter | Matching rule | Result |
|---|---|---|---|
| Existing frontend / bookmarks / admin | `category_group=<legacy value>` | `WHERE category_group = :value` (unchanged today's behaviour) | Exactly the legacy rows, e.g. `Marine Operations` → 7 rows |
| New UI | `group=<canonical value>` | `WHERE canonical_group = :value` | All rows in that canonical group, legacy and additions together |
| Transitional opt-in | `category_group=<legacy>&include_equivalent=true` | expands legacy → canonical via `legacy_group_map` | Legacy rows plus their canonical siblings |

Rules that keep this honest:

* `category_group` continues to mean "the value stored in 2026", never a
  computed alias. No request silently reinterprets it.
* `canonical_group` is the only axis new screens may use.
* Unknown values return an empty result, not an error — so an old bookmark
  behaves exactly as it does today.
* Responses should include both fields for a transition period, so a client can
  migrate without a flag day.

---

## 6. Schema changes required (proposal only)

One additive Alembic revision, no data rewrite:

```sql
ALTER TABLE service_categories ADD COLUMN canonical_group varchar(64);
ALTER TABLE service_categories ADD COLUMN origin varchar(16) NOT NULL DEFAULT 'catalogue';

-- backfill canonical_group for all 67 rows from a constant map
-- (cannot be expressed as a single CASE with 11+4 inputs without becoming
--  unreadable; use an explicit VALUES list in the migration)
UPDATE service_categories SET origin = 'legacy' WHERE name IN ( …19 names… );

ALTER TABLE service_categories ALTER COLUMN canonical_group SET NOT NULL;
CREATE INDEX ix_service_categories_canonical_group ON service_categories (canonical_group);
```

Constraint: the revision must **not** touch `category_group`, and must run
after the catalogue seed so the 67 rows exist. It is additive and reversible
(drop the two columns and the index).

---

## 7. Application changes required

| File | Change |
|---|---|
| `app/models/service_category.py` | Add `canonical_group`, `origin`; optional relationship to aliases |
| `app/service_catalogue.py` | Add the canonical group to the catalogue tuple structure (single source of truth for both seed and mapping) |
| `app/seed_services.py` | **Critical:** stop overwriting `category_group` on match (`row.category_group = group`). Write `canonical_group` instead, and only set `category_group` when *creating* a row. Without this, every seed run destroys the four legacy groupings. |
| `app/routers/service_categories.py` | `/grouped` uses `canonical_group`; add `?vocabulary=legacy|canonical`; keep the legacy shape available |
| `app/routers/marketplace.py` | Card `category` from `canonical_group`; `category_group` filter keeps matching the stored column; add `group=` for canonical |
| `app/services/request_service.py` | `service_group` resolves against `canonical_group` when given a canonical value; legacy values keep exact matching |
| `app/services/vendor_taxonomy_service.py` | Provider taxonomy sidebar is built from `category_group` (line ~87). Decide whether companies are grouped by canonical or legacy — this is the one place a choice changes what vendors see |
| `app/services/profile_excel_import.py` | Dropdowns already skip `LEGACY_SERVICE_NAMES`; extend the same treatment to near-duplicate additions once decided |
| `tests/test_migrations.py::test_head_seeds_the_canonical_service_catalogue` | Asserts `(name, category_group)` pairs equal the catalogue. If legacy rows keep their own `category_group`, this assertion **must** move to `canonical_group` |
| New migration | The additive revision above |

Data-copy tooling (`ops/legacy_migration/migrate_legacy.py`) also needs a
decision: it currently matches `service_categories` by name and keeps the seeded
row, which discards the legacy ID. Preserving IDs means either inserting the 19
rows before the seed runs, or updating the seeded row's `id` to the legacy value
(safe: nothing references `service_categories.id`). **This is an open
sequencing question, not a detail** — and it is why
`--accept-catalogue-regrouping` must stay off until it is answered.

---

## 8. Risks by surface

| Surface | Risk | Mitigation |
|---|---|---|
| **Marketplace listings** | Card "category" label changes if it switches to `canonical_group`. Production currently has **no `services` table and no listings**, so no listing can be orphaned today — the risk arrives with the first listing. | Switch card label only after listings exist in staging; keep legacy field in the response |
| **Service filters** | Saved/bookmarked `category_group` values must keep returning the same rows. A canonical rewrite of the column would silently return zero results. | Never rewrite `category_group`; add `group=` instead |
| **Admin screens** | `MarketplaceServices.tsx` builds its filter list from `/marketplace/category-groups`; if that endpoint switches vocabularies, admin filters change under admins. | Add `?vocabulary=` and default to legacy for one release |
| **Procurement requests** | `service_requests.service_type` is free text and already fails to match a category for 3 of 4 production rows (`Hull Inspection`, `Engine Repair`). Group filters will stay unreliable regardless of taxonomy. | Do not present group filtering as authoritative; consider normalising `service_type` separately (out of scope here) |
| **Historical reporting** | Any report grouping by `category_group` breaks permanently if the column is rewritten. | The proposed model never rewrites it; reports keep working and can opt into `canonical_group` |
| **Vendor taxonomy sidebar** | Built from `category_group`; vendors see the 4 legacy headings plus additions unless a choice is made. | Explicit decision: canonical for display, legacy only in admin/reporting |
| **Seed idempotency** | `seed_services.py` overwrites `category_group`; a single run post-cutover would erase the preserved groupings. | Required code change (§7); add a test asserting legacy groups survive a seed run |
| **Schema/test coupling** | The catalogue parity test asserts on `category_group` and will fail once legacy rows keep old groups. | Move the assertion to `canonical_group` (and keep a separate assertion that legacy values are unchanged) |
| **Near-duplicate names** | 16 additions duplicate an existing concept; pickers will show both. | Alias/consolidation decisions from the register; searches can map aliases without deleting rows |

---

## 9. Phased path (when approved)

1. **Decide** the register's 7 open questions (no code).
2. **Add columns** (`canonical_group`, `origin`) and backfill — additive,
   reversible, touches no existing value.
3. **Settle the copy sequencing** so the 19 production IDs and legacy groups are
   what end up in the database.
4. **Point new UI at `canonical_group`**, keep legacy parameters working.
5. **Consolidate duplicates** only after the business picks survivors; each
   consolidation becomes an alias, not a deletion.

---

## 10. Decisions required before any implementation

1. Approve the 9-group canonical structure (and the two merges that create it:
   repair groups, survey groups).
2. Confirm `category_group` stays frozen as the historical value, with
   `canonical_group` as the forward axis.
3. Choose the copy sequencing that preserves the 19 IDs (insert-before-seed vs
   update seeded id).
4. Resolve the 15 consolidate candidates in the register (which spelling
   survives).
5. Resolve the 17 clarification items, especially: whether provider-role rows
   (`Bunker Suppliers`, `STS Service Providers`, `Launch Boat … Provider`,
   `Approved Service Technician`) belong in a service taxonomy at all.
6. Decide whether the vendor taxonomy sidebar shows canonical or legacy groups.
7. Accept that `tests/test_migrations.py` assertions must move to
   `canonical_group`.
