# Data requirements specification — material

Generated from `material` configuration on 2026-12-07.

This document is generated from the rules that actually run. It cannot describe a requirement the pipeline does not enforce, and it cannot miss one the pipeline does. If a line here is wrong, the rule behind it is wrong, and changing the rule changes this document.

## Scope

- **Domain:** material
- **Business key:** `material_number`
- **Source system field:** `source_system`
- **Fields governed:** 9
- **Rules:** 10 (8 blocking)
- **Referential dependencies:** 2

## Field inventory

| Field | Key | Rules | Blocking rules | Value mapped | References |
|---|---|---|---|---|---|
| base_unit_of_measure |  | 1 | 1 | Yes |  |
| gross_weight |  | 1 | 0 |  |  |
| material_description |  | 2 | 1 | Pass-through |  |
| material_number | Yes | 2 | 2 |  |  |
| material_type |  | 1 | 1 | Yes |  |
| plant |  | 1 | 1 |  | plant |
| profit_center |  | 0 | 0 |  | profit_center |
| shelf_life_days |  | 2 | 2 |  |  |
| storage_condition |  | 0 | 0 | Yes |  |

## Data quality rules

A **blocking** rule holds its record back from the load. An **advisory** rule reports and lets the record through. Which one a rule is, is a business decision, not a technical one.

| Rule | Field | Requirement | Dimension | Severity | If it fails | Why it matters |
|---|---|---|---|---|---|---|
| MAT-005 | base_unit_of_measure | must be populated | Completeness | Blocking | Record is held back from the load | without a base unit of measure stock quantities are meaningless and costing cannot run |
| MAT-003 | material_description | must be populated | Completeness | Blocking | Record is held back from the load | an unnamed material cannot be picked in a sales order or recognised on a pick list by a warehouse operator |
| MAT-001 | material_number | must be populated | Completeness | Blocking | Record is held back from the load | without a material number the record cannot be created or referenced by any purchase order, production order or stock movement |
| MAT-002 | material_number | must match the format `[A-Z0-9][A-Z0-9-]{3,17}` | Conformity | Blocking | Record is held back from the load | the target numbering standard is alphanumeric, 4 to 18 characters; anything else is rejected at load |
| MAT-006 | material_type | must be one of `FERT`, `HALB`, `ROH`, `VERP`, `HAWA` | Validity | Blocking | Record is held back from the load | material type drives the whole field schema and account determination; an unrecognised type produces a record with the wrong fields entirely |
| MAT-010 | plant | must be populated | Completeness | Blocking | Record is held back from the load | a material not extended to a plant cannot be produced, stored or sold anywhere in the target landscape |
| MAT-008 | shelf_life_days | must be populated when `batch_managed` is `X`/`YES`/`TRUE` | Consistency | Blocking | Record is held back from the load | a batch-managed food material without a shelf life cannot have an expiry date derived, which is a food safety and recall traceability failure |
| MAT-009 | shelf_life_days | must be a number between 1 and 1095 | Validity | Blocking | Record is held back from the load | a shelf life of zero or beyond three years is outside anything the frozen dessert range supports and indicates a unit-of-time error |
| MAT-007 | gross_weight | must be a number between 0 and 100000 | Validity | Advisory | Record loads; defect is reported | a negative or implausible weight distorts transport planning and freight cost allocation |
| MAT-004 | material_description | must be at most 40 characters | Conformity | Advisory | Record loads; defect is reported | the target description field holds 40 characters; longer text is truncated silently, so it is flagged for the business to shorten deliberately rather than have the system choose |

## Value mapping

Legacy values on the right become the target value on the left. A legacy value that appears in neither this table nor a later agreed mapping blocks its records: it is reported before the load rather than discovered during one.

| Field | Target value | Legacy values routed here |
|---|---|---|
| base_unit_of_measure | CS | CASE, CS, CTN |
| base_unit_of_measure | EA | EA, EACH, PC, PCS, UNIT |
| base_unit_of_measure | G | G, GRM |
| base_unit_of_measure | KG | KG, KGM, KILO, KILOGRAM |
| base_unit_of_measure | L | L, LITRE, LTR |
| base_unit_of_measure | ML | ML |
| material_description | (free text) | accepted as written |
| material_type | FERT | FERT, FG, FINISHED |
| material_type | HALB | HALB, SEMI, WIP |
| material_type | HAWA | HAWA, TRADED |
| material_type | ROH | INGREDIENT, RAW, ROH |
| material_type | VERP | PACK, PACKAGING, VERP |
| storage_condition | A1 | AMBIENT, ROOM |
| storage_condition | C1 | 4C, CHILLED |
| storage_condition | F1 | -18C, DEEP_FROZEN, FROZEN |

## Referential dependencies

These are the orphan checks. The record itself may be valid while what it points at is not in migration scope.

| Check | Field | Must exist in | Severity | Why it matters |
|---|---|---|---|---|
| MAT-REF-001 | plant | plant | Blocking | the plant is not in the migration scope list, so the material would load with an extension to a plant that does not exist in the target |
| MAT-REF-002 | profit_center | profit_center | Advisory | postings against this material would fail profit centre derivation at month end; recoverable after go-live but it blocks reporting |

## How a record is treated

1. The extract is profiled: completeness, distinct values, candidate keys.
2. Legacy values are harmonised onto the target value set.
3. Every rule above is tested against every record.
4. Orphan references and duplicate business keys are checked.
5. Records with any blocking defect, or any unmapped value, are **held back**.
6. The remainder becomes the load file; everything held becomes the defect register.
7. After the load, counts, control totals and field values are reconciled.
