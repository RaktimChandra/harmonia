# Harmonia

Master data migration readiness for an ERP carve-out.

```
legacy extracts ─┬─ profile ─ harmonise ─ rules ─ orphans & duplicates ─ waivers ─ gate ─┬─ load file
                 │                                                                       └─ defect register
                 ├─ mapping export → the business decides → mapping import
                 ├─ spec           → the data requirements document
                 ├─ plan           → the load sequence across domains
                 ├─ delta          → what moved since last week
                 └─ reconcile      → did the load arrive intact
```

**387 tests, 97% coverage.** No network, no database, no credentials. Runs on
the sample extracts in `data/` out of the box.

## The problem

When a business separates from a parent group, its master data has to come
with it. Several legacy ERP instances collapse into one target instance, and
the same real-world thing arrives under different codes, different numbers,
and sometimes as two records that are secretly one company.

The expensive failure is discovering that at load time. A material that loads
with a unit of measure the target does not recognise is not a load error — it
is a record that sits there looking fine until somebody tries to transact on
it. Harmonia front-loads those findings: everything it reports, it reports
*before* the load, with the record counts behind it, so the decisions get made
while they are still cheap.

## What it does

**Profiles** each extract — completeness, distinct values, candidate keys, and
which fields behave like code lists and therefore need a value map.

**Harmonises** legacy value sets onto the target's. `EA`, `EACH`, `PC` and
`UNIT` all mean one thing; the target accepts one. A source value with nowhere
to land is a blocking finding with its blast radius attached, not a silent
pass-through.

**Tests data quality rules** that live in YAML, because the people who own them
are data stewards rather than developers. Nine rule kinds, including
cross-field comparison, date validity across the six formats legacy extracts
emit, and GTIN check digits. Every rule carries a `business_impact` line.

**Finds orphans and duplicates** — a material extended to a plant that is not
in migration scope; a business key that appears on two records, where a
straight load would overwrite one with the other.

**Resolves customer–vendor integration.** In the legacy ECC model a customer
and a vendor are separate objects; in S/4HANA both are roles on a single
Business Partner. A distributor that sells your product and also invoices you
for cold-chain logistics arrives as two unrelated records and must leave as one
partner with two roles. Matching is deterministic, and golden records carry
field-level survivorship with full provenance.

**Rounds unmapped values through the business.** Export a workbook, get
decisions back, validate them, turn them into config. The migration team never
invents the meaning of a code.

**Records waivers** — defects the business has accepted, each with an owner, a
reason and an expiry. A waiver downgrades; it never deletes.

**Gates the load.** Records with blocking defects are held back, so the load
file is clean and the defect register is the only thing left to work.

**Sequences the load** across domains, derived from the dependencies the
configs already declare.

**Compares runs.** Readiness runs weekly; the useful output is the movement.

**Reconciles afterwards** — counts, control totals, field-by-field.

## Running it

```bash
pip install -e .

# What is actually in the extract?
harmonia profile --source data/material_legacy_eu.csv data/material_legacy_in.csv

# Full readiness run for one domain
harmonia run \
  --config  config/material.yaml \
  --source  data/material_legacy_eu.csv data/material_legacy_in.csv \
  --scope   data/scope_plant.csv data/scope_profit_center.csv \
  --waivers config/waivers.yaml \
  --out     out

# Ask the business about the values nothing maps
harmonia mapping export --config config/material.yaml --source data/*.csv
harmonia mapping import --workbook returned.xlsx --config config/material.yaml \
                        --strict-targets

# The specification, the load sequence, the weekly movement
harmonia spec  --config config/material.yaml
harmonia plan  --config config/profit_center.yaml config/material.yaml \
                        config/business_partner.yaml
harmonia delta --before out/week1.json --after out/week2.json

# After the load
harmonia reconcile --sent out/material_load_ready.csv --loaded from_target.csv \
                   --key material_number --compare material_description \
                   --total gross_weight
```

`run --strict`, `delta` and `plan` exit non-zero on a bad outcome, so they can
sit in a pipeline as gates. `reconcile` exits non-zero when the load does not
reconcile.

### What a run reports

Material master, 60 records across two legacy instances:

```
Records in scope  : 60
Load ready        : 52  (86.7%)
Held at gate      : 8
Defects           : 15 (7 blocking)
Defects waived    : 2
Unmapped values   : 2

Defects by dimension:
  Completeness   3      Uniqueness     0
  Validity       3      Integrity      3
  Consistency    2      Conformity     4

Unmapped source values (these block the load):
  material_type          'KITTING'          1 record(s)
  storage_condition      'DEEP_CHILL'       1 record(s)
```

