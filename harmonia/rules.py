"""The data quality rule engine.

Rules live in YAML, not in code, because the people who own them are data
stewards and Business Information Experts rather than developers. Adding a
rule for a new regulatory requirement should be a config change reviewed by
the domain lead, not a release.

Every rule carries a `business_impact` line. A rule that cannot say what
breaks downstream when it fails is a rule nobody can prioritise, and a defect
register sorted by "severity" alone gives a migration team no way to choose
what to fix first.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Callable

import yaml

from .model import Defect, Dimension, Severity
from .profile import normalise

# Rule kinds the engine understands. Each maps to a checker below.
RuleChecker = Callable[["Rule", dict[str, str]], bool]


@dataclass(frozen=True)
class Rule:
    """One data quality rule, as loaded from config."""

    rule_id: str
    field_name: str
    kind: str
    dimension: Dimension
    severity: Severity
    business_impact: str
    params: dict[str, Any]

    @property
    def message(self) -> str:
        """Human-readable statement of what failed, including the impact.

        The impact travels with the defect so the register is actionable by
        someone who was not in the room when the rule was written.
        """
        return f"{_DESCRIBERS[self.kind](self)} — {self.business_impact}"


def _required(rule: Rule, record: dict[str, str]) -> bool:
    return normalise(record.get(rule.field_name)) != ""


def _pattern(rule: Rule, record: dict[str, str]) -> bool:
    value = normalise(record.get(rule.field_name))
    if value == "":
        # An absent value is a completeness problem, not a validity one.
        # Reporting it twice inflates the defect count and sends the steward
        # chasing two tickets for one missing field.
        return True
    return re.fullmatch(rule.params["pattern"], value) is not None


def _allowed_values(rule: Rule, record: dict[str, str]) -> bool:
    value = normalise(record.get(rule.field_name))
    if value == "":
        return True
    allowed = {str(v).strip().upper() for v in rule.params["values"]}
    return value.upper() in allowed


def _max_length(rule: Rule, record: dict[str, str]) -> bool:
    value = normalise(record.get(rule.field_name))
    return len(value) <= int(rule.params["length"])


def _numeric_range(rule: Rule, record: dict[str, str]) -> bool:
    value = normalise(record.get(rule.field_name))
    if value == "":
        return True
    try:
        number = float(value)
    except ValueError:
        return False
    low = rule.params.get("min")
    high = rule.params.get("max")
    if low is not None and number < float(low):
        return False
    if high is not None and number > float(high):
        return False
    return True


def _conditional_required(rule: Rule, record: dict[str, str]) -> bool:
    """Field is required only when another field holds one of given values.

    This is the rule kind that encodes real business logic: a material only
    needs a shelf-life in days when it is flagged as batch-managed, so making
    shelf-life unconditionally required would raise thousands of false defects
    on materials that legitimately have none.
    """
    trigger_field = rule.params["when_field"]
    trigger_values = {str(v).strip().upper() for v in rule.params["when_value_in"]}
    trigger = normalise(record.get(trigger_field)).upper()
    if trigger not in trigger_values:
        return True
    return normalise(record.get(rule.field_name)) != ""


_CHECKERS: dict[str, RuleChecker] = {
    "required": _required,
    "pattern": _pattern,
    "allowed_values": _allowed_values,
    "max_length": _max_length,
    "numeric_range": _numeric_range,
    "conditional_required": _conditional_required,
}

_DESCRIBERS: dict[str, Callable[[Rule], str]] = {
    "required": lambda r: f"{r.field_name} is mandatory and is blank",
    "pattern": lambda r: f"{r.field_name} does not match the required format",
    "allowed_values": lambda r: f"{r.field_name} is outside the agreed value set",
    "max_length": lambda r: (
        f"{r.field_name} exceeds the target field length of {r.params['length']}"
    ),
    "numeric_range": lambda r: f"{r.field_name} is outside the permitted range",
    "conditional_required": lambda r: (
        f"{r.field_name} is required when {r.params['when_field']} is "
        f"{'/'.join(str(v) for v in r.params['when_value_in'])}, and is blank"
    ),
}


def parse_rule(raw: dict[str, Any]) -> Rule:
    """Build one Rule from its config entry, failing loudly on a bad kind.

    A silently ignored rule is worse than a crash: the migration team believes
    a check is running when it is not, and the defect never surfaces until the
    load fails in the target system.
    """
    missing = [k for k in ("id", "field", "kind", "dimension", "severity") if k not in raw]
    if missing:
        raise ValueError(f"rule is missing required keys: {', '.join(missing)}")

    kind = str(raw["kind"]).strip()
    if kind not in _CHECKERS:
        valid = ", ".join(sorted(_CHECKERS))
        raise ValueError(f"rule {raw['id']}: unknown kind {kind!r}; expected one of {valid}")

    params = dict(raw.get("params") or {})
    _validate_params(str(raw["id"]), kind, params)

    return Rule(
        rule_id=str(raw["id"]),
        field_name=str(raw["field"]),
        kind=kind,
        dimension=Dimension.parse(raw["dimension"]),
        severity=Severity.parse(raw["severity"]),
        business_impact=str(raw.get("business_impact", "")).strip()
        or "impact not stated by the rule owner",
        params=params,
    )


_REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "pattern": ("pattern",),
    "allowed_values": ("values",),
    "max_length": ("length",),
    "conditional_required": ("when_field", "when_value_in"),
}


def _validate_params(rule_id: str, kind: str, params: dict[str, Any]) -> None:
    for key in _REQUIRED_PARAMS.get(kind, ()):
        if key not in params:
            raise ValueError(f"rule {rule_id}: kind {kind!r} needs a {key!r} param")
    if kind == "numeric_range" and "min" not in params and "max" not in params:
        raise ValueError(f"rule {rule_id}: numeric_range needs at least one of min/max")
    if kind == "pattern":
        try:
            re.compile(str(params["pattern"]))
        except re.error as exc:
            raise ValueError(f"rule {rule_id}: pattern does not compile: {exc}") from exc


def load_rules(path: str) -> list[Rule]:
    """Load the rule set for one domain from a YAML config file."""
    with open(path, encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    return [parse_rule(raw) for raw in config.get("rules", [])]


def evaluate(
    rules: Iterable[Rule],
    records: Iterable[dict[str, str]],
    *,
    domain: str,
    key_field: str,
    source_field: str = "source_system",
) -> list[Defect]:
    """Run every rule against every record and collect the defects."""
    rules = list(rules)
    defects: list[Defect] = []
    for record in records:
        key = normalise(record.get(key_field)) or "<missing key>"
        source = normalise(record.get(source_field))
        for rule in rules:
            if _CHECKERS[rule.kind](rule, record):
                continue
            defects.append(
                Defect(
                    domain=domain,
                    record_key=key,
                    rule_id=rule.rule_id,
                    field_name=rule.field_name,
                    dimension=rule.dimension,
                    severity=rule.severity,
                    message=rule.message,
                    observed=normalise(record.get(rule.field_name)),
                    source_system=source,
                )
            )
    return defects
