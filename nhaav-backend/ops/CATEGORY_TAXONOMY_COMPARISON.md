# Service category taxonomy comparison

Production legacy `service_categories` vs the 67-row catalogue seeded by the
migration chain.

**Sources (read-only).** Legacy rows come from `backups/nhaav-prod.dump`,
restored into a disposable PostgreSQL 17 container. The new taxonomy comes from
`app/service_catalogue.py` (`SERVICE_CATALOGUE`) and was confirmed against a
database migrated to head (`nhaav_verify`, 67 rows). Nothing was modified, no
migration was run against production, `--accept-catalogue-regrouping` was not
used, and no category was created, renamed or re-grouped.

---

## Headline findings

1. **All 19 legacy names already exist in the 67-row catalogue.** The copy never
   inserts a category from production — it always matches by name and keeps the
   seeded row. This is why the rehearsal showed `19 matched, 0 inserted`.
2. **All 19 legacy categories change group.** Not one keeps its old
   `category_group`.
3. **All 19 legacy IDs are lost** on that path: the seeded row wins, so the
   production UUID is discarded. No foreign key references
   `service_categories.id`, so nothing breaks, but identity is not preserved.
4. **The new catalogue is two taxonomies in one table.** The first 38 rows use
   four broad groups (`Ship Repair & Services`, `Inspections & Surveys`,
   `Cleaning / Port / Marine Support`, `General Ship Repairs / Marine
   Services`); the remaining 29 use seven narrower groups (`Repairs &
   Maintenance`, `Hull & Underwater`, `Inspection & Survey`, `Marine Safety &
   Appliances`, `HVAC & Refrigeration`, `Fuel and Bunkering`, `Security &
   Logistics`). Several group names are near-synonyms of each other
   (`Inspection & Survey` vs `Inspections & Surveys`; `Repairs & Maintenance`
   vs `Ship Repair & Services`), and several service names are duplicated in
   different groups.
5. **Group assignment follows list membership, not service semantics.** Two
   near-identical services sit in different groups because they came from
   different lists — e.g. `Electronic Equipment Repairs` (Repairs &
   Maintenance) and `Electronic Equipment Repairs & Service` (Ship Repair &
   Services); `Fire Fighting Appliance Servicing` (General Ship Repairs) and
   `Fire Fighting Appliances Servicing` (same group but a separate concept from
   `Life Saving Appliances Servicing` in that same group).
6. **Every legacy group is fragmented except `Cleaning`.** `Marine Operations`
   scatters across five new groups; `Inspections` splits between two groups
   whose names differ only by an "s".

---

## A. Existing production taxonomy

`service_categories` has exactly three columns — `id uuid`, `name varchar`,
`category_group varchar`. There is no description, sort order, parent, slug or
active flag. All 19 rows:

| # | Name | `category_group` | `id` |
|---|------|------------------|------|
| 1 | Cargo Tank Cleaning | Cleaning | `fb79d3c0-4c37-4563-8859-cbe000db38d3` |
| 2 | General Cleaning | Cleaning | `19e22503-f9f0-4e1f-8aa8-ce5728b6b758` |
| 3 | BIS Survey | Inspections | `a2848490-eb46-4e94-864a-75201de687fb` |
| 4 | Cargo Survey | Inspections | `150deb66-15c1-4e30-924e-0c41451b26c0` |
| 5 | Draft Survey | Inspections | `24bc30fb-38af-46cd-91b6-6fceec853ef8` |
| 6 | IRS Survey | Inspections | `6651f6cc-c584-467f-9a4f-f8501dfffa3a` |
| 7 | Vessel Inspection | Inspections | `41bb1001-b168-44a7-b7d6-b9bea5ec14ed` |
| 8 | Bunker Testing | Marine Operations | `0df99ee4-bf17-4846-8017-393ae7f21a30` |
| 9 | Cargo Gear Services | Marine Operations | `c8c20765-21f0-4181-8a94-14d011b0034e` |
| 10 | Fire Fighting Appliance Servicing | Marine Operations | `36a04ada-c852-4cb8-a1cc-6145c5c0bc32` |
| 11 | Fresh Water Supply | Marine Operations | `afb3f3f0-9761-4559-b71c-305ac1dd8b74` |
| 12 | Lifeboat Services | Marine Operations | `8039d98e-d4f4-448a-b53b-c0f14d6e4fb1` |
| 13 | Ship Security Services | Marine Operations | `610dc993-fb79-4b12-967b-54f2f410080f` |
| 14 | STS Service | Marine Operations | `5decb87b-aa28-4378-ac85-cd7e1c9da235` |
| 15 | A/C Reefer Container Repairs | Repairs | `31cd0637-f2f7-4680-84b4-362ce86bf13b` |
| 16 | Electrical Repairs | Repairs | `b6ac5011-2014-4363-b7a3-f1b43a4acae3` |
| 17 | Electronic Equipment Repairs | Repairs | `850a2aa1-a9d2-4155-a9c4-c847c99af8d7` |
| 18 | Hydraulic Repairs | Repairs | `892ab05d-1a84-4dfd-aaf2-0d52ad66f241` |
| 19 | Motor Rewinding | Repairs | `bb5250c0-0a9f-497e-bd9a-60fd8a7e29ab` |

