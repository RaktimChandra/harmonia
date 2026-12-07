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
from datetime import date, datetime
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


_COMPARATORS: dict[str, Callable[[Any, Any], bool]] = {
    "lte": lambda a, b: a <= b,
    "lt": lambda a, b: a < b,
    "gte": lambda a, b: a >= b,
    "gt": lambda a, b: a > b,
    "eq": lambda a, b: a == b,
    "neq": lambda a, b: a != b,
}


def _coerce_for_comparison(left: str, right: str) -> tuple[Any, Any]:
    """Compare as numbers when both sides are numeric, else as dates, else text.

    Comparing "9" and "10" as text puts 9 after 10, which would pass a
    valid_from <= valid_to rule on a pair that is actually inverted.
    """
    try:
        return float(left.replace(",", "")), float(right.replace(",", ""))
    except ValueError:
        pass
    left_date, right_date = _parse_date(left), _parse_date(right)
    if left_date is not None and right_date is not None:
        return left_date, right_date
    return left.upper(), right.upper()


def _cross_field(rule: Rule, record: dict[str, str]) -> bool:
    """Compare this field against another field on the same record.

    Single-field rules cannot see that a validity period runs backwards, or
    that a minimum order quantity exceeds the maximum. Those only show up when
    two fields are read together.
    """
    other = normalise(record.get(rule.params["other_field"]))
    value = normalise(record.get(rule.field_name))
    if value == "" or other == "":
        # Either side missing is a completeness question, already owned.
        return True
    left, right = _coerce_for_comparison(value, other)
    return _COMPARATORS[rule.params["compare"]](left, right)


_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y", "%Y%m%d", "%d-%b-%Y")


def _parse_date(raw: str) -> date | None:
    """Parse a date in any of the formats legacy extracts commonly emit."""
    text = normalise(raw)
    if text == "":
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _date_valid(rule: Rule, record: dict[str, str]) -> bool:
    """Field parses as a real date, and sits inside any stated bounds.

    SAP's "no end date" sentinel 9999-12-31 is accepted explicitly rather than
    failing an upper bound: it is a legitimate value meaning open-ended, and
    rejecting it would hold back every record with an unlimited validity.
    """
    value = normalise(record.get(rule.field_name))
    if value == "":
        return True
    parsed = _parse_date(value)
    if parsed is None:
        return False
    if parsed == date(9999, 12, 31):
        return True
    not_before = rule.params.get("not_before")
    not_after = rule.params.get("not_after")
    if not_before and parsed < _parse_date(str(not_before)):
        return False
    if not_after and parsed > _parse_date(str(not_after)):
        return False
    return True


def _gtin_check_digit(rule: Rule, record: dict[str, str]) -> bool:
    """Validate a GTIN/EAN check digit (GTIN-8, 12, 13 or 14).

    Worth a rule of its own for a consumer-goods catalogue: a GTIN with a bad
    check digit scans as nothing at the till and nothing at the warehouse door,
    and the error is invisible to every length and pattern check because the
    number is the right shape.
    """
    value = normalise(record.get(rule.field_name))
    if value == "":
        return True
    if not value.isdigit() or len(value) not in (8, 12, 13, 14):
        return False
    digits = [int(d) for d in value]
    body, check = digits[:-1], digits[-1]
    # Weights alternate 3 and 1 from the rightmost body digit leftwards.
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


_CHECKERS: dict[str, RuleChecker] = {
    "required": _required,
    "pattern": _pattern,
    "allowed_values": _allowed_values,
    "max_length": _max_length,
    "numeric_range": _numeric_range,
    "conditional_required": _conditional_required,
    "cross_field": _cross_field,
    "date_valid": _date_valid,
    "gtin_check_digit": _gtin_check_digit,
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
    "cross_field": lambda r: (
        f"{r.field_name} is not {_COMPARISON_WORDS[r.params['compare']]} "
        f"{r.params['other_field']}"
    ),
    "date_valid": lambda r: f"{r.field_name} is not a usable date",
    "gtin_check_digit": lambda r: (
        f"{r.field_name} fails its GTIN check digit, so the barcode will not scan"
    ),
}

_COMPARISON_WORDS = {
    "lte": "on or before",
    "lt": "before",
    "gte": "on or after",
    "gt": "after",
    "eq": "equal to",
    "neq": "different from",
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
    "cross_field": ("other_field", "compare"),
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
    if kind == "cross_field" and params["compare"] not in _COMPARATORS:
        valid = ", ".join(sorted(_COMPARATORS))
        raise ValueError(
            f"rule {rule_id}: unknown comparison {params['compare']!r}; expected {valid}"
        )
    for bound in ("not_before", "not_after"):
        if kind == "date_valid" and params.get(bound) and _parse_date(str(params[bound])) is None:
            raise ValueError(f"rule {rule_id}: {bound} is not a readable date")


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
