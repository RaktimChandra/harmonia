"""Referential integrity — orphan detection across master data objects.

Master data objects reference one another: a material is extended to a plant,
a customer is assigned to a sales organisation, a vendor sits under a purchasing
organisation. When one legacy instance is migrated without the object it
depends on, the record loads and then fails the first time somebody transacts
on it.

These are the "orphan data" findings the migration plan has to close before
go-live, and they are invisible to any rule that looks at one record in
isolation — which is why they get their own pass.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .model import Defect, Dimension, Severity
from .profile import normalise


@dataclass(frozen=True)
class Reference:
    """A declared dependency from one domain's field onto another's key."""

    rule_id: str
    field_name: str
    target_domain: str
    description: str
    severity: Severity = Severity.BLOCKING

    @property
    def message(self) -> str:
        return (
            f"{self.field_name} points at a {self.target_domain} record that is not "
            f"in scope for migration — {self.description}"
        )


def build_key_set(records: Iterable[dict[str, str]], key_field: str) -> set[str]:
    """Collect the populated business keys of a domain, upper-cased."""
    keys = set()
    for record in records:
        value = normalise(record.get(key_field))
        if value:
            keys.add(value.upper())
    return keys


def check_references(
    records: Iterable[dict[str, str]],
    references: Iterable[Reference],
    known_keys: dict[str, set[str]],
    *,
    domain: str,
    key_field: str,
    source_field: str = "source_system",
) -> list[Defect]:
    """Raise a defect for each reference that points nowhere.

    A blank reference is left alone: whether the field is mandatory is a
    completeness question the rule engine already answers, and raising it here
    too would double-count one missing value as two defects.
    """
    references = list(references)
    defects: list[Defect] = []

    for record in records:
        key = normalise(record.get(key_field)) or "<missing key>"
        source = normalise(record.get(source_field))
        for reference in references:
            value = normalise(record.get(reference.field_name))
            if value == "":
                continue
            target = known_keys.get(reference.target_domain, set())
            if value.upper() in target:
                continue
            defects.append(
                Defect(
                    domain=domain,
                    record_key=key,
                    rule_id=reference.rule_id,
                    field_name=reference.field_name,
                    dimension=Dimension.INTEGRITY,
                    severity=reference.severity,
                    message=reference.message,
                    observed=value,
                    source_system=source,
                )
            )
    return defects


def find_duplicate_keys(
    records: Iterable[dict[str, str]],
    *,
    domain: str,
    key_field: str,
    source_field: str = "source_system",
) -> list[Defect]:
    """Raise a defect where one business key appears on several records.

    Within a single source extract this is a genuine uniqueness breach. Across
    merged extracts it usually means two legacy systems reused the same number
    for different things, which is worse — a straight load would silently
    overwrite one with the other.
    """
    seen: dict[str, list[dict[str, str]]] = {}
    for record in records:
        value = normalise(record.get(key_field))
        if value == "":
            continue
        seen.setdefault(value.upper(), []).append(record)

    defects: list[Defect] = []
    for value, rows in sorted(seen.items()):
        if len(rows) < 2:
            continue
        sources = sorted({normalise(r.get(source_field)) for r in rows if normalise(r.get(source_field))})
        for record in rows:
            defects.append(
                Defect(
                    domain=domain,
                    record_key=normalise(record.get(key_field)),
                    rule_id="DUP-KEY",
                    field_name=key_field,
                    dimension=Dimension.UNIQUENESS,
                    severity=Severity.BLOCKING,
                    message=(
                        f"business key appears on {len(rows)} records "
                        f"({', '.join(sources) or 'single source'}) — a load would "
                        "overwrite one record with another"
                    ),
                    observed=value,
                    source_system=normalise(record.get(source_field)),
                )
            )
    return defects


def parse_references(raw: Iterable[dict[str, Any]]) -> list[Reference]:
    """Build Reference objects from a domain config block."""
    references = []
    for entry in raw or []:
        missing = [k for k in ("id", "field", "target_domain") if k not in entry]
        if missing:
            raise ValueError(f"reference is missing required keys: {', '.join(missing)}")
        references.append(
            Reference(
                rule_id=str(entry["id"]),
                field_name=str(entry["field"]),
                target_domain=str(entry["target_domain"]),
                description=str(entry.get("description", "")).strip()
                or "dependency not described by the rule owner",
                severity=Severity.parse(entry.get("severity", "BLOCKING")),
            )
        )
    return references
