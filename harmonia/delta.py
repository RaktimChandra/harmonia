"""Comparing one readiness run against the last one.

A single run answers "how bad is it today". A migration needs the other
question: "is it getting better, and fast enough to hit the date".

Readiness is run weekly against a fresh extract, so the useful output is the
movement — which defects are new since last week, which were fixed, and which
have been sitting there unchanged for a month. A total that drops from 900 to
880 looks like progress; it hides 40 fixed and 20 newly introduced, and the 20
are the ones that need a conversation with the source team.

A defect is identified by (domain, record key, rule). Not by its message,
which changes when somebody edits a business-impact line, and not by its row
position, which changes whenever the extract is re-cut. The identity has to
survive both or every re-run reports a fully fresh set of defects.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .model import Defect, Dimension, Severity

SNAPSHOT_VERSION = 1

Fingerprint = tuple[str, str, str]


def fingerprint(defect: Defect) -> Fingerprint:
    """The identity of a defect across runs: domain, record, rule."""
    return (defect.domain, defect.record_key, defect.rule_id)


@dataclass
class Snapshot:
    """One run, reduced to what a comparison needs."""

    domain: str
    taken: date
    total_records: int
    load_ready: int
    held: int
    defects: dict[Fingerprint, Defect] = field(default_factory=dict)
    unmapped: dict[str, int] = field(default_factory=dict)

    @property
    def pass_rate(self) -> float:
        if self.total_records == 0:
            return 1.0
        return self.load_ready / self.total_records

    @property
    def blocking(self) -> int:
        return sum(1 for d in self.defects.values() if d.severity is Severity.BLOCKING)

    def to_json(self) -> dict[str, Any]:
        return {
            "version": SNAPSHOT_VERSION,
            "domain": self.domain,
            "taken": self.taken.isoformat(),
            "total_records": self.total_records,
            "load_ready": self.load_ready,
            "held": self.held,
            "unmapped": self.unmapped,
            "defects": [
                {
                    "domain": d.domain,
                    "record_key": d.record_key,
                    "rule_id": d.rule_id,
                    "field_name": d.field_name,
                    "dimension": d.dimension.name,
                    "severity": d.severity.name,
                    "message": d.message,
                    "observed": "" if d.observed is None else str(d.observed),
                    "source_system": d.source_system,
                }
                for d in self.defects.values()
            ],
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "Snapshot":
        version = raw.get("version")
        if version != SNAPSHOT_VERSION:
            raise ValueError(
                f"snapshot version {version!r} is not supported "
                f"(this build reads version {SNAPSHOT_VERSION})"
            )
        snapshot = cls(
            domain=str(raw["domain"]),
            taken=datetime.strptime(str(raw["taken"]), "%Y-%m-%d").date(),
            total_records=int(raw["total_records"]),
            load_ready=int(raw["load_ready"]),
            held=int(raw["held"]),
            unmapped={str(k): int(v) for k, v in (raw.get("unmapped") or {}).items()},
        )
        for item in raw.get("defects", []):
            defect = Defect(
                domain=str(item["domain"]),
                record_key=str(item["record_key"]),
                rule_id=str(item["rule_id"]),
                field_name=str(item["field_name"]),
                dimension=Dimension[str(item["dimension"])],
                severity=Severity[str(item["severity"])],
                message=str(item["message"]),
                observed=item.get("observed", ""),
                source_system=str(item.get("source_system", "")),
            )
            snapshot.defects[fingerprint(defect)] = defect
        return snapshot


def snapshot_run(result: Any, *, taken: date | None = None) -> Snapshot:
    """Reduce a RunResult to a comparable snapshot."""
    gate = result.gate
    snapshot = Snapshot(
        domain=gate.domain,
        taken=taken or date.today(),
        total_records=gate.total_records,
        load_ready=gate.load_ready,
        held=gate.held,
        unmapped={u.value: u.record_count for u in result.unmapped},
    )
    for defect in gate.defects:
        snapshot.defects[fingerprint(defect)] = defect
    return snapshot


def write_snapshot(snapshot: Snapshot, path: str | Path) -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot.to_json(), indent=2), encoding="utf-8")
    return str(path)


def read_snapshot(path: str | Path) -> Snapshot:
    with open(path, encoding="utf-8") as handle:
        return Snapshot.from_json(json.load(handle))


@dataclass
class Delta:
    """The movement between two snapshots."""

    before: Snapshot
    after: Snapshot
    new: list[Defect] = field(default_factory=list)
    fixed: list[Defect] = field(default_factory=list)
    persisting: list[Defect] = field(default_factory=list)

    @property
    def days_between(self) -> int:
        return (self.after.taken - self.before.taken).days

    @property
    def pass_rate_change(self) -> float:
        return round(self.after.pass_rate - self.before.pass_rate, 6)

    @property
    def is_regression(self) -> bool:
        """True when the run got worse on either measure that matters.

        Both are checked because they can move in opposite directions: fixing
        one blanket issue while introducing several individual ones can raise
        the pass rate and still leave the data in a worse state.
        """
        return self.pass_rate_change < 0 or len(self.new) > len(self.fixed)

    def by_rule(self) -> list[dict[str, Any]]:
        """Movement per rule, worst regression first.

        Per rule rather than per record, because a migration team acts on a
        rule — they go to the source-system owner and fix a whole class.
        """
        rules: dict[str, dict[str, Any]] = {}

        def slot(rule_id: str) -> dict[str, Any]:
            return rules.setdefault(
                rule_id, {"Rule": rule_id, "New": 0, "Fixed": 0, "Persisting": 0}
            )

        for defect in self.new:
            slot(defect.rule_id)["New"] += 1
        for defect in self.fixed:
            slot(defect.rule_id)["Fixed"] += 1
        for defect in self.persisting:
            slot(defect.rule_id)["Persisting"] += 1

        rows = list(rules.values())
        for row in rows:
            row["Net change"] = row["New"] - row["Fixed"]
        return sorted(rows, key=lambda r: (-r["Net change"], r["Rule"]))

    def stale_rules(self, threshold: int = 1) -> list[str]:
        """Rules whose defects were all still there, none fixed.

        These are the ones nobody has started on — distinct from a rule where
        work is happening and simply is not finished.
        """
        out = []
        for row in self.by_rule():
            if row["Persisting"] >= threshold and row["Fixed"] == 0 and row["New"] == 0:
                out.append(row["Rule"])
        return sorted(out)

    def unmapped_change(self) -> list[dict[str, Any]]:
        """Which unmapped values were resolved, and which appeared."""
        before, after = self.before.unmapped, self.after.unmapped
        rows = []
        for value in sorted(set(before) | set(after)):
            was, now = before.get(value, 0), after.get(value, 0)
            if was == now:
                continue
            rows.append(
                {
                    "Source value": value,
                    "Records before": was,
                    "Records after": now,
                    "Status": "Resolved" if now == 0 else ("New" if was == 0 else "Changed"),
                }
            )
        return rows

    def summary(self) -> dict[str, Any]:
        return {
            "Domain": self.after.domain,
            "Compared": f"{self.before.taken.isoformat()} to {self.after.taken.isoformat()}",
            "Days between": self.days_between,
            "Pass rate before %": round(self.before.pass_rate * 100, 1),
            "Pass rate after %": round(self.after.pass_rate * 100, 1),
            "Pass rate change pp": round(self.pass_rate_change * 100, 1),
            "Defects new": len(self.new),
            "Defects fixed": len(self.fixed),
            "Defects persisting": len(self.persisting),
            "Verdict": "REGRESSED" if self.is_regression else "Improved",
        }

    def rows(self) -> dict[str, list[dict[str, Any]]]:
        """Every section of the delta report, ready for the workbook."""
        return {
            "Movement by rule": self.by_rule(),
            "New defects": [d.as_row() for d in self.new],
            "Fixed defects": [d.as_row() for d in self.fixed],
            "Unmapped value changes": self.unmapped_change(),
        }


def compare(before: Snapshot, after: Snapshot) -> Delta:
    """Compare two snapshots of the same domain."""
    if before.domain != after.domain:
        raise ValueError(
            f"cannot compare {before.domain!r} against {after.domain!r} — "
            "a delta is only meaningful within one domain"
        )
    if after.taken < before.taken:
        raise ValueError(
            f"the 'after' snapshot ({after.taken}) predates the 'before' one "
            f"({before.taken}); the arguments are the wrong way round"
        )

    before_keys = set(before.defects)
    after_keys = set(after.defects)

    return Delta(
        before=before,
        after=after,
        new=[after.defects[k] for k in sorted(after_keys - before_keys)],
        fixed=[before.defects[k] for k in sorted(before_keys - after_keys)],
        persisting=[after.defects[k] for k in sorted(after_keys & before_keys)],
    )


def trend(snapshots: Sequence[Snapshot]) -> list[dict[str, Any]]:
    """A run-over-run table across several snapshots, oldest first.

    What a steering-committee slide needs: is the line going the right way,
    and will it reach zero before the date.
    """
    ordered = sorted(snapshots, key=lambda s: s.taken)
    rows = []
    previous: Snapshot | None = None
    for snapshot in ordered:
        row = {
            "Date": snapshot.taken.isoformat(),
            "Records": snapshot.total_records,
            "Load ready": snapshot.load_ready,
            "Pass rate %": round(snapshot.pass_rate * 100, 1),
            "Defects": len(snapshot.defects),
            "Blocking": snapshot.blocking,
            "New": "",
            "Fixed": "",
        }
        if previous is not None:
            movement = compare(previous, snapshot)
            row["New"] = len(movement.new)
            row["Fixed"] = len(movement.fixed)
        rows.append(row)
        previous = snapshot
    return rows


def load_snapshots(paths: Iterable[str | Path]) -> list[Snapshot]:
    return [read_snapshot(p) for p in paths]
