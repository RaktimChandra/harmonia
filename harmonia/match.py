"""Duplicate detection, golden records, and customer-vendor integration.

Two problems share one mechanism here.

The first is ordinary: the same material or customer exists in two legacy ERP
instances under different numbers, and the target should hold one record.

The second is specific to an ECC-to-S/4HANA move. In ECC a customer and a
vendor are separate objects; in S/4HANA both are roles on a single Business
Partner. So a company that both buys from you and supplies to you — common in
ice cream, where a distributor sells your product and also invoices you for
cold-chain logistics — arrives as two unrelated records and must leave as one
Business Partner carrying two roles. Finding those pairs before the load is
cheaper by orders of magnitude than unpicking them afterwards.

Matching here is deterministic on normalised keys rather than fuzzy. A
migration team has to be able to explain to a business owner exactly why two
records were merged, and "the similarity score was 0.87" is not an explanation
that survives an audit.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .profile import normalise

# Legal-form suffixes carry no identifying information and differ between
# source systems for the same entity, so they come off before matching.
_LEGAL_SUFFIXES = {
    "LTD", "LIMITED", "PVT", "PRIVATE", "LLP", "LLC", "INC", "CORP",
    "CORPORATION", "CO", "COMPANY", "GMBH", "BV", "NV", "SA", "SAS",
    "PLC", "AG", "SRL", "SPA", "AB", "AS", "OY", "PTE",
}

# Dots and apostrophes are removed by joining, not by spacing: "B.V." has to
# become "BV" so the suffix list recognises it, and "Jerry's" has to become
# "JERRYS" rather than leaving a stray "S" token behind. Every other mark
# separates words and becomes a space.
_JOINING_MARKS = re.compile(r"[.'’]+")
_PUNCTUATION = re.compile(r"[^A-Z0-9 ]+")
_WHITESPACE = re.compile(r"\s+")


def normalise_name(raw: object) -> str:
    """Reduce a party name to its identifying core.

    "Frostline Distributors Pvt. Ltd." and "FROSTLINE DISTRIBUTORS PRIVATE
    LIMITED" are the same company written two ways; both reduce to
    "FROSTLINE DISTRIBUTORS".
    """
    text = normalise(raw).upper()
    text = _JOINING_MARKS.sub("", text)
    text = _PUNCTUATION.sub(" ", text)
    tokens = [t for t in _WHITESPACE.split(text) if t and t not in _LEGAL_SUFFIXES]
    return " ".join(tokens)


def normalise_tax_id(raw: object) -> str:
    """Strip formatting from a tax registration number."""
    return re.sub(r"[^A-Z0-9]", "", normalise(raw).upper())


@dataclass
class MatchGroup:
    """A set of source records judged to be the same real-world entity."""

    group_id: str
    match_basis: str
    members: list[dict[str, str]] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.members)

    @property
    def is_duplicate(self) -> bool:
        return self.size > 1

    def roles(self, role_field: str = "record_type") -> list[str]:
        """Distinct roles present across the group, in a stable order."""
        found = {normalise(m.get(role_field)).upper() for m in self.members}
        return sorted(r for r in found if r)

    def source_systems(self, source_field: str = "source_system") -> list[str]:
        found = {normalise(m.get(source_field)) for m in self.members}
        return sorted(s for s in found if s)

    @property
    def needs_business_partner(self) -> bool:
        """True when the group spans both a customer and a vendor role.

        This is the CVI case: in S/4HANA the two become one Business Partner
        with two roles rather than two independent master records.
        """
        roles = set(self.roles())
        return "CUSTOMER" in roles and "VENDOR" in roles


@dataclass
class GoldenRecord:
    """The surviving record for one match group, with its provenance.

    `provenance` records which source system each surviving field came from.
    Without it a merged record is unauditable: when a business owner disputes
    a value there is no way to say where it came from or why it won.
    """

    group_id: str
    values: dict[str, str]
    provenance: dict[str, str]
    contributing_keys: list[str]
    roles: list[str]
    match_basis: str

    def as_row(self, key_field: str) -> dict[str, Any]:
        return {
            "Business Partner group": self.group_id,
            "Surviving key": self.values.get(key_field, ""),
            "Matched on": self.match_basis,
            "Roles": ", ".join(self.roles),
            "Merged from": ", ".join(self.contributing_keys),
        }


def build_match_key(record: dict[str, str], strategy: Sequence[str]) -> str | None:
    """Build the deterministic match key for one record under one strategy.

    Returns None when any component of the strategy is blank — a key built
    from a missing value would collide every incomplete record with every
    other, which is the classic way an automated merge destroys good data.
    """
    parts: list[str] = []
    for component in strategy:
        if component == "tax_id":
            value = normalise_tax_id(record.get("tax_id"))
        elif component == "name":
            value = normalise_name(record.get("name"))
        else:
            value = normalise(record.get(component)).upper()
        if value == "":
            return None
        parts.append(value)
    return "|".join(parts)


def find_groups(
    records: Iterable[dict[str, str]],
    strategies: Sequence[Sequence[str]],
    *,
    key_field: str,
) -> list[MatchGroup]:
    """Group records by the first strategy that produces a key for them.

    Strategies are tried in order, strongest first — a shared tax ID is firm
    evidence, a shared name and country is weaker. Each record joins at most
    one group, under the strongest basis available to it, so a record is never
    counted as a duplicate twice.
    """
    groups: dict[tuple[str, str], MatchGroup] = {}
    singletons: list[MatchGroup] = []

    for record in records:
        placed = False
        for strategy in strategies:
            match_key = build_match_key(record, strategy)
            if match_key is None:
                continue
            basis = "+".join(strategy)
            slot = (basis, match_key)
            group = groups.get(slot)
            if group is None:
                group = MatchGroup(group_id=f"BP-{len(groups) + 1:04d}", match_basis=basis)
                groups[slot] = group
            group.members.append(record)
            placed = True
            break

        if not placed:
            # No strategy could key this record. It stands alone rather than
            # being swept into a catch-all group.
            key = normalise(record.get(key_field)) or "<missing key>"
            singletons.append(
                MatchGroup(
                    group_id=f"BP-X{len(singletons) + 1:04d}",
                    match_basis="unmatchable",
                    members=[record],
                )
            )

    return list(groups.values()) + singletons


def survive(
    group: MatchGroup,
    *,
    key_field: str,
    source_priority: Sequence[str],
    source_field: str = "source_system",
) -> GoldenRecord:
    """Build the golden record for a group by field-level survivorship.

    The rule is: for each field, take the value from the highest-priority
    source that actually populated it. Taking the whole record from the
    highest-priority source instead would discard fields that only the lower-
    priority system holds, which silently loses data that was perfectly good.
    """
    rank = {name: i for i, name in enumerate(source_priority)}

    def member_rank(member: dict[str, str]) -> int:
        # An unlisted source sorts last rather than first: an unknown system
        # should never outrank one the migration team explicitly ordered.
        return rank.get(normalise(member.get(source_field)), len(source_priority))

    ordered = sorted(group.members, key=member_rank)

    values: dict[str, str] = {}
    provenance: dict[str, str] = {}
    for member in ordered:
        source = normalise(member.get(source_field)) or "unknown"
        for field_name, raw in member.items():
            value = normalise(raw)
            if value == "" or field_name in values:
                continue
            values[field_name] = value
            provenance[field_name] = source

    return GoldenRecord(
        group_id=group.group_id,
        values=values,
        provenance=provenance,
        contributing_keys=sorted(
            normalise(m.get(key_field)) for m in group.members if normalise(m.get(key_field))
        ),
        roles=group.roles(),
        match_basis=group.match_basis,
    )


def consolidate(
    records: Iterable[dict[str, str]],
    strategies: Sequence[Sequence[str]],
    *,
    key_field: str,
    source_priority: Sequence[str],
) -> tuple[list[GoldenRecord], list[MatchGroup]]:
    """Match, merge, and return the golden records plus the groups behind them."""
    groups = find_groups(records, strategies, key_field=key_field)
    golden = [survive(g, key_field=key_field, source_priority=source_priority) for g in groups]
    return golden, groups