Business partner master, 36 records across three source systems: 80.6% ready,
6 duplicate groups, **4 customer+vendor merges**, one genuine country-code
error (`PTG`).

Profit centre master, 16 records: 68.8% ready — an inverted validity period, a
code outside the naming standard, an out-of-scope company code.

Load sequence across the three: `profit_center` and `business_partner` in wave
1, `material` in wave 2.

## The workbook

The audience is a data steward and a domain lead. They work in Excel, they
filter and sort, and they hand tabs to business owners. So
`out/<domain>_readiness.xlsx` has frozen headers and autofilters throughout:

| Sheet | What it holds |
|---|---|
| Summary | Records in scope, load ready, held, pass rate, defect counts |
| Source profile | Completeness, distinct values and candidate keys as the data arrived |
| Quality scorecard | Defects by dimension, and per 1,000 records |
| Defect register | One row per defect, blocking rows highlighted, business impact in the message |
| Unmapped values | Each unmapped source value with its record count and source systems |
| Mapping coverage | Per-field mapping coverage, worst first |
| Waiver register | Accepted defects, soonest to expire first |
| Duplicate groups | What matched, on what basis, which records merged |
| Business Partner merges | The customer+vendor pairs that become one partner |

## Decisions worth defending

**Rules in config, not code.** Adding a rule for a new regulatory requirement
should be a config change reviewed by the domain lead, not a release. An
unknown rule kind raises at load rather than being skipped — a silently ignored
rule is worse than a crash, because the team believes a check is running when
it is not.

**One gap is one defect.** A blank field raises a completeness defect and is
then skipped by the validity and integrity checks. Counting it three times
inflates the register and sends the steward chasing three tickets for one
missing value.

**A missing scope is a skip, not a failure.** An unchecked dependency is
reported as unchecked. Treating "no scope supplied" as "an empty scope" marked
every record an orphan, which buried the real findings — that bug is in the
history, and the regression test is in `test_pipeline.py`.

**Matching is deterministic, not fuzzy.** A migration team has to explain to a
business owner why two records were merged. "The similarity score was 0.87" is
not an explanation that survives an audit. Strategies are tried strongest-first,
and a record joins at most one group.

**A match key is never built from a blank.** It would collide every incomplete
record with every other — the classic way an automated merge destroys good data.

**Survivorship is field-level.** For each field the value comes from the
highest-priority source that actually populated it, and the provenance is kept.
Taking the whole record from the winner discards fields only the other system
holds.

**A waiver downgrades, never deletes.** An accepted problem is still a problem
the business should see every week. And every waiver expires — an open-ended
acceptance is how a temporary exception becomes permanent debt.

**The specification is generated.** It cannot describe a requirement the
pipeline does not enforce, and it cannot miss one it does. A test asserts the
checked-in documents still match the live config.

**Cycles are reported, not broken.** A cycle in the load graph means a two-pass
load, and choosing which object gets the shell pass is a migration decision.

**Everything stays a string.** Extracts are read without type inference,
because inference turns `0012345` into `12345` and silently stops it matching
anything in the target.

## What it is not

It does not connect to SAP. Extraction and loading belong to the migration
cockpit and the people who own the target system; Harmonia works on the files
either side of that and has no business holding production credentials.

It does not fix data. It identifies, quantifies, and holds. The correction is a
business decision made by the people who own the records — a tool that silently
"cleans" master data is a tool that quietly invents it.

It does not do fuzzy matching. Explainability was worth more than recall here.

## Layout

```
harmonia/
  model.py       severity, dimensions, defects, gate result
  profile.py     column profiling, candidate keys, code-list detection
  rules.py       nine YAML-configured data quality rule kinds
  valuemap.py    harmonisation and unmapped-value detection
  mapping.py     the export/import round trip with the business
  match.py       deterministic matching, survivorship, CVI business partners
  integrity.py   orphan references and duplicate business keys
  waiver.py      accepted defects, with owner and expiry
  gate.py        the pre-load hold decision
  reconcile.py   counts, control totals, field comparison
  delta.py       snapshots and run-over-run movement
  plan.py        load sequencing across domains
  spec.py        the generated data requirements specification
  report.py      the Excel workbooks
  pipeline.py    the end-to-end run for one domain
config/          material, business_partner, profit_center, waivers
data/            legacy extracts for three domains, plus scope files
docs/            generated specifications and load sequence
tests/           387 tests
```

## Licence

MIT.
