"""The value-mapping round trip with the business.

Finding an unmapped legacy value is the easy half. The hard half is that
nobody on the migration team is allowed to decide what it should become: only
the business owns the meaning of a code. So the finding has to leave the tool,
get a decision, and come back.

That round trip is a spreadsheet, because that is what the business will
actually open:

    harmonia mapping export  ->  unmapped values, one per row, with a blank
                                 target column and a decision column
    (the business fills it in and sends it back)
    harmonia mapping import  ->  validated, turned into value-map YAML

Three properties make it safe to run repeatedly:

  * Every row carries its record count, so the business can see what each
    decision costs before making it.
  * A row can be deferred or rejected explicitly. "No decision yet" and
    "decided: do not migrate" are different states, and collapsing them is how
    a value silently slips into a load.
  * Import validates before it writes. A row marked MAP with a blank target,
    or a target outside the agreed target set, fails the import rather than
    producing a config that looks complete and is not.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from openpyxl import load_workbook

from .profile import normalise
from .report import write_workbook
from .valuemap import FieldMap, UnmappedValue

SHEET_NAME = "Value mapping"

COLUMN_FIELD = "Field"
COLUMN_SOURCE = "Source value"
COLUMN_RECORDS = "Records affected"
COLUMN_SYSTEMS = "Source systems"
COLUMN_EXAMPLES = "Example records"
COLUMN_TARGET = "Target value"
COLUMN_DECISION = "Decision"
COLUMN_NOTES = "Notes / owner"

EXPORT_COLUMNS = (
    COLUMN_FIELD,
    COLUMN_SOURCE,
    COLUMN_RECORDS,
    COLUMN_SYSTEMS,
    COLUMN_EXAMPLES,
    COLUMN_TARGET,
    COLUMN_DECISION,
    COLUMN_NOTES,
)


class Decision(Enum):
    """What the business decided about one unmapped source value."""

    MAP = "MAP"
    REJECT = "REJECT"
    DEFER = "DEFER"

    @classmethod
    def parse(cls, raw: str) -> "Decision | None":
        """Parse a decision cell. None means the row was left untouched.

        An empty cell is not an error — it is an undecided row, and the import
        reports it as outstanding rather than guessing on the business's
        behalf.
        """
        text = normalise(raw).upper()
        if text == "":
            return None
        if text not in cls.__members__:
            valid = ", ".join(m.value for m in cls)
            raise ValueError(f"unknown decision {raw!r}; expected one of {valid}, or blank")
        return cls[text]


@dataclass
class MappingRow:
    """One row of the returned workbook, after parsing."""

    field_name: str
    source_value: str
    decision: Decision | None
    target_value: str
    records: int = 0
    notes: str = ""

    @property
    def is_decided(self) -> bool:
        return self.decision is not None


@dataclass
class ImportResult:
    """Outcome of reading a returned mapping workbook."""

    mappings: dict[str, dict[str, str]]
    rejected: list[MappingRow] = field(default_factory=list)
    outstanding: list[MappingRow] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return not self.problems

    @property
    def mapped_count(self) -> int:
        return sum(len(v) for v in self.mappings.values())

    @property
    def outstanding_records(self) -> int:
        """Records still blocked by an undecided value.

        Reported in records rather than rows because one undecided code can
        hold back thousands of materials, and a row count hides that.
        """
        return sum(r.records for r in self.outstanding)

    def summary(self) -> dict[str, Any]:
        return {
            "Values mapped": self.mapped_count,
            "Values rejected": len(self.rejected),
            "Values still undecided": len(self.outstanding),
            "Records blocked by undecided values": self.outstanding_records,
            "Validation problems": len(self.problems),
        }


def export_rows(unmapped: Iterable[UnmappedValue]) -> list[dict[str, Any]]:
    """Build the rows of the request workbook, worst blast radius first."""
    rows = []
    for item in sorted(unmapped, key=lambda u: (-u.record_count, u.field_name, u.value)):
        rows.append(
            {
                COLUMN_FIELD: item.field_name,
                COLUMN_SOURCE: item.value,
                COLUMN_RECORDS: item.record_count,
                COLUMN_SYSTEMS: ", ".join(item.source_systems),
                COLUMN_EXAMPLES: ", ".join(item.example_keys),
                COLUMN_TARGET: "",
                COLUMN_DECISION: "",
                COLUMN_NOTES: "",
            }
        )
    return rows


def known_target_rows(maps: dict[str, FieldMap]) -> list[dict[str, Any]]:
    """The target values already agreed, as a reference sheet.

    Without this the business is asked to invent a target value with no sight
    of the ones already in use, which is how a second code for an existing
    concept gets created during the migration itself.
    """
    rows = []
    for field_name in sorted(maps):
        field_map = maps[field_name]
        if field_map.pass_through:
            continue
        for target in sorted(set(field_map.mapping.values())):
            sources = sorted(k for k, v in field_map.mapping.items() if v == target)
            rows.append(
                {
                    "Field": field_name,
                    "Agreed target value": target,
                    "Legacy values already routed here": ", ".join(sources),
                }
            )
    return rows


def export_request(
    unmapped: Iterable[UnmappedValue],
    maps: dict[str, FieldMap],
    path: str | Path,
) -> str:
    """Write the workbook the business fills in."""
    return write_workbook(
        str(path),
        {
            SHEET_NAME: export_rows(unmapped),
            "Agreed target values": known_target_rows(maps),
            "How to fill this in": _instruction_rows(),
        },
    )


def _instruction_rows() -> list[dict[str, Any]]:
    """Plain instructions, in the workbook, for whoever opens it cold."""
    return [
        {
            "Step": 1,
            "What to do": (
                "Read the 'Records affected' column first. It is how many records "
                "each decision touches."
            ),
        },
        {
            "Step": 2,
            "What to do": (
                "Check the 'Agreed target values' sheet before inventing a new "
                "target. Most legacy codes belong to a target that already exists."
            ),
        },
        {
            "Step": 3,
            "What to do": (
                "Set Decision to MAP and fill Target value, or REJECT if the value "
                "should not migrate, or DEFER if you need more time."
            ),
        },
        {
            "Step": 4,
            "What to do": (
                "Leave Decision blank only for rows nobody has looked at. Blank and "
                "DEFER are reported separately."
            ),
        },
        {
            "Step": 5,
            "What to do": "Put your name in 'Notes / owner' against anything you decided.",
        },
    ]


def _read_rows(path: str | Path) -> list[dict[str, str]]:
    """Read the filled workbook's mapping sheet into dicts."""
    workbook = load_workbook(str(path), data_only=True)
    if SHEET_NAME not in workbook.sheetnames:
        raise ValueError(
            f"{path}: no {SHEET_NAME!r} sheet; this is not a mapping workbook"
        )
    sheet = workbook[SHEET_NAME]

    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        return []

    headers = [normalise(h) for h in rows[0]]
    missing = [c for c in (COLUMN_FIELD, COLUMN_SOURCE, COLUMN_DECISION) if c not in headers]
    if missing:
        raise ValueError(f"{path}: mapping sheet is missing columns: {', '.join(missing)}")

    out = []
    for raw in rows[1:]:
        record = {headers[i]: normalise(v) for i, v in enumerate(raw) if i < len(headers)}
        if record.get(COLUMN_FIELD) or record.get(COLUMN_SOURCE):
            out.append(record)
    return out


