# Data requirements specification — profit_center

Generated from `profit_center` configuration on 2026-12-07.

This document is generated from the rules that actually run. It cannot describe a requirement the pipeline does not enforce, and it cannot miss one the pipeline does. If a line here is wrong, the rule behind it is wrong, and changing the rule changes this document.

## Scope

- **Domain:** profit_center
- **Business key:** `profit_center`
- **Source system field:** `source_system`
- **Fields governed:** 6
- **Rules:** 9 (8 blocking)
- **Referential dependencies:** 1

## Field inventory

| Field | Key | Rules | Blocking rules | Value mapped | References |
|---|---|---|---|---|---|
| company_code |  | 1 | 1 |  | company_code |
| description |  | 2 | 1 | Pass-through |  |
| profit_center | Yes | 2 | 2 |  |  |
| segment |  | 1 | 1 | Yes |  |
| valid_from |  | 2 | 2 |  |  |
| valid_to |  | 1 | 1 |  |  |

## Data quality rules

A **blocking** rule holds its record back from the load. An **advisory** rule reports and lets the record through. Which one a rule is, is a business decision, not a technical one.

| Rule | Field | Requirement | Dimension | Severity | If it fails | Why it matters |
|---|---|---|---|---|---|---|
| PC-006 | company_code | must be populated | Completeness | Blocking | Record is held back from the load | a profit centre not assigned to a company code cannot be posted to in any ledger |
| PC-003 | description | must be populated | Completeness | Blocking | Record is held back from the load | an unnamed profit centre cannot be selected by a finance user or shown on a management report |
| PC-001 | profit_center | must be populated | Completeness | Blocking | Record is held back from the load | without a profit centre code nothing can post against it, and every material and partner that references it becomes an orphan |
| PC-002 | profit_center | must match the format `PC-[A-Z]{3}-[A-Z]{2}` | Conformity | Blocking | Record is held back from the load | the target naming standard is PC-<function>-<region>; a code outside it breaks the reporting hierarchy that rolls profit centres into segments |
| PC-005 | segment | must be one of `ICE_CREAM`, `INGREDIENTS`, `PACKAGING`, `OVERHEAD` | Validity | Blocking | Record is held back from the load | segment drives external segment reporting; an unrecognised value puts the profit centre outside every published figure |
| PC-007 | valid_from | must be a valid date (not before 2000-01-01) | Validity | Blocking | Record is held back from the load | an unreadable start date means the profit centre is either not yet open or open since a date finance cannot reconcile against |
| PC-008 | valid_from | must be on or before `valid_to` | Consistency | Blocking | Record is held back from the load | a validity period running backwards makes the profit centre closed before it opened, so no posting date is ever valid |
| PC-009 | valid_to | must be a valid date | Validity | Blocking | Record is held back from the load | an unreadable end date leaves the close-down date ambiguous at year end |
| PC-004 | description | must be at most 40 characters | Conformity | Advisory | Record loads; defect is reported | the target description field holds 40 characters; longer names are truncated on statutory reports |

## Value mapping

Legacy values on the right become the target value on the left. A legacy value that appears in neither this table nor a later agreed mapping blocks its records: it is reported before the load rather than discovered during one.

| Field | Target value | Legacy values routed here |
|---|---|---|
| description | (free text) | accepted as written |
| segment | ICE_CREAM | FROZEN, IC, ICECREAM, ICE_CREAM |
| segment | INGREDIENTS | INGR, INGREDIENTS, RAW |
| segment | OVERHEAD | ADMIN, OH, OVERHEAD |
| segment | PACKAGING | PACK, PACKAGING, PKG |

## Referential dependencies

These are the orphan checks. The record itself may be valid while what it points at is not in migration scope.

| Check | Field | Must exist in | Severity | Why it matters |
|---|---|---|---|---|
| PC-REF-001 | company_code | company_code | Blocking | the company code is not in migration scope, so the profit centre would load without the legal entity it posts under |

## How a record is treated

1. The extract is profiled: completeness, distinct values, candidate keys.
2. Legacy values are harmonised onto the target value set.
3. Every rule above is tested against every record.
4. Orphan references and duplicate business keys are checked.
5. Records with any blocking defect, or any unmapped value, are **held back**.
6. The remainder becomes the load file; everything held becomes the defect register.
7. After the load, counts, control totals and field values are reconciled.
