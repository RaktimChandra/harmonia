# Load sequence

Derived from the `references` declared by each domain config, so it cannot
drift from the dependencies the pipeline actually checks.

**Wave 1** — `business_partner`, `profit_center`

  no dependency on another domain in scope.

**Wave 2** — `material`

  every domain it references is loaded by wave 1.

## Must already exist in the target

Nothing here loads these. They are referenced by a domain in scope and
are not themselves configured, so they have to be in place before wave 1.

- `company_code` — referenced by `business_partner`
- `plant` — referenced by `material`
- `company_code` — referenced by `profit_center`