def _as_int(raw: str) -> int:
    try:
        return int(float(normalise(raw) or 0))
    except ValueError:
        return 0


def import_response(
    path: str | Path,
    *,
    allowed_targets: dict[str, set[str]] | None = None,
) -> ImportResult:
    """Read a returned workbook, validate it, and build the value maps.

    `allowed_targets` constrains each field to a known target value set. Pass
    it when the target configuration is frozen: it turns a typo in a target
    cell into an import failure instead of a new, wrong code in the target
    system.
    """
    allowed_targets = allowed_targets or {}
    result = ImportResult(mappings={})
    seen: dict[tuple[str, str], str] = {}

    for index, raw in enumerate(_read_rows(path), start=2):
        field_name = raw.get(COLUMN_FIELD, "")
        source = raw.get(COLUMN_SOURCE, "")
        where = f"row {index}"

        if not field_name or not source:
            result.problems.append(f"{where}: needs both a field and a source value")
            continue

        try:
            decision = Decision.parse(raw.get(COLUMN_DECISION, ""))
        except ValueError as exc:
            result.problems.append(f"{where}: {exc}")
            continue

        row = MappingRow(
            field_name=field_name,
            source_value=source,
            decision=decision,
            target_value=raw.get(COLUMN_TARGET, ""),
            records=_as_int(raw.get(COLUMN_RECORDS, "")),
            notes=raw.get(COLUMN_NOTES, ""),
        )

        if decision is None or decision is Decision.DEFER:
            result.outstanding.append(row)
            continue

        if decision is Decision.REJECT:
            result.rejected.append(row)
            continue

        if not row.target_value:
            result.problems.append(
                f"{where}: {field_name}/{source!r} is marked MAP with no target value"
            )
            continue

        permitted = allowed_targets.get(field_name)
        if permitted and row.target_value not in permitted:
            result.problems.append(
                f"{where}: {field_name}/{source!r} maps to {row.target_value!r}, "
                f"which is not an agreed target value for that field"
            )
            continue

        slot = (field_name, source.upper())
        if slot in seen and seen[slot] != row.target_value:
            result.problems.append(
                f"{where}: {field_name}/{source!r} is mapped twice, to "
                f"{seen[slot]!r} and {row.target_value!r}"
            )
            continue
        seen[slot] = row.target_value
        result.mappings.setdefault(field_name, {})[source] = row.target_value

    return result


def to_yaml(mappings: dict[str, dict[str, str]]) -> str:
    """Render accepted mappings as a value_maps YAML fragment."""
    block = {
        "value_maps": {
            field_name: {"map": dict(sorted(values.items()))}
            for field_name, values in sorted(mappings.items())
        }
    }
    header = (
        "# Generated by `harmonia mapping import` from a returned mapping workbook.\n"
        "# Every entry here was decided by the business, not by the tool.\n"
        "# Include it from a domain config with:  include_value_maps: [this file]\n"
    )
    return header + yaml.safe_dump(block, sort_keys=False, allow_unicode=True)


def write_yaml(mappings: dict[str, dict[str, str]], path: str | Path) -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_yaml(mappings), encoding="utf-8")
    return str(path)


def load_value_map_overlay(paths: Sequence[str | Path]) -> dict[str, dict[str, str]]:
    """Load one or more generated fragments and merge them, in order.

    Later files win on a conflict, so a correction issued after a first round
    of decisions overrides the earlier answer without anyone editing the
    original file by hand.
    """
    merged: dict[str, dict[str, str]] = {}
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            config = yaml.safe_load(handle) or {}
        for field_name, spec in (config.get("value_maps") or {}).items():
            entries = (spec or {}).get("map") or {}
            target = merged.setdefault(field_name, {})
            for source, value in entries.items():
                target[str(source).strip().upper()] = str(value).strip()
    return merged
