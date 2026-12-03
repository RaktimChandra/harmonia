"""Value mapping and harmonisation.

When several legacy ERP instances collapse into one target instance, the same
business concept arrives under different codes: one system books a unit of
measure as "EA", another as "PC", a third as "EACH". The target accepts one.

The single largest cause of a failed master data load is an unmapped value
discovered at load time rather than at design time. So this module treats an
unmapped value as a first-class, blocking finding that is reported *before*
the load, with the exact source values and the record counts behind them —
which is what the domain lead needs in order to go and agree the mapping with
the business.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import yaml

from .profile import normalise


@dataclass
class FieldMap:
    """Source-to-target mapping for one field.

    `pass_through` means the target accepts the source value unchanged for any
    value not otherwise mapped — correct for free text, wrong for a code list,
    which is why it has to be stated explicitly rather than assumed.
    """

    field_name: str
    mapping: dict[str, str]
    pass_through: bool = False
    default: str | None = None

    def lookup(self, raw: object) -> tuple[str | None, bool]:
        """Map one value.

        Returns (target_value, mapped). `mapped` is False when the value is
        unmapped and no fallback applies, which is the case that blocks a load.
        An empty source value is not an unmapped value — it is a completeness
        defect, and the rule engine already owns it.
        """
        value = normalise(raw)
        if value == "":
            return "", True

        hit = self.mapping.get(value.upper())
        if hit is not None:
            return hit, True
        if self.default is not None:
            return self.default, True
        if self.pass_through:
            return value, True
        return None, False


@dataclass
class UnmappedValue:
    """One source value with no route into the target, and its blast radius."""

    field_name: str
    value: str
    record_count: int
    source_systems: list[str] = field(default_factory=list)
    example_keys: list[str] = field(default_factory=list)

    def as_row(self) -> dict[str, Any]:
        return {
            "Field": self.field_name,
            "Unmapped source value": self.value,
            "Records affected": self.record_count,
            "Source systems": ", ".join(self.source_systems),
            "Example records": ", ".join(self.example_keys),
        }


@dataclass
class HarmoniseResult:
    """Outcome of harmonising an extract against the value maps."""

    records: list[dict[str, str]]
    unmapped: list[UnmappedValue]

    @property
    def is_load_ready(self) -> bool:
        """A load is only safe once every value has somewhere to land."""
        return not self.unmapped

    def unmapped_keys(self) -> set[str]:
        """Business keys of every record carrying at least one unmapped value."""
        keys: set[str] = set()
        for item in self.unmapped:
            keys.update(item.example_keys)
        return keys


def load_value_maps(path: str) -> dict[str, FieldMap]:
    """Load the value maps for one domain from YAML.

    Keys are upper-cased on load so that "ea", "EA" and "Ea" resolve to the
    same target value. Legacy extracts are rarely consistent about case, and
    a case-sensitive map turns that into a spurious unmapped value.
    """
    with open(path, encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}

    maps: dict[str, FieldMap] = {}
    for field_name, spec in (config.get("value_maps") or {}).items():
        spec = spec or {}
        raw_map = spec.get("map") or {}
        maps[field_name] = FieldMap(
            field_name=field_name,
            mapping={str(k).strip().upper(): str(v).strip() for k, v in raw_map.items()},
            pass_through=bool(spec.get("pass_through", False)),
            default=(str(spec["default"]).strip() if spec.get("default") is not None else None),
        )
    return maps


def harmonise(
    records: Iterable[dict[str, str]],
    maps: dict[str, FieldMap],
    *,
    key_field: str,
    source_field: str = "source_system",
    max_examples: int = 5,
) -> HarmoniseResult:
    """Apply the value maps to every record, collecting unmapped values.

    Records are returned harmonised regardless; an unmapped value leaves the
    original in place so the defect register and the output file agree about
    what was actually seen. Replacing it with a placeholder would hide the
    problem from anyone reading the file rather than the report.
    """
    out: list[dict[str, str]] = []
    # (field, uppercased value) -> accumulating record of the misses.
    misses: dict[tuple[str, str], UnmappedValue] = {}

    for record in records:
        harmonised = dict(record)
        key = normalise(record.get(key_field)) or "<missing key>"
        source = normalise(record.get(source_field))

        for field_name, field_map in maps.items():
            if field_name not in record:
                continue
            target, mapped = field_map.lookup(record.get(field_name))
            if mapped:
                harmonised[field_name] = target or ""
                continue

            original = normalise(record.get(field_name))
            slot = (field_name, original.upper())
            entry = misses.get(slot)
            if entry is None:
                entry = UnmappedValue(field_name=field_name, value=original, record_count=0)
                misses[slot] = entry
            entry.record_count += 1
            if source and source not in entry.source_systems:
                entry.source_systems.append(source)
            if len(entry.example_keys) < max_examples:
                entry.example_keys.append(key)

        out.append(harmonised)

    unmapped = sorted(
        misses.values(), key=lambda u: (-u.record_count, u.field_name, u.value)
    )
    return HarmoniseResult(records=out, unmapped=unmapped)


def coverage(records: Iterable[dict[str, str]], field_map: FieldMap) -> float:
    """Share of populated values in one field that the map can place.

    Reported per field so a domain lead can see that, say, unit of measure is
    at 100% while sales district sits at 62% and still needs work with the
    business. An aggregate number across all fields hides exactly that.
    """
    seen = 0
    placed = 0
    for record in records:
        value = normalise(record.get(field_map.field_name))
        if value == "":
            continue
        seen += 1
        _, mapped = field_map.lookup(value)
        if mapped:
            placed += 1
    if seen == 0:
        return 1.0
    return placed / seen
