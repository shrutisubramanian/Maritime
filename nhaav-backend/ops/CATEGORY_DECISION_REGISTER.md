# Category decision register

All 67 rows of the current catalogue (`app/service_catalogue.py` / seeded
`service_categories`), with the 19 production rows marked.

**Analysis only.** No category was renamed, merged, deleted or re-grouped. No
database was touched, no migration was run, `--accept-catalogue-regrouping` was
not enabled, and no code or seed file was modified.

## How to read this

* **Origin** — `LEGACY` = one of the 19 rows that exist in production with an ID
  that must be preserved; `ADD` = one of the 48 additional catalogue entries that
  are being retained for now.
* **Action** — `KEEP`, `RENAME`, `CONSOLIDATE CANDIDATE`,
  `NEEDS BUSINESS CLARIFICATION`. **No action retires a row in this phase.**
  "Consolidate candidate" means the pair should be reviewed; it does not mean a
  merge is approved, and it must never be applied automatically.
* **Reason** — why that action, and what evidence would settle it.

Grouping below follows the current catalogue order so each row can be found in
`app/service_catalogue.py`.

---

## Ship Repair & Services (13)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 1 | Machinery Repairs | Ship Repair & Services | ADD | Machinery & Deck Repair; Workshop Repairs; General Ship Repairs | NEEDS BUSINESS CLARIFICATION | "Machinery repair" is undefined against "machinery & deck repair"; without a scope boundary the two rows compete in every picker |
| 2 | Workshop Repairs | Ship Repair & Services | ADD | General Ship Repairs; Machinery Repairs | NEEDS BUSINESS CLARIFICATION | "Workshop" names *where* work happens, not *what* is repaired — it may be a delivery channel rather than a service category |
| 3 | A/C Repairs | Ship Repair & Services | ADD | A/C Reefer Container Repairs; A/C / Cooler Repairs of Reefer Containers; Reefer Container Maintenance; Shipboard HVAC & Chiller Servicing | NEEDS BUSINESS CLARIFICATION | Ambiguous between ship accommodation/engine-room A/C and reefer container units; that distinction decides whether it duplicates the reefer cluster |
| 4 | Hydraulic Repairs | Ship Repair & Services | **LEGACY** | none | KEEP | Distinct discipline; no duplicate anywhere in the catalogue |
| 5 | Cathodic Protection and MGS | Ship Repair & Services | ADD | Cathodic Protection Servicing | CONSOLIDATE CANDIDATE | Same discipline as #48. "MGS" is undefined and must be expanded before either row is treated as canonical |
| 6 | Motor Rewinding | Ship Repair & Services | **LEGACY** | none | KEEP | Distinct service (electric motor rewind); no duplicate |
| 7 | A/C / Cooler Repairs of Reefer Containers | Ship Repair & Services | ADD | A/C Reefer Container Repairs (#44) | CONSOLIDATE CANDIDATE | Same service, different word order; one of the two must be the stored value |
| 8 | Electrical Repairs | Ship Repair & Services | **LEGACY** | none | KEEP | Distinct discipline; no duplicate (unlike electronics, below) |
| 9 | Electronic Equipment Repairs & Service | Ship Repair & Services | ADD | Electronic Equipment Repairs (#43) | CONSOLIDATE CANDIDATE | Same discipline as #43; the "& Service" suffix is either a maintenance-contract offering (distinct) or noise — one question settles it |
| 10 | Approved Service Technician | Ship Repair & Services | ADD | none directly, but all repair rows | NEEDS BUSINESS CLARIFICATION | Describes a person/accreditation, not a service; as a category it is unbounded and will absorb every repair query |
| 11 | Fumigation & Disinfecting Services | Ship Repair & Services | ADD | none | KEEP | Distinct regulated service (holds, cargo, pest control); no equivalent exists |
| 12 | Underwater Hull Services | Ship Repair & Services | ADD | Underwater Hull Cleaning (#45); Underwater Inspection (UWILD) (#46) | NEEDS BUSINESS CLARIFICATION | Reads as an umbrella over cleaning + inspection; if so it must be a group, not a sibling row |
| 13 | Magnetic Compass Adjustments | Ship Repair & Services | ADD | none | KEEP | Distinct, regulated technical service |

## Inspections & Surveys (5)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 14 | BIS and IRS Surveys | Inspections & Surveys | ADD | BIS Survey (#53); IRS Survey (#54); BIS & IRS Class Surveys (#49) | CONSOLIDATE CANDIDATE | Bundles two societies; duplicates both the singles and the other bundle |
| 15 | Cargo Survey | Inspections & Surveys | **LEGACY** | Dry Cargo & Bulk Survey (#50); Draft & Cargo Survey (#51) | KEEP | Genuine discipline (cargo condition/quantity); overlaps are narrower specialisations, see #50 |
| 16 | Draft Survey | Inspections & Surveys | **LEGACY** | Draft & Cargo Survey (#51) | KEEP | Genuine discipline (quantity by draft readings); the bundle at #51 covers it |
| 17 | Vessel Inspections | Inspections & Surveys | ADD | Vessel Inspection (#55) | CONSOLIDATE CANDIDATE | Differs from the legacy row only by a plural "s" |
| 18 | 3rd Party Inspections | Inspections & Surveys | ADD | none | KEEP | Distinct role (independent third-party inspector), not a survey type |

## Cleaning / Port / Marine Support (10)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 19 | General Cleaning Services | Cleaning / Port / Marine Support | ADD | General Cleaning (#27) | CONSOLIDATE CANDIDATE | Differs from the legacy row only by the word "Services" |
| 20 | Cargo Tank Cleaning Expertise | Cleaning / Port / Marine Support | ADD | Cargo Tank Cleaning (#28) | CONSOLIDATE CANDIDATE | "Expertise" is a marketing qualifier, not a service difference |
| 21 | Deslopping and Desludging Services | Cleaning / Port / Marine Support | ADD | none | KEEP | Distinct operation (slops/sludge removal); note the catalogue elsewhere uses "Desludging" and `LEGACY_SERVICE_NAMES` contains an unmatched "Decking & Desludging Services" |
| 22 | Bunker Suppliers | Cleaning / Port / Marine Support | ADD | Bunker Delivery & Tank Calibration (#63) | NEEDS BUSINESS CLARIFICATION | Names a *supplier role*, not a service; mixing company types and services in one table is the root of several overlaps |
| 23 | Bunker Testing – Accredited Labs | Cleaning / Port / Marine Support | ADD | Bunker Testing (#64); Bunker Fuel Quality Survey (#62) | NEEDS BUSINESS CLARIFICATION | Testing by an accredited laboratory is a distinct actor from sampling/surveying; also sits in the wrong group (see proposed taxonomy) |
| 24 | Launch Boat & Ferry Service Provider | Cleaning / Port / Marine Support | ADD | Launch Boat & Ferry Service (#65) | CONSOLIDATE CANDIDATE | "Provider" suffix only |
| 25 | Ship Security Services | Cleaning / Port / Marine Support | **LEGACY** | none | KEEP | Distinct service; grouping is questionable (belongs with logistics/security) but the row is sound |
| 26 | STS Service Providers | Cleaning / Port / Marine Support | ADD | STS Service (#67); STS (Ship-to-Ship) Transfer Logistics (#66) | NEEDS BUSINESS CLARIFICATION | Again a provider role rather than a service |
| 27 | General Cleaning | Cleaning / Port / Marine Support | **LEGACY** | General Cleaning Services (#19) | KEEP | Production identity; the addition duplicates it, not the reverse |
| 28 | Cargo Tank Cleaning | Cleaning / Port / Marine Support | **LEGACY** | Cargo Tank Cleaning Expertise (#20) | KEEP | Production identity; the addition duplicates it |

## General Ship Repairs / Marine Services (10)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 29 | General Ship Repairs | General Ship Repairs / Marine Services | ADD | Workshop Repairs; Machinery Repairs; General Ship Repairs group name | KEEP | Legitimate umbrella offering; only the *group name* duplicating a service name is awkward |
| 30 | Steel & Pipe Line Fabrication Works | General Ship Repairs / Marine Services | ADD | Steel & Pipeline Fabrication (#42) | CONSOLIDATE CANDIDATE | Same service, spacing/plurality only |
| 31 | Lifeboat & Rescue Boat Services | General Ship Repairs / Marine Services | ADD | Lifeboat Services (#59); Rescue Boat Maintenance (#58); Lifeboat & FFA Appliance Servicing (#56) | NEEDS BUSINESS CLARIFICATION | Two equipment types in one row; whether it is the umbrella or a bundle decides the lifeboat cluster |
| 32 | Cargo Gear Services | General Ship Repairs / Marine Services | **LEGACY** | Crane Lifting Services (#36) — adjacent, not identical | KEEP | Cargo gear (hatches, derricks, lashing) is not crane hire; keep separate |
| 33 | Life Saving Appliances Servicing | General Ship Repairs / Marine Services | ADD | Fire Fighting Appliances Servicing (#34); Lifeboat & FFA (#56) | KEEP | **Must not be merged with FFA** — LSA and FFA are different SOLAS equipment classes |
| 34 | Fire Fighting Appliances Servicing | General Ship Repairs / Marine Services | ADD | Fire Fighting Appliance Servicing (#35) | CONSOLIDATE CANDIDATE | Singular/plural only |
| 35 | Fire Fighting Appliance Servicing | General Ship Repairs / Marine Services | **LEGACY** | Fire Fighting Appliances Servicing (#34) | KEEP | Production identity; the addition duplicates it |
| 36 | Crane Lifting Services | General Ship Repairs / Marine Services | ADD | Cargo Gear Services (#32) | KEEP | Distinct (crane/lifting operations vs ship cargo gear) |
| 37 | Garbage Disposal Services | General Ship Repairs / Marine Services | ADD | none | KEEP | Distinct MARPOL-related service |
| 38 | Fresh Water Supply | General Ship Repairs / Marine Services | **LEGACY** | none | KEEP | Production identity; group placement (ship repair) is wrong but the row is sound |

## Repairs & Maintenance (6)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 39 | Main Engine Overhaul | Repairs & Maintenance | ADD | Machinery Repairs (#1) | KEEP | Specific, high-value overhaul scope; not a synonym for general machinery repair |
| 40 | Machinery & Deck Repair | Repairs & Maintenance | ADD | Machinery Repairs (#1) | NEEDS BUSINESS CLARIFICATION | Overlaps machinery repair and adds deck work; needs a boundary against #1 and #2 |
| 41 | Propeller & Shaft Alignment | Repairs & Maintenance | ADD | Propeller Polishing (#47) | KEEP | Alignment (mechanical repair) differs from polishing (hull/propeller service) |
| 42 | Steel & Pipeline Fabrication | Repairs & Maintenance | ADD | Steel & Pipe Line Fabrication Works (#30) | CONSOLIDATE CANDIDATE | Same service, spacing/plurality only |
| 43 | Electronic Equipment Repairs | Repairs & Maintenance | **LEGACY** | Electronic Equipment Repairs & Service (#9) | KEEP | Production identity |
| 44 | A/C Reefer Container Repairs | Repairs & Maintenance | **LEGACY** | A/C / Cooler Repairs of Reefer Containers (#7); A/C Repairs (#3); Reefer Container Maintenance (#60) | KEEP | Production identity; the cluster review decides whether the addition at #7 duplicates it |

## Hull & Underwater (4)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 45 | Underwater Hull Cleaning | Hull & Underwater | ADD | Underwater Hull Services (#12) | NEEDS BUSINESS CLARIFICATION | Cleaning is a specific operation; if #12 is an umbrella, keep both but nest them |
| 46 | Underwater Inspection (UWILD) | Hull & Underwater | ADD | none | KEEP | Distinct class/insurer-driven inspection |
| 47 | Propeller Polishing | Hull & Underwater | ADD | Propeller & Shaft Alignment (#41) | KEEP | Distinct operation (polishing vs mechanical alignment) |
| 48 | Cathodic Protection Servicing | Hull & Underwater | ADD | Cathodic Protection and MGS (#5) | CONSOLIDATE CANDIDATE | Same discipline as #5 |

## Inspection & Survey (7)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 49 | BIS & IRS Class Surveys | Inspection & Survey | ADD | BIS Survey (#53); IRS Survey (#54); BIS and IRS Surveys (#14) | CONSOLIDATE CANDIDATE | One of three overlapping BIS/IRS bundles/singles |
| 50 | Dry Cargo & Bulk Survey | Inspection & Survey | ADD | Cargo Survey (#15) | NEEDS BUSINESS CLARIFICATION | Cargo type specialisation or a synonym for cargo survey? Also duplicates #51's "cargo" scope |
| 51 | Draft & Cargo Survey | Inspection & Survey | ADD | Cargo Survey (#15); Draft Survey (#16) | CONSOLIDATE CANDIDATE | Explicitly bundles the two legacy rows; keeping it alongside both means users see the same work three times |
| 52 | Chemical & Gas Tanker Inspection | Inspection & Survey | ADD | none | KEEP | Distinct specialised inspection (chemical/gas carriers) |
| 53 | BIS Survey | Inspection & Survey | **LEGACY** | #14, #49 | KEEP | Production identity |
| 54 | IRS Survey | Inspection & Survey | **LEGACY** | #14, #49 | KEEP | Production identity |
| 55 | Vessel Inspection | Inspection & Survey | **LEGACY** | Vessel Inspections (#17) | KEEP | Production identity |

## Marine Safety & Appliances (4)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 56 | Lifeboat & FFA Appliance Servicing | Marine Safety & Appliances | ADD | Lifeboat Services (#59); FFA servicing (#34, #35); LSA servicing (#33) | NEEDS BUSINESS CLARIFICATION | Bundles two different equipment classes; as a category it competes with both parents |
| 57 | Fire Safety Inspection | Marine Safety & Appliances | ADD | FFA servicing | KEEP | Inspection differs from servicing; worth keeping distinct |
| 58 | Rescue Boat Maintenance | Marine Safety & Appliances | ADD | Lifeboat & Rescue Boat Services (#31) | NEEDS BUSINESS CLARIFICATION | Subset or sibling of #31; needs a decision on equipment-level vs umbrella rows |
| 59 | Lifeboat Services | Marine Safety & Appliances | **LEGACY** | #31, #56, #58 | KEEP | Production identity |

## HVAC & Refrigeration (2)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 60 | Reefer Container Maintenance | HVAC & Refrigeration | ADD | A/C Reefer Container Repairs (#44); A/C / Cooler Repairs (#7) | NEEDS BUSINESS CLARIFICATION | Preventive maintenance vs corrective repair — genuinely different commercial offerings, so decide before merging |
| 61 | Shipboard HVAC & Chiller Servicing | HVAC & Refrigeration | ADD | A/C Repairs (#3) | KEEP | Larger HVAC/chiller systems differ from A/C repairs; confirm against #3 |

## Fuel and Bunkering (3)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 62 | Bunker Fuel Quality Survey | Fuel and Bunkering | ADD | Bunker Testing (#64); Bunker Testing – Accredited Labs (#23) | NEEDS BUSINESS CLARIFICATION | Surveyor sampling/assessment vs laboratory analysis — different provider types |
| 63 | Bunker Delivery & Tank Calibration | Fuel and Bunkering | ADD | Bunker Suppliers (#22) | KEEP | Distinct (delivery + tank calibration is an operation, supply is a role) |
| 64 | Bunker Testing | Fuel and Bunkering | **LEGACY** | #23, #62 | KEEP | Production identity |

## Security & Logistics (3)

| # | Category | Group | Origin | Overlaps with | Action | Reason |
|---|----------|-------|--------|---------------|--------|--------|
| 65 | Launch Boat & Ferry Service | Security & Logistics | ADD | Launch Boat & Ferry Service Provider (#24) | CONSOLIDATE CANDIDATE | "Provider" suffix only |
| 66 | STS (Ship-to-Ship) Transfer Logistics | Security & Logistics | ADD | STS Service (#67); STS Service Providers (#26) | NEEDS BUSINESS CLARIFICATION | Describes the operation; #67 and #26 describe the service/provider — three rows for one activity |
| 67 | STS Service | Security & Logistics | **LEGACY** | #26, #66 | KEEP | Production identity |

---

## Summary

| Action | Count | Rows |
|---|---|---|
| KEEP | 35 | 4, 6, 8, 11, 13, 15, 16, 18, 21, 25, 27, 28, 29, 32, 33, 35, 36, 37, 38, 39, 41, 43, 44, 46, 47, 52, 53, 54, 55, 57, 59, 61, 63, 64, 67 |
| CONSOLIDATE CANDIDATE | 15 | 5, 7, 9, 14, 17, 19, 20, 24, 30, 34, 42, 48, 49, 51, 65 |
| NEEDS BUSINESS CLARIFICATION | 17 | 1, 2, 3, 10, 12, 22, 23, 26, 31, 40, 45, 50, 56, 58, 60, 62, 66 |
| RENAME | 0 | — (every rename candidate is blocked pending the pair decision above) |

By origin: **19 LEGACY → 19 KEEP** (identity preserved by definition);
**48 ADD → 16 KEEP, 15 CONSOLIDATE CANDIDATE, 17 NEEDS BUSINESS CLARIFICATION.**

No row is marked RENAME: in every case the fix is to decide *which* of two rows
survives or how they nest, not to rewrite a name in place. Renaming a legacy row
would change the stored identity that production data joins on.

## Decisions you need to make

1. **BIS/IRS** — are BIS and IRS genuinely different societies (so single rows
   are legitimate), and is a combined row a real offering or an artifact?
2. **Cargo/Draft survey** — keep the two disciplines plus the bundle, or treat
   the bundle as the only customer-facing entry?
3. **Repair-name pairs** (General Cleaning, Cargo Tank Cleaning, Electronic
   Equipment Repairs, Fire Fighting Appliances, Steel Fabrication, A/C Reefer,
   Vessel Inspection, Launch Boat, BIS/IRS bundles) — which spelling is
   canonical? Production keeps the legacy spelling either way.
4. **Roles vs services** — should `Bunker Suppliers`, `STS Service Providers`,
   `Launch Boat & Ferry Service Provider` and `Approved Service Technician`
   remain service categories, or move to the company taxonomy?
5. **Maintenance vs repair** — is preventive maintenance (`Reefer Container
   Maintenance`) a distinct purchasable service from repair?
6. **A/C scope** — does `A/C Repairs` mean shipboard HVAC or reefer units?
7. **Lifeboat cluster** — umbrella (`Lifeboat & Rescue Boat Services`) or
   equipment-level rows, or both with a parent/child relationship?
