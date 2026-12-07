"""Load sequencing derived from the domains' declared dependencies."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from harmonia.plan import build_plan, render_markdown
from harmonia.pipeline import DomainConfig

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"


@dataclass
class FakeReference:
    target_domain: str
    field_name: str = "f"
    rule_id: str = "R"
    description: str = ""


@dataclass
class FakeConfig:
    """Minimal stand-in: the planner only reads domain and references."""

    domain: str
    references: list = field(default_factory=list)


def cfg(domain, *targets):
    return FakeConfig(domain=domain, references=[FakeReference(t) for t in targets])


# --- ordering ---------------------------------------------------------------

def test_a_domain_with_no_dependencies_loads_first():
    plan = build_plan([cfg("a")])
    assert plan.steps[0].domains == ["a"]


def test_a_dependency_loads_before_its_dependant():
    plan = build_plan([cfg("material", "plant"), cfg("plant")])
    assert plan.order.index("plant") < plan.order.index("material")


def test_independent_domains_share_a_wave():
    """They can load in parallel; saying so shortens the cutover window."""
    plan = build_plan([cfg("a"), cfg("b")])
    assert plan.steps[0].domains == ["a", "b"]
    assert len(plan.steps) == 1


def test_a_chain_produces_one_wave_per_link():
    plan = build_plan([cfg("c", "b"), cfg("b", "a"), cfg("a")])
    assert [s.domains for s in plan.steps] == [["a"], ["b"], ["c"]]


def test_a_diamond_collapses_to_three_waves():
    plan = build_plan([cfg("d", "b", "c"), cfg("b", "a"), cfg("c", "a"), cfg("a")])
    assert [s.domains for s in plan.steps] == [["a"], ["b", "c"], ["d"]]


def test_every_domain_appears_exactly_once():
    plan = build_plan([cfg("a"), cfg("b", "a"), cfg("c", "a"), cfg("d", "b")])
    assert sorted(plan.order) == ["a", "b", "c", "d"]


def test_domains_within_a_wave_are_sorted_so_the_plan_is_stable():
    plan = build_plan([cfg("z"), cfg("a"), cfg("m")])
    assert plan.steps[0].domains == ["a", "m", "z"]


def test_a_self_reference_does_not_block_the_domain():
    """A field pointing at its own domain is a hierarchy, not a load order."""
    plan = build_plan([cfg("a", "a")])
    assert plan.is_loadable
    assert plan.order == ["a"]


# --- external dependencies --------------------------------------------------

def test_a_dependency_on_an_unconfigured_domain_is_reported_not_sequenced():
    """Nothing here loads it, so it must already exist in the target."""
    plan = build_plan([cfg("material", "plant")])
    assert plan.order == ["material"]
    assert ("material", "plant") in plan.external


def test_external_dependencies_are_explained_in_the_rows():
    plan = build_plan([cfg("material", "plant")])
    assert "must already exist" in plan.external_rows()[0]["Status"].lower()


def test_an_external_dependency_does_not_count_as_a_cycle():
    plan = build_plan([cfg("a", "nowhere")])
    assert plan.is_loadable


# --- cycles -----------------------------------------------------------------

def test_a_two_domain_cycle_blocks_the_plan():
    plan = build_plan([cfg("a", "b"), cfg("b", "a")])
    assert not plan.is_loadable
    assert plan.cycles


def test_a_cycle_is_reported_as_a_path_that_returns_to_its_start():
    plan = build_plan([cfg("a", "b"), cfg("b", "a")])
    cycle = plan.cycles[0]
    assert cycle[0] == cycle[-1]


def test_one_cycle_is_reported_once_however_it_is_discovered():
    """Walking from each node would otherwise report the same loop twice."""
    plan = build_plan([cfg("a", "b"), cfg("b", "a")])
    assert len(plan.cycles) == 1


def test_a_three_domain_cycle_is_found():
    plan = build_plan([cfg("a", "b"), cfg("b", "c"), cfg("c", "a")])
    assert not plan.is_loadable
    assert len(plan.cycles[0]) == 4  # three domains plus the return


def test_a_cycle_is_not_broken_arbitrarily():
    """Breaking it would hide a two-pass decision the lead has to make."""
    plan = build_plan([cfg("a", "b"), cfg("b", "a")])
    assert plan.order == []


def test_domains_outside_a_cycle_are_still_reported_as_blocked():
    plan = build_plan([cfg("a", "b"), cfg("b", "a"), cfg("free")])
    assert not plan.is_loadable


def test_the_verdict_says_blocked():
    plan = build_plan([cfg("a", "b"), cfg("b", "a")])
    assert "BLOCKED" in plan.summary()["Verdict"]


# --- markdown ---------------------------------------------------------------

def test_markdown_lists_the_waves_in_order():
    text = render_markdown(build_plan([cfg("b", "a"), cfg("a")]))
    assert text.index("`a`") < text.index("`b`")


def test_markdown_says_the_plan_is_derived_not_maintained():
    """The whole argument for deriving it instead of keeping a document."""
    assert "cannot" in render_markdown(build_plan([cfg("a")])).lower()


def test_markdown_for_a_cycle_explains_the_two_pass_decision():
    text = render_markdown(build_plan([cfg("a", "b"), cfg("b", "a")]))
    assert "two passes" in text
    assert "Blocked" in text


def test_markdown_lists_what_must_pre_exist():
    text = render_markdown(build_plan([cfg("material", "plant")]))
    assert "Must already exist in the target" in text
    assert "`plant`" in text


def test_markdown_omits_the_pre_existing_section_when_there_is_none():
    assert "Must already exist" not in render_markdown(build_plan([cfg("a")]))


# --- against the shipped configs -------------------------------------------

def test_the_shipped_domains_produce_a_loadable_sequence():
    configs = [
        DomainConfig.load(CONFIG / name)
        for name in ("profit_center.yaml", "material.yaml", "business_partner.yaml")
    ]
    plan = build_plan(configs)
    assert plan.is_loadable
    assert plan.order.index("profit_center") < plan.order.index("material")


def test_the_checked_in_load_sequence_matches_the_current_configs():
    """Same staleness guard as the specification: regenerate or fail."""
    configs = [
        DomainConfig.load(CONFIG / name)
        for name in ("profit_center.yaml", "material.yaml", "business_partner.yaml")
    ]
    checked_in = (ROOT / "docs" / "load_sequence.md").read_text(encoding="utf-8")
    assert checked_in == render_markdown(build_plan(configs))


def test_the_finance_domain_config_loads_and_uses_the_new_rule_kinds():
    config = DomainConfig.load(CONFIG / "profit_center.yaml")
    kinds = {r.kind for r in config.rules}
    assert "cross_field" in kinds
    assert "date_valid" in kinds
