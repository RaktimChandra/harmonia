"""Domain types shared across the pipeline.

The vocabulary here is deliberately the vocabulary an MDM team uses, not a
generic ETL one: a *defect* is raised against a *record* in a *domain* by a
*rule*, and it either blocks the load or it does not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any


class Severity(IntEnum):
    """How a defect is treated at the pre-load gate.

    BLOCKING defects fail the gate: the record is held back. ADVISORY defects
    are reported and the record still loads. The distinction is a business
    decision, not a technical one — a missing base unit of measure stops a
    material from being usable, a missing long description does not.
    """

    ADVISORY = 1
    BLOCKING = 2

    @classmethod
    def parse(cls, raw: str) -> "Severity":
        key = str(raw).strip().upper()
        if key not in cls.__members__:
            valid = ", ".join(sorted(cls.__members__))
            raise ValueError(f"unknown severity {raw!r}; expected one of {valid}")
        return cls[key]


class Dimension(IntEnum):
    """Data quality dimensions, in the order a defect register reads best.

    These are the standard DAMA dimensions. Carrying the dimension on every
    rule is what lets the scorecard say *how* data is bad, not just how much.
    """

    COMPLETENESS = 1
    VALIDITY = 2
    CONSISTENCY = 3
    UNIQUENESS = 4
    INTEGRITY = 5
    CONFORMITY = 6

    @classmethod
    def parse(cls, raw: str) -> "Dimension":
        key = str(raw).strip().upper()
        if key not in cls.__members__:
            valid = ", ".join(sorted(cls.__members__))
            raise ValueError(f"unknown dimension {raw!r}; expected one of {valid}")
        return cls[key]


@dataclass(frozen=True)
class Defect:
    """One rule failing against one record.

    `record_key` is the business key, not a row number, so a defect stays
    meaningful after the extract is re-run and the row order changes.
    """

    domain: str
    record_key: str
    rule_id: str
    field_name: str
    dimension: Dimension
    severity: Severity
    message: str
    observed: Any = None
    source_system: str = ""

    def as_row(self) -> dict[str, Any]:
        """Flatten for the defect register. Column order is the dict order."""
        return {
            "Domain": self.domain,
            "Source system": self.source_system,
            "Record key": self.record_key,
            "Rule": self.rule_id,
            "Field": self.field_name,
            "Dimension": self.dimension.name.title(),
            "Severity": self.severity.name.title(),
            "Issue": self.message,
            "Observed value": "" if self.observed is None else str(self.observed),
        }


@dataclass
class FieldProfile:
    """Column-level profile of one field in one source extract."""

    field_name: str
    total: int
    populated: int
    distinct: int
    blanks: int
    samples: list[str] = field(default_factory=list)

    @property
    def completeness(self) -> float:
        """Share of rows where the field carries a value, 0.0 when empty."""
        if self.total == 0:
            return 0.0
        return self.populated / self.total

    @property
    def is_candidate_key(self) -> bool:
        """True when the field is fully populated and fully distinct.

        Candidate keys matter at migration time: they are what a value map and
        a reconciliation can safely join on.
        """
        return self.total > 0 and self.populated == self.total and self.distinct == self.total


@dataclass
class GateResult:
    """Outcome of the pre-load gate for one domain."""

    domain: str
    total_records: int
    load_ready_keys: list[str]
    held_keys: list[str]
    defects: list[Defect]

    @property
    def held(self) -> int:
        return len(self.held_keys)

    @property
    def load_ready(self) -> int:
        return len(self.load_ready_keys)

    @property
    def pass_rate(self) -> float:
        """Share of records clearing the gate, 1.0 when there is nothing to load."""
        if self.total_records == 0:
            return 1.0
        return self.load_ready / self.total_records

    @property
    def blocking_defects(self) -> list[Defect]:
        return [d for d in self.defects if d.severity is Severity.BLOCKING]

    def scorecard(self) -> dict[str, int]:
        """Defect counts by dimension, for the data quality scorecard.

        Every dimension appears, including those with no defects — a scorecard
        that silently omits a dimension reads as though it was never checked.
        """
        counts = {d.name.title(): 0 for d in Dimension}
        for defect in self.defects:
            counts[defect.dimension.name.title()] += 1
        return counts
