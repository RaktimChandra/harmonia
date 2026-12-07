"""The data requirements specification, generated from the configuration.

Every migration produces a specification document: which fields come across,
what each one must satisfy, how legacy values map onto target values, what the
record depends on, and what happens when a rule fails.

That document is normally written by hand, and it starts drifting from the
rules actually enforced on the first day somebody changes a threshold without
updating the Word file. From then on the team has two sources of truth and no
way to tell which one the load obeyed.

So it is generated. The specification *is* the configuration, rendered for a
reader — which means it cannot be stale, and a reviewer who disagrees with a
line in it is disagreeing with the rule that will actually run.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from .model import Severity
from .rules import Rule

# Rendered in this order: the reader wants to know what blocks a load before
# they want to know what merely gets reported.
_SEVERITY_ORDER = {Severity.BLOCKING: 0, Severity.ADVISORY: 1}


def _rule_requirement(rule: Rule) -> str:
    """One line stating what the field must satisfy, in plain words."""
    params = rule.params
    kind = rule.kind
    if kind == "required":
        return "must be populated"
    if kind == "pattern":
        return f"must match the format `{params['pattern']}`"
    if kind == "allowed_values":
        values = ", ".join(f"`{v}`" for v in params["values"])
        return f"must be one of {values}"
    if kind == "max_length":
        return f"must be at most {params['length']} characters"
    if kind == "numeric_range":
        low, high = params.get("min"), params.get("max")
        if low is not None and high is not None:
            return f"must be a number between {low} and {high}"
        if low is not None:
            return f"must be a number of at least {low}"
        return f"must be a number of at most {high}"
    if kind == "conditional_required":
        trigger = "/".join(f"`{v}`" for v in params["when_value_in"])
        return f"must be populated when `{params['when_field']}` is {trigger}"
    if kind == "cross_field":
        from .rules import _COMPARISON_WORDS

        word = _COMPARISON_WORDS[params["compare"]]
        return f"must be {word} `{params['other_field']}`"
    if kind == "date_valid":
        bounds = []
        if params.get("not_before"):
            bounds.append(f"not before {params['not_before']}")
        if params.get("not_after"):
            bounds.append(f"not after {params['not_after']}")
        suffix = f" ({', '.join(bounds)})" if bounds else ""
        return f"must be a valid date{suffix}"
    if kind == "gtin_check_digit":
        return "must be a GTIN-8/12/13/14 with a valid check digit"
    return kind


def field_inventory(config: Any) -> list[dict[str, Any]]:
    """Every field the configuration touches, and how it is treated.

    Built from the union of the rules, value maps and references rather than
    from a hand-kept list, so a field cannot be governed by a rule and absent
    from the specification at the same time.
    """
    fields: dict[str, dict[str, Any]] = {}

    def slot(name: str) -> dict[str, Any]:
        return fields.setdefault(
            name,
            {
                "Field": name,
                "Key": "Yes" if name == config.key_field else "",
                "Rules": 0,
                "Blocking rules": 0,
                "Value mapped": "",
                "References": "",
            },
        )

    slot(config.key_field)
    for rule in config.rules:
        entry = slot(rule.field_name)
        entry["Rules"] += 1
        if rule.severity is Severity.BLOCKING:
            entry["Blocking rules"] += 1
    for name, field_map in config.value_maps.items():
        entry = slot(name)
        entry["Value mapped"] = "Pass-through" if field_map.pass_through else "Yes"
    for reference in config.references:
        entry = slot(reference.field_name)
        entry["References"] = reference.target_domain

    return [fields[name] for name in sorted(fields)]


def rule_rows(config: Any) -> list[dict[str, Any]]:
    """Every rule as a specification row, blocking first."""
    ordered = sorted(
        config.rules,
        key=lambda r: (_SEVERITY_ORDER[r.severity], r.field_name, r.rule_id),
    )
    return [
        {
            "Rule": rule.rule_id,
            "Field": rule.field_name,
            "Requirement": _rule_requirement(rule),
            "Dimension": rule.dimension.name.title(),
            "Severity": rule.severity.name.title(),
            "If it fails": (
                "Record is held back from the load"
                if rule.severity is Severity.BLOCKING
                else "Record loads; defect is reported"
            ),
            "Why it matters": rule.business_impact,
        }
        for rule in ordered
    ]


def value_map_rows(config: Any) -> list[dict[str, Any]]:
    """Every legacy value and the target value it becomes."""
    rows = []
    for name in sorted(config.value_maps):
        field_map = config.value_maps[name]
        if field_map.pass_through:
            rows.append(
                {
                    "Field": name,
                    "Target value": "(free text)",
                    "Legacy values routed here": "accepted as written",
                }
            )
            continue
        for target in sorted(set(field_map.mapping.values())):
            sources = sorted(k for k, v in field_map.mapping.items() if v == target)
            rows.append(
                {
                    "Field": name,
                    "Target value": target,
                    "Legacy values routed here": ", ".join(sources),
                }
            )
    return rows


def reference_rows(config: Any) -> list[dict[str, Any]]:
    return [
        {
            "Check": reference.rule_id,
            "Field": reference.field_name,
            "Must exist in": reference.target_domain,
            "Severity": reference.severity.name.title(),
            "Why it matters": reference.description,
        }
        for reference in config.references
    ]


def match_rows(config: Any) -> list[dict[str, Any]]:
    rows = []
    for index, strategy in enumerate(config.match_strategies, start=1):
        rows.append(
            {
                "Order": index,
                "Matched on": " + ".join(strategy),
                "Strength": "Strongest" if index == 1 else f"Fallback {index - 1}",
            }
        )
    return rows


def render_markdown(config: Any, *, as_of: date | None = None) -> str:
    """Render the full specification as Markdown."""
    as_of = as_of or date.today()
    out: list[str] = []
    w = out.append

    w(f"# Data requirements specification — {config.domain}")
    w("")
    w(f"Generated from `{config.domain}` configuration on {as_of.isoformat()}.")
    w("")
    w(
        "This document is generated from the rules that actually run. It cannot "
        "describe a requirement the pipeline does not enforce, and it cannot miss "
        "one the pipeline does. If a line here is wrong, the rule behind it is "
        "wrong, and changing the rule changes this document."
    )
    w("")

    w("## Scope")
    w("")
    w(f"- **Domain:** {config.domain}")
    w(f"- **Business key:** `{config.key_field}`")
    w(f"- **Source system field:** `{config.source_field}`")
    w(f"- **Fields governed:** {len(field_inventory(config))}")
    w(f"- **Rules:** {len(config.rules)} "
      f"({sum(1 for r in config.rules if r.severity is Severity.BLOCKING)} blocking)")
    w(f"- **Referential dependencies:** {len(config.references)}")
    w("")

    w("## Field inventory")
    w("")
    _table(w, field_inventory(config))

    w("## Data quality rules")
    w("")
    w(
        "A **blocking** rule holds its record back from the load. An **advisory** "
        "rule reports and lets the record through. Which one a rule is, is a "
        "business decision, not a technical one."
    )
    w("")
    _table(w, rule_rows(config))

    if config.value_maps:
        w("## Value mapping")
        w("")
        w(
            "Legacy values on the right become the target value on the left. A "
            "legacy value that appears in neither this table nor a later agreed "
            "mapping blocks its records: it is reported before the load rather "
            "than discovered during one."
        )
        w("")
        _table(w, value_map_rows(config))

    if config.references:
        w("## Referential dependencies")
        w("")
        w(
            "These are the orphan checks. The record itself may be valid while "
            "what it points at is not in migration scope."
        )
        w("")
        _table(w, reference_rows(config))

    if config.match_strategies:
        w("## Duplicate matching and survivorship")
        w("")
        w(
            "Strategies are tried in order, strongest evidence first. A record "
            "joins at most one group, under the strongest basis available to it. "
            "Matching is deterministic, so every merge can be explained to the "
            "business owner who challenges it."
        )
        w("")
        _table(w, match_rows(config))
        if config.source_priority:
            w(
                "**Survivorship order:** "
                + " → ".join(f"`{s}`" for s in config.source_priority)
                + ". For each field the value comes from the highest-priority source "
                "that actually populated it; a source not listed here sorts last."
            )
            w("")

    w("## How a record is treated")
    w("")
    w("1. The extract is profiled: completeness, distinct values, candidate keys.")
    w("2. Legacy values are harmonised onto the target value set.")
    w("3. Every rule above is tested against every record.")
    w("4. Orphan references and duplicate business keys are checked.")
    w("5. Records with any blocking defect, or any unmapped value, are **held back**.")
    w("6. The remainder becomes the load file; everything held becomes the defect register.")
    w("7. After the load, counts, control totals and field values are reconciled.")
    w("")

    return "\n".join(out)


def _table(write: Any, rows: Sequence[dict[str, Any]]) -> None:
    """Write rows as a Markdown table, or a note when there are none."""
    if not rows:
        write("_None configured._")
        write("")
        return
    headers = list(rows[0].keys())
    write("| " + " | ".join(headers) + " |")
    write("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        cells = [str(row.get(h, "")).replace("\n", " ").replace("|", "\\|") for h in headers]
        write("| " + " | ".join(cells) + " |")
    write("")


def write_markdown(config: Any, path: str | Path, *, as_of: date | None = None) -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(config, as_of=as_of), encoding="utf-8")
    return str(path)


def write_workbook_spec(config: Any, path: str | Path) -> str:
    """Write the same specification as an Excel workbook.

    Markdown for the repository and the pull request; Excel for the business
    owner who will review it, comment on it, and sign it off.
    """
    from .report import write_workbook

    sheets: dict[str, Sequence[dict[str, Any]]] = {
        "Scope": [
            {"Item": "Domain", "Value": config.domain},
            {"Item": "Business key", "Value": config.key_field},
            {"Item": "Fields governed", "Value": len(field_inventory(config))},
            {"Item": "Rules", "Value": len(config.rules)},
            {
                "Item": "Blocking rules",
                "Value": sum(1 for r in config.rules if r.severity is Severity.BLOCKING),
            },
            {"Item": "Referential dependencies", "Value": len(config.references)},
            {"Item": "Generated", "Value": date.today().isoformat()},
        ],
        "Field inventory": field_inventory(config),
        "Data quality rules": rule_rows(config),
        "Value mapping": value_map_rows(config),
        "Referential dependencies": reference_rows(config),
        "Matching": match_rows(config),
    }
    return write_workbook(str(path), sheets)
