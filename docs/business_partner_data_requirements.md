# Data requirements specification — business_partner

Generated from `business_partner` configuration on 2026-12-07.

This document is generated from the rules that actually run. It cannot describe a requirement the pipeline does not enforce, and it cannot miss one the pipeline does. If a line here is wrong, the rule behind it is wrong, and changing the rule changes this document.

## Scope

- **Domain:** business_partner
- **Business key:** `partner_number`
- **Source system field:** `source_system`
- **Fields governed:** 8
- **Rules:** 9 (7 blocking)
- **Referential dependencies:** 1

## Field inventory

| Field | Key | Rules | Blocking rules | Value mapped | References |
|---|---|---|---|---|---|
| company_code |  | 0 | 0 |  | company_code |
| country |  | 2 | 2 | Yes |  |
| email |  | 1 | 0 |  |  |
| name |  | 2 | 1 | Pass-through |  |
| partner_number | Yes | 1 | 1 |  |  |
| payment_terms |  | 1 | 1 | Yes |  |
| record_type |  | 1 | 1 | Yes |  |
| tax_id |  | 1 | 1 |  |  |

## Data quality rules

A **blocking** rule holds its record back from the load. An **advisory** rule reports and lets the record through. Which one a rule is, is a business decision, not a technical one.

| Rule | Field | Requirement | Dimension | Severity | If it fails | Why it matters |
|---|---|---|---|---|---|---|
| BP-004 | country | must match the format `[A-Z]{2}` | Conformity | Blocking | Record is held back from the load | country drives tax determination and the address format; a non ISO two-character code fails both |
| BP-005 | country | must be populated | Completeness | Blocking | Record is held back from the load | a partner with no country cannot be tax-determined or shipped to |
| BP-002 | name | must be populated | Completeness | Blocking | Record is held back from the load | an unnamed business partner cannot be matched to a trading counterparty or shown on a legal document |
| BP-001 | partner_number | must be populated | Completeness | Blocking | Record is held back from the load | without a partner number the record cannot be referenced by an order, invoice or payment |
| BP-008 | payment_terms | must be populated | Completeness | Blocking | Record is held back from the load | without payment terms the due date cannot be calculated, so invoices land in the ledger with no ageing |
| BP-003 | record_type | must be one of `CUSTOMER`, `VENDOR` | Validity | Blocking | Record is held back from the load | the record type decides which Business Partner role is assigned in the target; an unrecognised type produces a partner with no usable role |
| BP-006 | tax_id | must be populated when `record_type` is `VENDOR` | Consistency | Blocking | Record is held back from the load | a vendor without a tax registration number cannot be paid without a withholding tax exposure, and the invoice will fail statutory reporting |
| BP-007 | email | must match the format `[^@\s]+@[^@\s]+\.[A-Za-z]{2,}` | Validity | Advisory | Record loads; defect is reported | order confirmations and remittance advice bounce; the partner still trades, so it is reported rather than held |
| BP-009 | name | must be at most 80 characters | Conformity | Advisory | Record loads; defect is reported | the target name field holds 80 characters; longer names are truncated on legal documents |

## Value mapping

Legacy values on the right become the target value on the left. A legacy value that appears in neither this table nor a later agreed mapping blocks its records: it is reported before the load rather than discovered during one.

| Field | Target value | Legacy values routed here |
|---|---|---|
| country | AT | AT, AUSTRIA, AUT |
| country | BE | BE, BEL, BELGIUM |
| country | CH | CH, CHE, SWITZERLAND |
| country | DE | DE, DEU, GERMANY |
| country | DK | DENMARK, DK, DNK |
| country | FR | FR, FRA, FRANCE |
| country | GB | GB, GBR, UK |
| country | IN | IN, IND, INDIA |
| country | IT | IT, ITA, ITALY |
| country | LV | LATVIA, LV, LVA |
| country | MG | MADAGASCAR, MDG, MG |
| country | NL | NETHERLANDS, NL, NLD |
| country | PT | PORTUGAL, PRT, PT |
| country | US | US, USA |
| name | (free text) | accepted as written |
| payment_terms | Z000 | COD, IMMEDIATE |
| payment_terms | Z030 | 30D, NET30, NT30 |
| payment_terms | Z045 | NET45, NT45 |
| payment_terms | Z060 | NET60, NT60 |
| record_type | CUSTOMER | CUST, CUSTOMER, DEBTOR, SOLD_TO |
| record_type | VENDOR | CREDITOR, SUPPLIER, VENDOR |

## Referential dependencies

These are the orphan checks. The record itself may be valid while what it points at is not in migration scope.

| Check | Field | Must exist in | Severity | Why it matters |
|---|---|---|---|---|
| BP-REF-001 | company_code | company_code | Blocking | the company code is not in migration scope, so the partner would load without the entity it transacts under |

## Duplicate matching and survivorship

Strategies are tried in order, strongest evidence first. A record joins at most one group, under the strongest basis available to it. Matching is deterministic, so every merge can be explained to the business owner who challenges it.

| Order | Matched on | Strength |
|---|---|---|
| 1 | tax_id + country | Strongest |
| 2 | name + country | Fallback 1 |

**Survivorship order:** `SAP_ECC_EU` → `SAP_ECC_IN` → `LEGACY_CRM`. For each field the value comes from the highest-priority source that actually populated it; a source not listed here sorts last.

## How a record is treated

1. The extract is profiled: completeness, distinct values, candidate keys.
2. Legacy values are harmonised onto the target value set.
3. Every rule above is tested against every record.
4. Orphan references and duplicate business keys are checked.
5. Records with any blocking defect, or any unmapped value, are **held back**.
6. The remainder becomes the load file; everything held becomes the defect register.
7. After the load, counts, control totals and field values are reconciled.