**Counts by old group**

| Old group | Count |
|-----------|-------|
| Cleaning | 2 |
| Inspections | 5 |
| Marine Operations | 7 |
| Repairs | 5 |
| **Total** | **19** |

---

## B. New taxonomy

11 groups, 67 names. `ServiceCategory` is **flat** — no parent, no subcategory,
no hierarchy column. Supplier/company profiles use a different taxonomy
(`VendorCategory` + `vendor_subcategories`, reached from
`Profile.primary_category_id`) that is unaffected by this comparison.

### Block 1 — the four broad groups (38 names)

**Ship Repair & Services (13)**
Machinery Repairs · Workshop Repairs · A/C Repairs · Hydraulic Repairs ·
Cathodic Protection and MGS · Motor Rewinding · A/C / Cooler Repairs of Reefer
Containers · Electrical Repairs · Electronic Equipment Repairs & Service ·
Approved Service Technician · Fumigation & Disinfecting Services · Underwater
Hull Services · Magnetic Compass Adjustments

**Inspections & Surveys (5)**
BIS and IRS Surveys · Cargo Survey · Draft Survey · Vessel Inspections ·
3rd Party Inspections

**Cleaning / Port / Marine Support (10)**
General Cleaning Services · Cargo Tank Cleaning Expertise · Deslopping and
Desludging Services · Bunker Suppliers · Bunker Testing – Accredited Labs ·
Launch Boat & Ferry Service Provider · Ship Security Services · STS Service
Providers · *General Cleaning* · *Cargo Tank Cleaning*
(*italic* = preserved legacy value)

**General Ship Repairs / Marine Services (10)**
General Ship Repairs · Steel & Pipe Line Fabrication Works · Lifeboat & Rescue
Boat Services · Cargo Gear Services · Life Saving Appliances Servicing · Fire
Fighting Appliances Servicing · *Fire Fighting Appliance Servicing* · Crane
Lifting Services · Garbage Disposal Services · Fresh Water Supply

### Block 2 — the seven narrower groups (29 names)

**Repairs & Maintenance (6)**
Main Engine Overhaul · Machinery & Deck Repair · Propeller & Shaft Alignment ·
Steel & Pipeline Fabrication · Electronic Equipment Repairs · A/C Reefer
Container Repairs

**Hull & Underwater (4)**
Underwater Hull Cleaning · Underwater Inspection (UWILD) · Propeller Polishing ·
Cathodic Protection Servicing

**Inspection & Survey (7)**
BIS & IRS Class Surveys · Dry Cargo & Bulk Survey · Draft & Cargo Survey ·
Chemical & Gas Tanker Inspection · *BIS Survey* · *IRS Survey* · *Vessel
Inspection*

**Marine Safety & Appliances (4)**
Lifeboat & FFA Appliance Servicing · Fire Safety Inspection · Rescue Boat
Maintenance · *Lifeboat Services*

