"""The end-to-end migration readiness run for one domain.

Order matters and is not arbitrary:

    profile -> harmonise -> rules -> integrity -> match -> gate -> report

Profiling comes first because the rules are written against what the extract
actually contains. Harmonisation comes before the rules so that validity rules
test the *target* value set rather than the legacy one — checking a legacy code
against the target's allowed values would fail every record in the extract and
tell you nothing. Matching comes after the rules so that a golden record is
never built from two records that were going to be rejected anyway.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import integrity, match, report, rules as rules_mod, valuemap
from .gate import apply_gate, held_rows, load_file_rows
from .model import Defect, GateResult
from .profile import normalise


@dataclass
class DomainConfig:
    """One domain's full configuration, as loaded from YAML."""

    domain: str
    key_field: str
    source_field: str
    rules: list[rules_mod.Rule]
    value_maps: dict[str, valuemap.FieldMap]
    references: list[integrity.Reference]
    match_strategies: list[list[str]] = field(default_factory=list)
    source_priority: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> "DomainConfig":
        with open(path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}

        if "domain" not in raw:
            raise ValueError(f"{path}: config has no 'domain' key")
        if "key_field" not in raw:
            raise ValueError(f"{path}: config has no 'key_field' key")

        value_maps = _parse_value_maps(raw.get("value_maps") or {})
        _apply_overlays(value_maps, raw.get("include_value_maps") or [], Path(path).parent)

        return cls(
            domain=str(raw["domain"]),
            key_field=str(raw["key_field"]),
            source_field=str(raw.get("source_field", "source_system")),
            rules=[rules_mod.parse_rule(r) for r in raw.get("rules", [])],
            value_maps=value_maps,
            references=integrity.parse_references(raw.get("references") or []),
            match_strategies=[list(s) for s in raw.get("match_strategies", [])],
            source_priority=list(raw.get("source_priority", [])),
        )


def _apply_overlays(
    maps: dict[str, valuemap.FieldMap],
    includes: Sequence[str],
    base_dir: Path,
) -> None:
    """Merge generated value-map fragments on top of the inline maps.

    Overlay entries win, because a fragment is produced from a decision the
    business signed off on later than the file it is layered over. A field
    that only appears in an overlay gets a map of its own rather than being
    dropped, which is the usual case right after a first mapping round.
    """
    if not includes:
        return
    from . import mapping as mapping_mod

    resolved = [base_dir / Path(p) if not Path(p).is_absolute() else Path(p) for p in includes]
    overlay = mapping_mod.load_value_map_overlay(resolved)
    for field_name, entries in overlay.items():
        existing = maps.get(field_name)
        if existing is None:
            maps[field_name] = valuemap.FieldMap(field_name=field_name, mapping=dict(entries))
        else:
            existing.mapping.update(entries)


def _parse_value_maps(raw: dict[str, Any]) -> dict[str, valuemap.FieldMap]:
    maps: dict[str, valuemap.FieldMap] = {}
    for field_name, spec in raw.items():
        spec = spec or {}
        raw_map = spec.get("map") or {}
        maps[field_name] = valuemap.FieldMap(
            field_name=field_name,
            mapping={str(k).strip().upper(): str(v).strip() for k, v in raw_map.items()},
            pass_through=bool(spec.get("pass_through", False)),
            default=(str(spec["default"]).strip() if spec.get("default") is not None else None),
        )
    return maps


@dataclass
class RunResult:
    """Everything one domain run produced."""

    config: DomainConfig
    source_records: list[dict[str, str]]
    harmonised: list[dict[str, str]]
    unmapped: list[valuemap.UnmappedValue]
    defects: list[Defect]
    gate: GateResult
    golden: list[match.GoldenRecord]
    groups: list[match.MatchGroup]
    waivers: Any = None
    skipped_references: list[str] = field(default_factory=list)

    @property
    def duplicate_groups(self) -> list[match.MatchGroup]:
        return [g for g in self.groups if g.is_duplicate]

    @property
    def business_partner_groups(self) -> list[match.MatchGroup]:
        """Groups that must become one Business Partner with two roles."""
        return [g for g in self.groups if g.needs_business_partner]

    def load_file(self) -> list[dict[str, str]]:
        return load_file_rows(self.harmonised, self.gate, key_field=self.config.key_field)

    def held_file(self) -> list[dict[str, str]]:
        return held_rows(self.harmonised, self.gate, key_field=self.config.key_field)

    def profile_rows(self) -> list[dict[str, Any]]:
        """Column profile of the source extract, before anything was changed.

        Profiled on the source rather than the harmonised records: the point
        of this sheet is to show what arrived, and harmonisation has already
        rewritten values by the time the gate runs.
        """
        import pandas as pd

        from .profile import profile_extract, profile_table

        if not self.source_records:
            return []
        return profile_table(profile_extract(pd.DataFrame(self.source_records)))

    def value_map_coverage(self) -> list[dict[str, Any]]:
        """Per-field mapping coverage, worst first.

        Worst first because that is the order the domain lead needs to take
        into the session with the business.
        """
        rows = []
        for field_name, field_map in self.config.value_maps.items():
            if field_map.pass_through:
                continue
            pct = valuemap.coverage(self.source_records, field_map) * 100
            rows.append(
                {
                    "Field": field_name,
                    "Mapping coverage %": round(pct, 1),
                    "Target values defined": len(set(field_map.mapping.values())),
                    "Source values mapped": len(field_map.mapping),
                }
            )
        return sorted(rows, key=lambda r: r["Mapping coverage %"])


