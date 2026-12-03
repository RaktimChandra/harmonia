# Harmonia

Master data migration readiness for an ERP carve-out.

```
legacy extracts -> profile -> harmonise -> rules -> orphans & duplicates -> gate -> load file
                                                                             |
                                                                      defect register
                                                                             |
                                                        post-load -> reconcile -> verdict
```

144 tests, no network and no database required. Runs on the sample extracts in
`data/` out of the box.

## The problem it addresses

When a business separates from a parent group, its master data has to come with
it. Several legacy ERP instances collapse into one target instance, and the same
real-world thing arrives under different codes, different numbers, and sometimes
as two records that are secretly one company.

The expensive failure is discovering that at load time. A material that loads
with a unit of measure the target does not recognise is not a load error — it is
a record that sits in the system looking fine until someone tries to transact on
it. Harmonia front-loads those findings: everything it reports, it reports
*before* the load, with the record counts behind it, so the mapping can be agreed
with the business while that is still cheap.

## What it does

**Profiles** each extract: completeness, distinct values, candidate keys, and
which fields behave like code lists and therefore need a value map.

**Harmonises** legacy value sets onto the target's. `EA`, `EACH`, `PC` and `UNIT`
all mean one thing; the target accepts one of them. A source value with nowhere
to land is reported as a blocking finding with its blast radius — how many
records, which source systems, example keys — rather than being quietly passed
through.

**Tests data quality rules** that live in YAML, not in code, because the people
who own them are data stewards rather than developers. Every rule carries a
`business_impact` line, so the defect register can be worked in business priority
order instead of alphabetically.

**Finds orphans and duplicates.** A material extended to a plant that is not in
migration scope. A business key that appears on two records, where a straight
load would silently overwrite one with the other.

**Resolves customer-vendor integration.** In the legacy ECC model a customer and
a vendor are separate objects; in S/4HANA both are roles on a single Business
Partner. A distributor that sells your product and also invoices you for
cold-chain logistics arrives as two unrelated records and must leave as one
partner with two roles. Harmonia finds those pairs deterministically and builds
the golden record with field-level survivorship and full provenance.

**Gates the load.** Records with blocking defects are held back. The load file
is clean; the defect register is the only thing left to work through.

**Reconciles afterwards.** Counts, control totals, and field-by-field comparison.
Designed before the load, not after it.

## Running it

```bash
pip install -e .

# What is actually in the extract?
harmonia profile --source data/material_legacy_eu.csv data/material_legacy_in.csv

# Full readiness run for one domain
harmonia run \
  --config config/material.yaml \
  --source data/material_legacy_eu.csv data/material_legacy_in.csv \
  --scope  data/scope_plant.csv data/scope_profit_center.csv \
  --out    out

# After the load
harmonia reconcile \
  --sent out/material_load_ready.csv --loaded out/material_from_target.csv \
  --key material_number --compare material_description base_unit_of_measure \
  --total gross_weight
```

`run --strict` exits non-zero when any record is held, so it can sit in a
pipeline as a gate. `reconcile` exits non-zero when the load does not reconcile.

### What a run reports

Material master, 60 records across two legacy instances:

```
Records in scope  : 60
Load ready        : 50  (83.3%)
Held at gate      : 10
Defects           : 15 (9 blocking)
Unmapped values   : 2

Defects by dimension:
  Completeness   3      Uniqueness     0
  Validity       3      Integrity      3
  Consistency    2      Conformity     4

Unmapped source values (these block the load):
  material_type          'KITTING'          1 record(s)
  storage_condition      'DEEP_CHILL'       1 record(s)
```

Business partner master, 36 records across three source systems:

```
Load ready        : 29  (80.6%)
Duplicate groups  : 6
Business Partners : 4 customer+vendor merges
Unmapped values   : 1      country 'PTG' — not an ISO code
```

## The Excel workbook

The audience is a data steward and a domain lead. They work in Excel, they filter
and sort, and they hand tabs to business owners. So `out/<domain>_readiness.xlsx`
is a flat workbook with frozen headers and autofilters:

| Sheet | What it holds |
|---|---|
| Summary | Records in scope, load ready, held, pass rate, defect counts |
| Quality scorecard | Defects by dimension, and per 1,000 records |
| Defect register | One row per defect, blocking rows highlighted, business impact in the message |
| Unmapped values | Each unmapped source value with its record count and source systems |
| Mapping coverage | Per-field mapping coverage, worst first |
| Duplicate groups | What matched, on what basis, and which records merged |
| Business Partner merges | The customer+vendor pairs that become one partner |

The rate column matters more than the count when comparing domains of different
sizes: 400 defects across 2,000 customers is a different conversation from 400
across 900,000 materials.

## Design decisions worth defending

**Rules in config, not code.** Adding a rule for a new regulatory requirement
should be a config change reviewed by the domain lead, not a release. An unknown
rule kind raises at load time rather than being skipped — a silently ignored rule
is worse than a crash, because the team believes a check is running when it is
not.

**One gap is one defect.** A blank field raises a completeness defect and is then
skipped by the validity and integrity checks. Counting it three times inflates the
register and sends the steward chasing three tickets for one missing value.

**Matching is deterministic, not fuzzy.** A migration team has to explain to a
business owner why two records were merged. "The similarity score was 0.87" is
not an explanation that survives an audit. Strategies are tried strongest-first —
tax ID and country before name and country — and a record joins at most one group.

**A match key is never built from a blank.** It would collide every incomplete
record with every other, which is the classic way an automated merge destroys
good data.

**Survivorship is field-level.** For each field, the value comes from the
highest-priority source that actually populated it, and the provenance is kept.
Taking the whole record from the winning source discards fields only the other
system holds.

**Unmapped values keep their original.** The harmonised file shows what was
actually seen. Substituting a placeholder would hide the problem from anyone
reading the file rather than the report.

**Everything stays a string.** Extracts are read without type inference, because
inference turns `0012345` into `12345` and silently stops it matching anything
in the target.

## What it is not

It does not connect to SAP. Extraction and loading belong to the migration
cockpit and the people who own the target system; Harmonia works on the files
either side of that and has no business holding production credentials.

It does not fix data. It identifies, quantifies and holds. The correction is a
business decision made by the people who own the records — a tool that silently
"cleans" master data is a tool that quietly invents it.

It does not do fuzzy matching. See above: explainability was worth more than
recall here.

## Layout

```
harmonia/
  model.py       severity, dimensions, defects, gate result
  profile.py     column profiling, candidate keys, code-list detection
  rules.py       YAML-configured data quality rule engine
  valuemap.py    harmonisation and unmapped-value detection
  match.py       deterministic matching, survivorship, CVI business partners
  integrity.py   orphan references and duplicate business keys
  gate.py        the pre-load hold decision
  reconcile.py   counts, control totals, field comparison
  report.py      the Excel workbook
  pipeline.py    the end-to-end run for one domain
config/          material.yaml, business_partner.yaml
data/            two legacy material extracts, one partner extract, scope files
tests/           144 tests
```

## Licence

MIT.
