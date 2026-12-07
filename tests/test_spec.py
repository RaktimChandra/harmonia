"""The generated data requirements specification."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from openpyxl import load_workbook

from harmonia import spec
from harmonia.pipeline import DomainConfig

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"


@pytest.fixture(scope="module")
def material():
    return DomainConfig.load(CONFIG / "material.yaml")


@pytest.fixture(scope="module")
def partner():
    return DomainConfig.load(CONFIG / "business_partner.yaml")


# --- field inventory --------------------------------------------------------

def test_the_business_key_is_always_in_the_inventory(material):
    rows = spec.field_inventory(material)
    key = [r for r in rows if r["Field"] == material.key_field]
    assert key and key[0]["Key"] == "Yes"


def test_a_field_governed_only_by_a_value_map_still_appears(material):
    """A field cannot be governed and absent from the spec at the same time."""
    rows = {r["Field"]: r for r in spec.field_inventory(material)}
    assert rows["storage_condition"]["Value mapped"] == "Yes"
    assert rows["storage_condition"]["Rules"] == 0


def test_a_field_governed_only_by_a_reference_still_appears(material):
    rows = {r["Field"]: r for r in spec.field_inventory(material)}
    assert rows["profit_center"]["References"] == "profit_center"


def test_pass_through_is_labelled_rather_than_shown_as_mapped(material):
    rows = {r["Field"]: r for r in spec.field_inventory(material)}
    assert rows["material_description"]["Value mapped"] == "Pass-through"


def test_blocking_rules_are_counted_separately(material):
    rows = {r["Field"]: r for r in spec.field_inventory(material)}
    entry = rows["material_number"]
    assert entry["Rules"] >= entry["Blocking rules"] >= 1


def test_the_inventory_is_sorted_so_diffs_stay_readable(material):
    names = [r["Field"] for r in spec.field_inventory(material)]
    assert names == sorted(names)


# --- rule rows --------------------------------------------------------------

def test_every_rule_appears_exactly_once(material):
    rows = spec.rule_rows(material)
    assert len(rows) == len(material.rules)
    assert len({r["Rule"] for r in rows}) == len(rows)


def test_blocking_rules_are_listed_before_advisory_ones(material):
    severities = [r["Severity"] for r in spec.rule_rows(material)]
    assert severities == sorted(severities, key=lambda s: 0 if s == "Blocking" else 1)


def test_each_rule_states_what_happens_when_it_fails(material):
    for row in spec.rule_rows(material):
        assert row["If it fails"]


def test_each_rule_carries_its_business_impact(material):
    for row in spec.rule_rows(material):
        assert row["Why it matters"]


@pytest.mark.parametrize("kind,params,expected", [
    ("required", {}, "must be populated"),
    ("max_length", {"length": 40}, "at most 40 characters"),
    ("allowed_values", {"values": ["A", "B"]}, "must be one of"),
    ("numeric_range", {"min": 0, "max": 10}, "between 0 and 10"),
    ("numeric_range", {"min": 0}, "at least 0"),
    ("numeric_range", {"max": 10}, "at most 10"),
    ("date_valid", {}, "valid date"),
    ("gtin_check_digit", {}, "check digit"),
    ("cross_field", {"other_field": "b", "compare": "lte"}, "on or before"),
    ("conditional_required", {"when_field": "f", "when_value_in": ["X"]}, "when `f`"),
])
def test_every_rule_kind_renders_in_plain_words(kind, params, expected):
    from harmonia.rules import parse_rule

    rule = parse_rule({
        "id": "T", "field": "a", "kind": kind,
        "dimension": "VALIDITY", "severity": "BLOCKING", "params": params,
    })
    assert expected in spec._rule_requirement(rule)


# --- value maps and references ---------------------------------------------

def test_value_map_rows_group_legacy_values_under_their_target(material):
    rows = spec.value_map_rows(material)
    uom = [r for r in rows if r["Field"] == "base_unit_of_measure" and r["Target value"] == "EA"]
    assert uom and "EACH" in uom[0]["Legacy values routed here"]


def test_pass_through_fields_say_so_rather_than_listing_nothing(material):
    rows = spec.value_map_rows(material)
    free = [r for r in rows if r["Field"] == "material_description"]
    assert free and free[0]["Target value"] == "(free text)"


def test_reference_rows_say_where_the_value_must_exist(material):
    rows = spec.reference_rows(material)
    assert rows and rows[0]["Must exist in"]
    assert all(r["Why it matters"] for r in rows)


def test_match_strategies_are_numbered_strongest_first(partner):
    rows = spec.match_rows(partner)
    assert rows[0]["Strength"] == "Strongest"
    assert [r["Order"] for r in rows] == list(range(1, len(rows) + 1))


def test_a_domain_without_matching_produces_no_match_rows(material):
    assert spec.match_rows(material) == []


# --- markdown ---------------------------------------------------------------

def test_markdown_names_the_domain_and_the_key(material):
    text = spec.render_markdown(material)
    assert "# Data requirements specification — material" in text
    assert "`material_number`" in text


def test_markdown_states_that_it_is_generated_from_the_live_rules(material):
    """The whole argument for generating it rather than writing it."""
    assert "generated from the rules that actually run" in spec.render_markdown(material)


def test_markdown_carries_the_generation_date(material):
    text = spec.render_markdown(material, as_of=date(2026, 12, 7))
    assert "2026-12-07" in text


def test_markdown_includes_every_rule_id(material):
    text = spec.render_markdown(material)
    for rule in material.rules:
        assert rule.rule_id in text


def test_markdown_includes_the_survivorship_order_when_there_is_one(partner):
    text = spec.render_markdown(partner)
    assert "Survivorship order" in text
    assert partner.source_priority[0] in text


def test_markdown_omits_the_matching_section_when_a_domain_has_none(material):
    assert "Duplicate matching" not in spec.render_markdown(material)


def test_pipe_characters_in_content_do_not_break_the_table():
    """A business-impact line containing a pipe would split a column."""
    rows = [{"A": "left|right", "B": "x"}]
    out: list[str] = []
    spec._table(out.append, rows)
    assert r"left\|right" in out[2]


def test_an_empty_section_says_none_rather_than_rendering_an_empty_table():
    out: list[str] = []
    spec._table(out.append, [])
    assert "_None configured._" in out[0]


def test_markdown_is_written_to_disk(tmp_path, material):
    path = spec.write_markdown(material, tmp_path / "spec.md")
    assert Path(path).read_text(encoding="utf-8").startswith("# Data requirements")


# --- workbook ---------------------------------------------------------------

def test_the_workbook_carries_every_section(tmp_path, material):
    path = spec.write_workbook_spec(material, str(tmp_path / "spec.xlsx"))
    sheets = load_workbook(path).sheetnames
    for expected in ("Scope", "Field inventory", "Data quality rules", "Value mapping"):
        assert expected in sheets


def test_the_workbook_scope_sheet_counts_blocking_rules(tmp_path, material):
    path = spec.write_workbook_spec(material, str(tmp_path / "spec.xlsx"))
    sheet = load_workbook(path)["Scope"]
    items = {sheet.cell(row=r, column=1).value: sheet.cell(row=r, column=2).value
             for r in range(2, sheet.max_row + 1)}
    assert items["Blocking rules"] >= 1
    assert items["Rules"] >= items["Blocking rules"]


# --- the shipped documents --------------------------------------------------

@pytest.mark.parametrize("name", ["material", "business_partner"])
def test_the_checked_in_specification_matches_the_current_config(name):
    """Guards the one failure mode a generated document still has: staleness.

    The file in docs/ is regenerated by `harmonia spec`. If a rule changes and
    nobody reruns it, this fails rather than letting the repository ship a
    specification that no longer matches the rules.
    """
    config = DomainConfig.load(CONFIG / f"{name}.yaml")
    checked_in = (ROOT / "docs" / f"{name}_data_requirements.md").read_text(encoding="utf-8")

    def body(text: str) -> str:
        # Drop the generation date line, which moves on every regeneration.
        return "\n".join(l for l in text.splitlines() if not l.startswith("Generated from"))

    assert body(checked_in) == body(spec.render_markdown(config))