def run_domain(
    records: Sequence[dict[str, str]],
    config: DomainConfig,
    *,
    known_keys: dict[str, set[str]] | None = None,
    waivers: Sequence[Any] = (),
    as_of: Any = None,
) -> RunResult:
    """Run the full readiness pipeline for one domain."""
    source_records = [dict(r) for r in records]
    known_keys = known_keys or {}

    harmonise_result = valuemap.harmonise(
        source_records,
        config.value_maps,
        key_field=config.key_field,
        source_field=config.source_field,
    )

    defects: list[Defect] = []
    defects += rules_mod.evaluate(
        config.rules,
        harmonise_result.records,
        domain=config.domain,
        key_field=config.key_field,
        source_field=config.source_field,
    )
    defects += integrity.find_duplicate_keys(
        harmonise_result.records,
        domain=config.domain,
        key_field=config.key_field,
        source_field=config.source_field,
    )
    skipped_references: list[str] = []
    if config.references:
        defects += integrity.check_references(
            harmonise_result.records,
            config.references,
            known_keys,
            domain=config.domain,
            key_field=config.key_field,
            source_field=config.source_field,
            skipped=skipped_references,
        )

    waiver_outcome = None
    if waivers:
        from . import waiver as waiver_mod

        waiver_outcome = waiver_mod.apply_waivers(defects, list(waivers), as_of=as_of)
        defects = waiver_outcome.defects

    gate_result = apply_gate(
        harmonise_result.records,
        defects,
        domain=config.domain,
        key_field=config.key_field,
        extra_held_keys=harmonise_result.unmapped_keys(),
    )

    golden: list[match.GoldenRecord] = []
    groups: list[match.MatchGroup] = []
    if config.match_strategies:
        ready = load_file_rows(
            harmonise_result.records, gate_result, key_field=config.key_field
        )
        golden, groups = match.consolidate(
            ready,
            config.match_strategies,
            key_field=config.key_field,
            source_priority=config.source_priority,
        )

    return RunResult(
        config=config,
        source_records=source_records,
        harmonised=harmonise_result.records,
        unmapped=harmonise_result.unmapped,
        defects=defects,
        gate=gate_result,
        golden=golden,
        groups=groups,
        waivers=waiver_outcome,
        skipped_references=skipped_references,
    )


def build_workbook(result: RunResult, path: str) -> str:
    """Write the migration readiness workbook for one run."""
    gate = result.gate
    sheets: dict[str, Sequence[dict[str, Any]]] = {
        "Summary": report.summary_rows(
            gate, len(result.unmapped), len(result.duplicate_groups)
        ),
        "Source profile": result.profile_rows(),
        "Quality scorecard": report.scorecard_rows(gate.scorecard(), gate.total_records),
        "Defect register": [d.as_row() for d in _sorted_defects(result.defects)],
        "Unmapped values": [u.as_row() for u in result.unmapped],
        "Mapping coverage": result.value_map_coverage(),
    }

    if result.waivers is not None:
        from . import waiver as waiver_mod

        sheets["Waiver register"] = waiver_mod.register_rows(result.waivers.in_scope)

    if result.groups:
        sheets["Duplicate groups"] = [
            {
                **g_row,
                "Source systems": ", ".join(group.source_systems()),
                "Records in group": group.size,
            }
            for group, g_row in (
                (g, _golden_for(result, g).as_row(result.config.key_field))
                for g in result.duplicate_groups
            )
        ]
        sheets["Business Partner merges"] = [
            _golden_for(result, g).as_row(result.config.key_field)
            for g in result.business_partner_groups
        ]

    return report.write_workbook(path, sheets)


def _golden_for(result: RunResult, group: match.MatchGroup) -> match.GoldenRecord:
    for record in result.golden:
        if record.group_id == group.group_id:
            return record
    # Should not happen: golden records are built from these same groups.
    raise KeyError(f"no golden record for group {group.group_id}")


def _sorted_defects(defects: Sequence[Defect]) -> list[Defect]:
    """Blocking first, then by dimension, then by record — the work order."""
    return sorted(
        defects,
        key=lambda d: (-int(d.severity), int(d.dimension), d.record_key, d.rule_id),
    )


def read_csv(path: str | Path) -> list[dict[str, str]]:
    """Read an extract into plain dicts of trimmed strings.

    Deliberately not a DataFrame: every value stays a string so that a leading
    zero on a material number survives the round trip. Reading these extracts
    with default type inference is how "0012345" becomes 12345 and silently
    stops matching anything in the target.
    """
    import csv

    with open(path, encoding="utf-8-sig", newline="") as handle:
        return [
            {k: normalise(v) for k, v in row.items() if k is not None}
            for row in csv.DictReader(handle)
        ]


def write_csv(path: str | Path, rows: Sequence[dict[str, str]]) -> str:
    """Write records back out as CSV, preserving the first row's field order."""
    import csv

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return str(path)

    headers = list(rows[0].keys())
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow({h: row.get(h, "") for h in headers})
    return str(path)