**HVAC & Refrigeration (2)**
Reefer Container Maintenance · Shipboard HVAC & Chiller Servicing

**Fuel and Bunkering (3)**
Bunker Fuel Quality Survey · Bunker Delivery & Tank Calibration ·
*Bunker Testing*

**Security & Logistics (3)**
Launch Boat & Ferry Service · STS (Ship-to-Ship) Transfer Logistics ·
*STS Service*

### Newly introduced names (48)

All 19 legacy names are present, so 67 − 19 = **48** names are new to the
catalogue. They are not all new *concepts* — see section D for the split
between genuinely new services and re-spellings that duplicate an existing one.

---

## C. Side-by-side mapping

Every legacy name matches exactly one catalogue row by string identity, so the
category **identity** is exact in all 19 cases. What changes is the **group**
and the **id**. "Type" below therefore describes the name match; the group
column shows the reclassification.

| # | Old name | Old group | Matches new row | New group | Type | Why |
|---|----------|-----------|-----------------|-----------|------|-----|
| 1 | Cargo Tank Cleaning | Cleaning | Cargo Tank Cleaning | Cleaning / Port / Marine Support | Exact name, group broadened | Identical string; the new group simply merges cleaning with port/marine support |
| 2 | General Cleaning | Cleaning | General Cleaning | Cleaning / Port / Marine Support | Exact name, group broadened | Same, and the catalogue also holds `General Cleaning Services` as a separate row |
| 3 | BIS Survey | Inspections | BIS Survey | Inspection & Survey | Exact name, **ambiguous group** | Same string, but `BIS and IRS Surveys` and `BIS & IRS Class Surveys` already cover this concept; which row a user lands on is arbitrary |
| 4 | Cargo Survey | Inspections | Cargo Survey | Inspections & Surveys | Exact name, ambiguous group | Same service is also reachable as `Draft & Cargo Survey` and `Dry Cargo & Bulk Survey` |
| 5 | Draft Survey | Inspections | Draft Survey | Inspections & Surveys | Exact name, ambiguous group | Also covered by `Draft & Cargo Survey` |
| 6 | IRS Survey | Inspections | IRS Survey | Inspection & Survey | Exact name, ambiguous group | Same as #3 — IRS confirmed separately from `BIS & IRS Class Surveys` |
| 7 | Vessel Inspection | Inspections | Vessel Inspection | Inspection & Survey | Exact name, ambiguous group | `Vessel Inspections` (plural) exists separately in `Inspections & Surveys` |
| 8 | Bunker Testing | Marine Operations | Bunker Testing | Fuel and Bunkering | Exact name, group narrowed | Group moved from operations to fuel; `Bunker Testing – Accredited Labs` and `Bunker Fuel Quality Survey` are separate rows |
| 9 | Cargo Gear Services | Marine Operations | Cargo Gear Services | General Ship Repairs / Marine Services | Exact name, group moved | Group placement does not reflect that cargo gear is lifting equipment, not general repair |
| 10 | Fire Fighting Appliance Servicing | Marine Operations | Fire Fighting Appliance Servicing | General Ship Repairs / Marine Services | Exact name, **doubtful group** | FFA servicing is safety equipment; `Fire Safety Inspection`, `Life Saving Appliances Servicing` and `Lifeboat & FFA Appliance Servicing` sit in other groups. Also duplicated by `Fire Fighting Appliances Servicing` |
| 11 | Fresh Water Supply | Marine Operations | Fresh Water Supply | General Ship Repairs / Marine Services | Exact name, **doubtful group** | Water supply is not ship repair; it landed here because it was preserved from the legacy list |
| 12 | Lifeboat Services | Marine Operations | Lifeboat Services | Marine Safety & Appliances | Exact name, group narrowed | Also reachable via `Lifeboat & Rescue Boat Services` and `Lifeboat & FFA Appliance Servicing` |
| 13 | Ship Security Services | Marine Operations | Ship Security Services | Cleaning / Port / Marine Support | Exact name, group moved | Security grouped under cleaning/port support rather than `Security & Logistics` |
| 14 | STS Service | Marine Operations | STS Service | Security & Logistics | Exact name, group moved | Also `STS Service Providers` and `STS (Ship-to-Ship) Transfer Logistics` |
| 15 | A/C Reefer Container Repairs | Repairs | A/C Reefer Container Repairs | Repairs & Maintenance | Exact name, group moved | Also `A/C / Cooler Repairs of Reefer Containers` and `A/C Repairs`; also `Reefer Container Maintenance` in HVAC |
| 16 | Electrical Repairs | Repairs | Electrical Repairs | Ship Repair & Services | Exact name, group moved | Split away from the other "repairs" names that went to `Repairs & Maintenance` |
| 17 | Electronic Equipment Repairs | Repairs | Electronic Equipment Repairs | Repairs & Maintenance | Exact name, group moved | `Electronic Equipment Repairs & Service` — the same discipline — sits in `Ship Repair & Services` |
| 18 | Hydraulic Repairs | Repairs | Hydraulic Repairs | Ship Repair & Services | Exact name, group moved | Same split as #16 |
| 19 | Motor Rewinding | Repairs | Motor Rewinding | Ship Repair & Services | Exact name, group moved | Same split as #16 |

