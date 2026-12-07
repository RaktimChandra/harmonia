"""Load sequencing across domains.

Master data objects depend on one another, so they cannot be loaded in
whatever order the project happens to pick them up. A material extended to a
plant needs that plant to exist first. A business partner assigned to a company
code needs the company code. Load them the wrong way round and every
referential check in the target fails on data that is perfectly correct.

The dependency graph is already in the configs — every `references` entry says
"this domain's field must exist in that domain". So the sequence is derived
rather than maintained by hand, which matters because a hand-kept load order is
exactly the document nobody updates when a new dependency is added.

Cycles are reported rather than broken arbitrarily. A genuine cycle in master
data means the two objects have to load in two passes — shells first, then the
cross-references — and that is a design decision for the migration lead, not
something a topological sort should quietly paper over.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass
class PlanStep:
    """One wave of the load. Domains in a wave have no dependency on each other."""

    wave: int
    domains: list[str]
    reason: str

    def as_row(self) -> dict[str, Any]:
        return {
            "Wave": self.wave,
            "Load together": ", ".join(self.domains),
            "Why this wave": self.reason,
        }


@dataclass
class LoadPlan:
    """The derived load sequence, plus anything that stopped it being clean."""

    steps: list[PlanStep] = field(default_factory=list)
    cycles: list[list[str]] = field(default_factory=list)
    external: list[tuple[str, str]] = field(default_factory=list)

    @property
    def is_loadable(self) -> bool:
        """A cycle has to be resolved by a person before a load can be ordered."""
        return not self.cycles

    @property
    def order(self) -> list[str]:
        """Flat domain order, earliest first."""
        return [d for step in self.steps for d in step.domains]

    def rows(self) -> list[dict[str, Any]]:
        return [step.as_row() for step in self.steps]

    def external_rows(self) -> list[dict[str, Any]]:
        return [
            {
                "Domain": domain,
                "Depends on": target,
                "Status": "Not a configured domain — must already exist in the target",
            }
            for domain, target in sorted(self.external)
        ]

    def summary(self) -> dict[str, Any]:
        return {
            "Domains planned": len(self.order),
            "Waves": len(self.steps),
            "External dependencies": len(self.external),
            "Cycles": len(self.cycles),
            "Verdict": "Loadable" if self.is_loadable else "BLOCKED BY A CYCLE",
        }


def build_plan(configs: Sequence[Any]) -> LoadPlan:
    """Derive the load sequence from the domains' declared references.

    Dependencies on things that are not configured domains — a plant list, a
    company-code list — are reported separately. They are not part of the
    sequence because nothing here loads them; they have to exist in the target
    already, and saying so explicitly is more useful than silently dropping
    them from the graph.
    """
    domains = {config.domain for config in configs}
    plan = LoadPlan()

    # domain -> the configured domains it must wait for
    depends_on: dict[str, set[str]] = {d: set() for d in domains}
    for config in configs:
        for reference in config.references:
            target = reference.target_domain
            if target in domains:
                if target != config.domain:
                    depends_on[config.domain].add(target)
            else:
                plan.external.append((config.domain, target))

    remaining = dict(depends_on)
    wave = 0
    while remaining:
        ready = sorted(d for d, deps in remaining.items() if not deps)
        if not ready:
            plan.cycles = _find_cycles(remaining)
            return plan

        wave += 1
        plan.steps.append(
            PlanStep(
                wave=wave,
                domains=ready,
                reason=(
                    "no dependency on another domain in scope"
                    if wave == 1
                    else "every domain it references is loaded by wave " + str(wave - 1)
                ),
            )
        )
        for domain in ready:
            remaining.pop(domain)
        for deps in remaining.values():
            deps.difference_update(ready)

    return plan


def _find_cycles(remaining: dict[str, set[str]]) -> list[list[str]]:
    """Report the cycles still blocking the sequence, each as a path.

    Reported rather than broken: a genuine cycle means a two-pass load, and
    choosing which object gets the shell pass is a migration decision.
    """
    cycles: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()

    def walk(node: str, path: list[str], visiting: set[str]) -> None:
        for nxt in sorted(remaining.get(node, set())):
            if nxt in visiting:
                cycle = path[path.index(nxt):] + [nxt]
                # Rotate to a canonical start so one cycle is reported once
                # however many nodes it is discovered from.
                core = cycle[:-1]
                start = core.index(min(core))
                canonical = tuple(core[start:] + core[:start])
                if canonical not in seen:
                    seen.add(canonical)
                    cycles.append(list(canonical) + [canonical[0]])
                continue
            if nxt in path:
                continue
            walk(nxt, path + [nxt], visiting | {nxt})

    for node in sorted(remaining):
        walk(node, [node], {node})
    return cycles


def render_markdown(plan: LoadPlan) -> str:
    """The load plan as a short document for the cutover runbook."""
    out: list[str] = []
    w = out.append

    w("# Load sequence")
    w("")
    if not plan.is_loadable:
        w("> **Blocked.** The configured dependencies contain a cycle, so no linear")
        w("> load order exists. Resolve it before planning the cutover.")
        w("")
        for cycle in plan.cycles:
            w(f"- Cycle: {' -> '.join(cycle)}")
        w("")
        w("A cycle means the two objects load in two passes: shells first, then the")
        w("cross-references. Which object gets the shell pass is a decision for the")
        w("migration lead, so it is reported here rather than chosen automatically.")
        w("")
        return "\n".join(out)

    w("Derived from the `references` declared by each domain config, so it cannot")
    w("drift from the dependencies the pipeline actually checks.")
    w("")
    for step in plan.steps:
        w(f"**Wave {step.wave}** — {', '.join(f'`{d}`' for d in step.domains)}")
        w("")
        w(f"  {step.reason}.")
        w("")

    if plan.external:
        w("## Must already exist in the target")
        w("")
        w("Nothing here loads these. They are referenced by a domain in scope and")
        w("are not themselves configured, so they have to be in place before wave 1.")
        w("")
        for domain, target in sorted(set(plan.external)):
            w(f"- `{target}` — referenced by `{domain}`")
        w("")

    return "\n".join(out)
