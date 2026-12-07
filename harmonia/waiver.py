"""Waivers — a defect the business has accepted, on the record.

No migration fixes everything before go-live. Some defects are genuinely not
worth fixing in the source: a legacy field that nobody has populated since 2014
and nobody will use again, a description that exceeds the target length on nine
obsolete materials. The business accepts those and the load proceeds.

The failure mode is accepting them informally. A defect waved through in a
Thursday call is invisible by the following Monday: it does not appear in the
register, nobody owns it, and at go-live nobody can say whether it was a
decision or an oversight.

So a waiver is a record, not a conversation. It names what is accepted, who
accepted it, why, and when the acceptance lapses. Three properties follow:

  * A waiver downgrades a blocking defect to advisory. It never deletes it.
    The defect still appears in the register, marked as waived, because an
    accepted problem is still a problem the business should see every week.
  * Every waiver expires. An acceptance with no end date is how a temporary
    exception becomes permanent debt that nobody revisits.
  * A waiver that matches nothing is reported. It usually means the defect was
    fixed and the waiver should be withdrawn, or that a rule was renamed and
    the waiver is now silently covering nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from .model import Defect, Severity
from .profile import normalise

WILDCARD = "*"


@dataclass(frozen=True)
class Waiver:
    """One accepted defect, or class of defects."""

    waiver_id: str
    rule_id: str
    owner: str
    reason: str
    expires: date
    domain: str = WILDCARD
    record_keys: tuple[str, ...] = ()

    @property
    def is_blanket(self) -> bool:
        """True when the waiver covers every record failing the rule.

        Blanket waivers are legitimate and also the riskiest kind, so they are
        counted separately in the report rather than blending into the total.
        """
        return not self.record_keys

    def is_expired(self, as_of: date) -> bool:
        return as_of > self.expires

    def covers(self, defect: Defect, as_of: date) -> bool:
        if self.is_expired(as_of):
            return False
        if self.rule_id != WILDCARD and self.rule_id != defect.rule_id:
            return False
        if self.domain != WILDCARD and self.domain != defect.domain:
            return False
        if self.is_blanket:
            return True
        return defect.record_key in self.record_keys

    def as_row(self, as_of: date) -> dict[str, Any]:
        return {
            "Waiver": self.waiver_id,
            "Rule": self.rule_id,
            "Domain": self.domain,
            "Scope": "All failing records" if self.is_blanket else
                     f"{len(self.record_keys)} named record(s)",
            "Accepted by": self.owner,
            "Reason": self.reason,
            "Expires": self.expires.isoformat(),
            "Days left": (self.expires - as_of).days,
            "Status": "EXPIRED" if self.is_expired(as_of) else "Active",
        }


@dataclass
class WaiverOutcome:
    """What a waiver set did to a run's defects.

    `unused` and `redundant` are deliberately separate. A waiver matching
    nothing usually means the defect was fixed, or a rule was renamed and the
    waiver now silently covers nothing — both need action. A waiver whose rule
    is only ever advisory is harmless but pointless, and saying so lets the
    register be tidied without implying something broke.
    """

    defects: list[Defect]
    waived: list[Defect] = field(default_factory=list)
    applied: list[Waiver] = field(default_factory=list)
    expired: list[Waiver] = field(default_factory=list)
    unused: list[Waiver] = field(default_factory=list)
    redundant: list[Waiver] = field(default_factory=list)
    out_of_scope: list[Waiver] = field(default_factory=list)

    @property
    def waived_count(self) -> int:
        return len(self.waived)

    @property
    def in_scope(self) -> list[Waiver]:
        """Every waiver that applies to the domain this run covered."""
        return self.applied + self.expired + self.unused + self.redundant

    def summary(self, as_of: date) -> dict[str, Any]:
        return {
            "Defects waived": self.waived_count,
            "Waivers applied": len(self.applied),
            "Waivers expired": len(self.expired),
            "Waivers matching nothing": len(self.unused),
            "Waivers covering an advisory rule": len(self.redundant),
            "As of": as_of.isoformat(),
        }


def _parse_date(raw: object) -> date:
    text = normalise(raw)
    if text == "":
        raise ValueError("a waiver must carry an expiry date")
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"expiry {raw!r} is not a readable date")


def parse_waiver(raw: dict[str, Any]) -> Waiver:
    """Build one waiver from config, refusing anything unaccountable."""
    missing = [k for k in ("id", "rule", "owner", "reason", "expires") if not raw.get(k)]
    if missing:
        raise ValueError(
            f"waiver {raw.get('id', '<unnamed>')} is missing: {', '.join(missing)} — "
            "a waiver without an owner, a reason and an expiry is not accountable"
        )

    keys = raw.get("record_keys") or []
    return Waiver(
        waiver_id=str(raw["id"]),
        rule_id=str(raw["rule"]).strip(),
        owner=str(raw["owner"]).strip(),
        reason=str(raw["reason"]).strip(),
        expires=_parse_date(raw["expires"]),
        domain=str(raw.get("domain", WILDCARD)).strip() or WILDCARD,
        record_keys=tuple(normalise(k) for k in keys if normalise(k)),
    )


def load_waivers(path: str | Path) -> list[Waiver]:
    """Load a waiver register from YAML."""
    with open(path, encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    waivers = [parse_waiver(raw) for raw in config.get("waivers", [])]

    seen: set[str] = set()
    for waiver in waivers:
        if waiver.waiver_id in seen:
            raise ValueError(f"waiver id {waiver.waiver_id!r} appears more than once")
        seen.add(waiver.waiver_id)
    return waivers


def apply_waivers(
    defects: Iterable[Defect],
    waivers: Sequence[Waiver],
    *,
    as_of: date | None = None,
) -> WaiverOutcome:
    """Downgrade covered blocking defects to advisory, and account for the rest.

    A waived defect keeps its identity — same rule, same record, same message
    with an accepted-by note appended — and only its severity changes. Deleting
    it would make the register say the data is clean when the business merely
    agreed to live with it.
    """
    as_of = as_of or date.today()
    defects = list(defects)
    waivers = list(waivers)

    outcome = WaiverOutcome(defects=[])

    # A waiver for another domain is not stale, it is simply not this run's
    # business. Reporting it as unused here would have every run complain
    # about every other domain's register.
    domains = {d.domain for d in defects}
    in_scope, outcome.out_of_scope = [], []
    for waiver in waivers:
        if waiver.domain == WILDCARD or not domains or waiver.domain in domains:
            in_scope.append(waiver)
        else:
            outcome.out_of_scope.append(waiver)

    outcome.expired = [w for w in in_scope if w.is_expired(as_of)]
    used: set[str] = set()
    # Matched a defect, but that defect was already advisory, so the waiver
    # changed nothing.
    touched_advisory: set[str] = set()

    for defect in defects:
        cover = next((w for w in in_scope if w.covers(defect, as_of)), None)
        if cover is None:
            outcome.defects.append(defect)
            continue
        if defect.severity is Severity.ADVISORY:
            touched_advisory.add(cover.waiver_id)
            outcome.defects.append(defect)
            continue

        used.add(cover.waiver_id)
        downgraded = Defect(
            domain=defect.domain,
            record_key=defect.record_key,
            rule_id=defect.rule_id,
            field_name=defect.field_name,
            dimension=defect.dimension,
            severity=Severity.ADVISORY,
            message=(
                f"{defect.message} [waived {cover.waiver_id} by {cover.owner} "
                f"until {cover.expires.isoformat()}: {cover.reason}]"
            ),
            observed=defect.observed,
            source_system=defect.source_system,
        )
        outcome.defects.append(downgraded)
        outcome.waived.append(downgraded)

    live = [w for w in in_scope if not w.is_expired(as_of)]
    outcome.applied = [w for w in live if w.waiver_id in used]
    outcome.redundant = [
        w for w in live if w.waiver_id not in used and w.waiver_id in touched_advisory
    ]
    outcome.unused = [
        w for w in live
        if w.waiver_id not in used and w.waiver_id not in touched_advisory
    ]
    return outcome


def register_rows(waivers: Sequence[Waiver], as_of: date | None = None) -> list[dict[str, Any]]:
    """The waiver register, soonest to expire first.

    Sorted by expiry because the question a migration lead asks this sheet is
    "what lapses before go-live", not "what is alphabetically first".
    """
    as_of = as_of or date.today()
    return [w.as_row(as_of) for w in sorted(waivers, key=lambda w: (w.expires, w.waiver_id))]