### Multiple old categories merged into one new category

**None at name level** — every legacy name survives as its own row, so no old
category is absorbed. However the catalogue contains consolidation rows that
would merge old categories *if adopted as canonical*:

* `BIS Survey` + `IRS Survey` → `BIS & IRS Class Surveys` (and/or `BIS and IRS
  Surveys`) — two legacy categories, one new row.
* `Cargo Survey` + `Draft Survey` → `Draft & Cargo Survey` — two legacy
  categories, one new row.
* `Lifeboat Services` + `Fire Fighting Appliance Servicing` → `Lifeboat & FFA
  Appliance Servicing` — two legacy categories, one new row.

These are consolidation *candidates*, not current behavior. Adopting them would
make legacy rows unreferenced.

### One old category split across multiple new categories

**None at name level** (each old row still maps to exactly one row). At **group**
level, though, every old group except `Cleaning` is split:

| Old group | New groups it scatters across |
|-----------|-------------------------------|
| Cleaning (2) | Cleaning / Port / Marine Support (2) — intact |
| Inspections (5) | Inspection & Survey (3) + Inspections & Surveys (2) — split across two near-identical group names |
| Repairs (5) | Repairs & Maintenance (2) + Ship Repair & Services (3) |
| Marine Operations (7) | Fuel and Bunkering (1), Marine Safety & Appliances (1), Security & Logistics (1), Cleaning / Port / Marine Support (1), General Ship Repairs / Marine Services (3) |

That last row is the strongest argument against a silent regroup: a single
production group dissolves into five, so any group-level report or filter built
on `Marine Operations` stops working.

---

## D. Unmatched categories

### Old categories with no equivalent in the new taxonomy

**By name: none.** All 19 legacy names appear verbatim in the catalogue.

**By group: all 19.** There is no new group named `Cleaning`, `Inspections`,
`Marine Operations` or `Repairs`. Every legacy group label disappears.

### New categories with no counterpart in the old taxonomy

48 names. Classified honestly — a similar name is **not** treated as
equivalent:

