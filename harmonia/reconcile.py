"""Post-load reconciliation.

Reconciliation is designed before the load, not after it. The question it
answers is narrow and absolute: did every record we sent arrive, and did it
arrive unchanged?

Three checks, in the order a migration team runs them:

  1. Counts     — did the number of records change between send and arrival?
  2. Control    — do the numeric totals agree? A count can match while values
     totals        are silently truncated or rescaled by a target field type.
  3. Field      — for the records present on both sides, does every field
     compare      still hold the value we sent?

A load that passes counts but fails control totals is the dangerous case: it
looks successful on the dashboard and is wrong in the ledger.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .profile import normalise


@dataclass
class CountCheck:
    sent: int
    loaded: int

    @property
    def difference(self) -> int:
        return self.loaded - self.sent

    @property
    def passed(self) -> bool:
        return self.sent == self.loaded


@dataclass
class ControlTotal:
    field_name: str
    sent: float
    loaded: float
    tolerance: float = 0.01

    @property
    def difference(self) -> float:
        return round(self.loaded - self.sent, 6)

    @property
    def passed(self) -> bool:
        return abs(self.difference) <= self.tolerance


@dataclass
class FieldMismatch:
    record_key: str
    field_name: str
    sent: str
    loaded: str

    def as_row(self) -> dict[str, Any]:
        return {
            "Record key": self.record_key,
            "Field": self.field_name,
            "Value sent": self.sent,
            "Value in target": self.loaded,
        }


@dataclass
class ReconciliationResult:
    domain: str
    counts: CountCheck
    control_totals: list[ControlTotal]
    missing_keys: list[str]
    unexpected_keys: list[str]
    mismatches: list[FieldMismatch] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """The load reconciles only when every check passes.

        Deliberately strict. A reconciliation that reports "mostly fine" is
        one nobody acts on.
        """
        return (
            self.counts.passed
            and all(t.passed for t in self.control_totals)
            and not self.missing_keys
            and not self.unexpected_keys
            and not self.mismatches
        )

    def summary(self) -> dict[str, Any]:
        return {
            "Domain": self.domain,
            "Records sent": self.counts.sent,
            "Records in target": self.counts.loaded,
            "Count difference": self.counts.difference,
            "Missing in target": len(self.missing_keys),
            "Unexpected in target": len(self.unexpected_keys),
            "Field mismatches": len(self.mismatches),
            "Control totals failed": sum(1 for t in self.control_totals if not t.passed),
            "Result": "RECONCILED" if self.passed else "NOT RECONCILED",
        }


def _to_number(raw: object) -> float | None:
    value = normalise(raw)
    if value == "":
        return None
    try:
        return float(value.replace(",", ""))
    except ValueError:
        return None


def control_total(records: Iterable[dict[str, str]], field_name: str) -> float:
    """Sum one numeric field across records, ignoring values that are not numbers.

    Non-numeric values are skipped rather than treated as zero: a field that is
    text on one side and numeric on the other should surface as a field
    mismatch, not quietly drag a control total toward zero.
    """
    total = 0.0
    for record in records:
        number = _to_number(record.get(field_name))
        if number is not None:
            total += number
    return round(total, 6)


def reconcile(
    sent: Iterable[dict[str, str]],
    loaded: Iterable[dict[str, str]],
    *,
    domain: str,
    key_field: str,
    compare_fields: Sequence[str] = (),
    total_fields: Sequence[str] = (),
    tolerance: float = 0.01,
) -> ReconciliationResult:
    """Reconcile what was sent against what the target now holds."""
    sent = list(sent)
    loaded = list(loaded)

    sent_by_key = {normalise(r.get(key_field)): r for r in sent if normalise(r.get(key_field))}
    loaded_by_key = {
        normalise(r.get(key_field)): r for r in loaded if normalise(r.get(key_field))
    }

    missing = sorted(set(sent_by_key) - set(loaded_by_key))
    unexpected = sorted(set(loaded_by_key) - set(sent_by_key))

    mismatches: list[FieldMismatch] = []
    for key in sorted(set(sent_by_key) & set(loaded_by_key)):
        for field_name in compare_fields:
            before = normalise(sent_by_key[key].get(field_name))
            after = normalise(loaded_by_key[key].get(field_name))
            if before != after:
                mismatches.append(
                    FieldMismatch(
                        record_key=key, field_name=field_name, sent=before, loaded=after
                    )
                )

    totals = [
        ControlTotal(
            field_name=name,
            sent=control_total(sent, name),
            loaded=control_total(loaded, name),
            tolerance=tolerance,
        )
        for name in total_fields
    ]

    return ReconciliationResult(
        domain=domain,
        counts=CountCheck(sent=len(sent), loaded=len(loaded)),
        control_totals=totals,
        missing_keys=missing,
        unexpected_keys=unexpected,
        mismatches=mismatches,
    )