| Classification | Count | Names |
|---|---|---|
| Re-spelling or consolidation of a legacy name (ambiguous) | 14 | Bunker Testing – Accredited Labs · Cargo Tank Cleaning Expertise · General Cleaning Services · STS Service Providers · Fire Fighting Appliances Servicing · Lifeboat & Rescue Boat Services · BIS & IRS Class Surveys · BIS and IRS Surveys · Draft & Cargo Survey · Vessel Inspections · STS (Ship-to-Ship) Transfer Logistics · A/C / Cooler Repairs of Reefer Containers · Electronic Equipment Repairs & Service · Steel & Pipeline Fabrication |
| Duplicate of another *new* row only | 4 | BIS and IRS Surveys (of `BIS & IRS Class Surveys`) · Steel & Pipeline Fabrication (of `Steel & Pipe Line Fabrication Works`) · Launch Boat & Ferry Service (of `Launch Boat & Ferry Service Provider`) · Cathodic Protection and MGS (of `Cathodic Protection Servicing`) |
| No counterpart — genuinely new service | 32 | Bunker Suppliers · Deslopping and Desludging Services · Launch Boat & Ferry Service Provider · Bunker Delivery & Tank Calibration · Bunker Fuel Quality Survey · Crane Lifting Services · Garbage Disposal Services · General Ship Repairs · Life Saving Appliances Servicing · Steel & Pipe Line Fabrication Works · Reefer Container Maintenance · Shipboard HVAC & Chiller Servicing · Cathodic Protection Servicing · Propeller Polishing · Underwater Hull Cleaning · Underwater Inspection (UWILD) · Chemical & Gas Tanker Inspection · Dry Cargo & Bulk Survey · 3rd Party Inspections · Fire Safety Inspection · Lifeboat & FFA Appliance Servicing · Rescue Boat Maintenance · Machinery & Deck Repair · Main Engine Overhaul · Propeller & Shaft Alignment · A/C Repairs · Approved Service Technician · Fumigation & Disinfecting Services · Machinery Repairs · Magnetic Compass Adjustments · Underwater Hull Services · Workshop Repairs |

Counting note: `BIS and IRS Surveys` and `Steel & Pipeline Fabrication` appear
in both the first and second rows because they are simultaneously a re-spelling
of a legacy concept **and** a duplicate of another new row; the totals above
list them once each in the classification that matters operationally, and the
"genuinely new" figure excludes all 16 names that duplicate something.

One catalogue constant is inconsistent: `LEGACY_SERVICE_NAMES` lists
`Decking & Desludging Services`, which is **not** in `SERVICE_CATALOGUE` and is
**not** seeded into the database (the catalogue has `Deslopping and Desludging
Services` instead). Production does not contain it either, so nothing is
affected today, but the constant promises to keep a value valid that the
database never holds.

---

## E. Business impact

How groups are actually used (service listings link to categories **by name**,
not by id — `_category_lookup` in `app/routers/marketplace.py` keys on
`name.strip().lower()`):

| Surface | Code | Effect of regrouping |
|---|---|---|
| Marketplace service cards | `marketplace.py` `_group_rows` — card `category` = `ServiceCategory.category_group` | Every card's category label changes for the 19 affected services |
| Marketplace category page | `GET /marketplace/category-groups` — buckets approved listings by group | Heading set changes; `Marine Operations` disappears, five groups appear; duplicate headings (`Inspection & Survey` / `Inspections & Surveys`) render side by side |
| Marketplace grid filter | `GET /marketplace/services?category_group=` — exact string match | Any saved/bookmarked filter on an old group returns **zero** results, silently |
| Admin marketplace filter | `nhaav-frontend/src/pages/Admin/MarketplaceServices.tsx` | Admin filter list is driven by the same endpoint; old group names vanish from the dropdown |
| Services page / provider forms | `GET /service-categories/grouped` → `nhaav-frontend/src/services/serviceCategories.ts` | Group headings change for all users; 67 entries include near-duplicates that look like data errors |
| Procurement request browse | `request_service.py` — `service_group` filter resolves group → category names → `service_requests.service_type` | Old group filters stop matching. Independent of this change, **3 of the 4 production requests already fail to match any category**: `Hull Inspection` (2 rows) and `Engine Repair` (1 row) are not category names, only `Cargo Survey` (1 row) is |
| Supplier / company profiles | `VendorCategory` + `profile_subcategories` | **Not affected** — a separate taxonomy reached from `Profile.primary_category_id` |
| Excel import / service pickers | `LEGACY_SERVICE_NAMES` excluded from pickers | Unchanged; but see the `Decking & Desludging Services` inconsistency above |
| Historical analytics | any report grouping by `category_group` | Old group series break; history cannot be reconstructed once the string is overwritten |

Two impact points deserve emphasis:

1. **No service listings exist in production** (there is no `services` table in
   the dump — 23 of the 32 model tables are absent). So today the regroup
   changes only catalogue rows and the labels on screens; it does not orphan
   listings. That window closes as soon as the new marketplace takes traffic.
2. **`service_requests.service_type` is free text**, only loosely related to the
   catalogue. Group-based procurement filtering is already unreliable, and
   changing groups does not fix it.

---

## F. Recommendation — three approaches

### 1. Replace the old taxonomy completely

Accept the seeded catalogue as authoritative: legacy names keep their rows,
legacy groups and ids are discarded, `--accept-catalogue-regrouping` is passed
once.

*Advantages*
- One catalogue, consistent with `service_catalogue.py`, `seed_services.py` and
  every fresh install and test.
- No divergence between the database and the code that seeds it.
- Simplest long-term mental model; the runbook and validator already support it.

*Disadvantages*
- All four production group labels disappear; no report can be produced on
  `Marine Operations` or `Repairs` after cutover.
- All 19 legacy UUIDs are discarded.
- Inherits an incoherent grouping: `Marine Operations` scatters into five
  groups, `Inspections` splits across two near-synonym groups, and 16 of the 48
  new names duplicate an existing concept.
- Irreversible without re-deriving the old mapping from the dump.

### 2. Preserve the old taxonomy

Keep the 19 legacy rows exactly as they are, with their groups and ids, and add
the new taxonomy alongside for new data.

*Advantages*
- Zero risk to production data; nothing to justify to the business.
- All historical reporting and any built-in group filters keep working.
- The dump remains a valid reference.

*Disadvantages*
- Two taxonomies coexist indefinitely: 19 legacy + 67 new rows, with 16
  near-duplicate names, so pickers show duplicates and users cannot tell which
  row is "right".
- Group filters must query two vocabularies; neither is authoritative.
- Every new feature must decide which taxonomy it means — the cost recurs
  forever.

### 3. Backward-compatible mapping (recommended)

Adopt the new taxonomy for new data while retaining legacy identity and
grouping through an explicit mapping, rather than overwriting in place.

*Shape of the solution* — either
- **(a)** keep the legacy rows untouched and add the 48 new names as new rows,
  plus a `category_aliases` (or `legacy_category_group`) mapping that lets old
  groups resolve to new ones for display and filtering; or
- **(b)** add a `legacy_group` column (or alias table) recording the original
  group on the 19 preserved rows, so new groups drive pickers while old groups
  remain queryable.

*Advantages*
- No production data is changed and **no category ID changes** — satisfies the
  hard constraint by construction.
- Old group filters can resolve through the alias layer instead of returning
  nothing; historical reports stay reproducible.
- New taxonomy becomes authoritative for new listings without a big-bang switch.
- Makes the 19 → 11 regrouping an explicit, reviewable artifact rather than a
  side effect of a seed.
- Can be phased: mapping first, deprecation later once reports stop using old
  groups.

*Disadvantages*
- Real work: a schema addition, a mapping table with 19 entries, and resolution
  logic in the group filters and `/grouped` endpoint.
- Two vocabularies persist during a transition period.
- Needs an owner to decide the 14 ambiguous near-duplicates (which of
  `BIS Survey` / `BIS and IRS Surveys` / `BIS & IRS Class Surveys` survives).

**Recommendation:** approach 3, and specifically 3(a)/(b) combined — preserve
the 19 rows and IDs, add the 48 new names, and store the legacy group as an
explicit alias so nothing is silently reinterpreted. Before implementing it, the
business should settle the ambiguous duplicates; those are naming decisions, not
engineering ones.

**If the business insists on speed**, approach 1 is defensible *only* because
production currently has no service listings and no `services` table — the
regroup cannot orphan marketplace data today. That is a narrow window, and it
should be a conscious, documented decision with the dump retained as the only
record of the old grouping.

---

## Method notes

* Legacy rows read from a throwaway restore of `backups/nhaav-prod.dump`; the
  container and database were removed afterwards. The dump file was not
  modified.
* New taxonomy read from `app/service_catalogue.py` and confirmed against a
  head-migrated database: 67 rows, 11 groups.
* No category was inserted, updated or deleted; no migration was executed
  against the dump; `--accept-catalogue-regrouping` was not enabled.
