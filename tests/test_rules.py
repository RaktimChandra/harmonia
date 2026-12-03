"""Rule engine: each kind, its edges, and the config validation around it."""

from __future__ import annotations

import pytest

from harmonia.model import Dimension, Severity
from harmonia.rules import Rule, evaluate, parse_rule


def make_rule(**overrides) -> Rule:
    base = {
        "id": "T-001",
        "field": "material_number",
        "kind": "required",
        "dimension": "COMPLETENESS",
        "severity": "BLOCKING",
        "business_impact": "test impact",
    }
    base.update(overrides)
    return parse_rule(base)


def run_one(rule: Rule, record: dict[str, str]):
    return evaluate([rule], [record], domain="test", key_field="material_number")


# --- required ---------------------------------------------------------------

def test_required_passes_when_populated():
    assert run_one(make_rule(), {"material_number": "MAT-1"}) == []


def test_required_fails_when_missing():
    defects = run_one(make_rule(), {"material_number": ""})
    assert len(defects) == 1
    assert defects[0].rule_id == "T-001"


def test_required_treats_whitespace_as_missing():
    """A field of spaces loads as nothing, so it must profile as nothing."""
    assert len(run_one(make_rule(), {"material_number": "   "})) == 1


@pytest.mark.parametrize("marker", ["NULL", "N/A", "#N/A", "none", "NaN"])
def test_required_treats_null_markers_as_missing(marker):
    """Extracts render absence a dozen ways; all of them load as nothing."""
    assert len(run_one(make_rule(), {"material_number": marker})) == 1


def test_required_fails_when_field_absent_entirely():
    assert len(run_one(make_rule(), {})) == 1


# --- pattern ----------------------------------------------------------------

def test_pattern_accepts_conforming_value():
    rule = make_rule(kind="pattern", params={"pattern": "[A-Z0-9][A-Z0-9-]{3,17}"})
    assert run_one(rule, {"material_number": "MAT-100001"}) == []


def test_pattern_rejects_too_short():
    rule = make_rule(kind="pattern", params={"pattern": "[A-Z0-9][A-Z0-9-]{3,17}"})
    assert len(run_one(rule, {"material_number": "MT-9"})) == 0  # 4 chars, allowed
    assert len(run_one(rule, {"material_number": "MT9"})) == 1   # 3 chars, rejected


def test_pattern_anchors_the_whole_value():
    """A partial match must not pass; fullmatch is the point."""
    rule = make_rule(kind="pattern", params={"pattern": "[A-Z]{3}"})
    assert len(run_one(rule, {"material_number": "ABCDEF"})) == 1


def test_pattern_skips_blank_so_one_gap_is_one_defect():
    """A missing value is a completeness defect, counted once, not twice."""
    rule = make_rule(kind="pattern", params={"pattern": "[A-Z]{3}"})
    assert run_one(rule, {"material_number": ""}) == []


# --- allowed_values ---------------------------------------------------------

def test_allowed_values_accepts_member():
    rule = make_rule(field="material_type", kind="allowed_values",
                     params={"values": ["FERT", "ROH"]})
    assert run_one(rule, {"material_number": "M1", "material_type": "FERT"}) == []


def test_allowed_values_is_case_insensitive():
    rule = make_rule(field="material_type", kind="allowed_values",
                     params={"values": ["FERT"]})
    assert run_one(rule, {"material_number": "M1", "material_type": "fert"}) == []


def test_allowed_values_rejects_non_member():
    rule = make_rule(field="material_type", kind="allowed_values",
                     params={"values": ["FERT", "ROH"]})
    defects = run_one(rule, {"material_number": "M1", "material_type": "KITTING"})
    assert len(defects) == 1
    assert defects[0].observed == "KITTING"


# --- max_length -------------------------------------------------------------

def test_max_length_accepts_at_the_boundary():
    rule = make_rule(field="d", kind="max_length", params={"length": 5})
    assert run_one(rule, {"material_number": "M1", "d": "12345"}) == []


def test_max_length_rejects_one_over():
    rule = make_rule(field="d", kind="max_length", params={"length": 5})
    assert len(run_one(rule, {"material_number": "M1", "d": "123456"})) == 1


# --- numeric_range ----------------------------------------------------------

def test_numeric_range_accepts_inside():
    rule = make_rule(field="w", kind="numeric_range", params={"min": 0, "max": 10})
    assert run_one(rule, {"material_number": "M1", "w": "5"}) == []


def test_numeric_range_rejects_negative_weight():
    rule = make_rule(field="w", kind="numeric_range", params={"min": 0, "max": 10})
    assert len(run_one(rule, {"material_number": "M1", "w": "-0.08"})) == 1


def test_numeric_range_rejects_non_numeric():
    rule = make_rule(field="w", kind="numeric_range", params={"min": 0, "max": 10})
    assert len(run_one(rule, {"material_number": "M1", "w": "heavy"})) == 1


def test_numeric_range_accepts_open_upper_bound():
    rule = make_rule(field="w", kind="numeric_range", params={"min": 0})
    assert run_one(rule, {"material_number": "M1", "w": "999999"}) == []


# --- conditional_required ---------------------------------------------------

def test_conditional_required_fires_only_when_triggered():
    rule = make_rule(
        field="shelf_life_days",
        kind="conditional_required",
        params={"when_field": "batch_managed", "when_value_in": ["X"]},
    )
    triggered = {"material_number": "M1", "batch_managed": "X", "shelf_life_days": ""}
    not_triggered = {"material_number": "M2", "batch_managed": "", "shelf_life_days": ""}
    assert len(run_one(rule, triggered)) == 1
    assert run_one(rule, not_triggered) == []


def test_conditional_required_trigger_is_case_insensitive():
    rule = make_rule(
        field="shelf_life_days",
        kind="conditional_required",
        params={"when_field": "batch_managed", "when_value_in": ["X", "YES"]},
    )
    assert len(run_one(rule, {"material_number": "M1", "batch_managed": "yes",
                              "shelf_life_days": ""})) == 1


# --- config validation ------------------------------------------------------

def test_unknown_kind_is_rejected_loudly():
    """A silently ignored rule is worse than a crash."""
    with pytest.raises(ValueError, match="unknown kind"):
        parse_rule({"id": "X", "field": "f", "kind": "vibes",
                    "dimension": "VALIDITY", "severity": "BLOCKING"})


def test_missing_required_keys_are_named():
    with pytest.raises(ValueError, match="missing required keys"):
        parse_rule({"id": "X", "field": "f"})


def test_pattern_without_param_is_rejected():
    with pytest.raises(ValueError, match="needs a 'pattern' param"):
        parse_rule({"id": "X", "field": "f", "kind": "pattern",
                    "dimension": "CONFORMITY", "severity": "BLOCKING"})


def test_uncompilable_pattern_is_caught_at_load_not_at_run():
    with pytest.raises(ValueError, match="does not compile"):
        parse_rule({"id": "X", "field": "f", "kind": "pattern",
                    "dimension": "CONFORMITY", "severity": "BLOCKING",
                    "params": {"pattern": "[unclosed"}})


def test_numeric_range_without_bounds_is_rejected():
    with pytest.raises(ValueError, match="at least one of min/max"):
        parse_rule({"id": "X", "field": "f", "kind": "numeric_range",
                    "dimension": "VALIDITY", "severity": "ADVISORY"})


def test_unknown_severity_is_rejected():
    with pytest.raises(ValueError, match="unknown severity"):
        parse_rule({"id": "X", "field": "f", "kind": "required",
                    "dimension": "COMPLETENESS", "severity": "CATASTROPHIC"})


def test_unknown_dimension_is_rejected():
    with pytest.raises(ValueError, match="unknown dimension"):
        parse_rule({"id": "X", "field": "f", "kind": "required",
                    "dimension": "VIBES", "severity": "BLOCKING"})


def test_missing_business_impact_gets_an_explicit_placeholder():
    """Silence would read as 'no impact' rather than 'nobody said'."""
    rule = parse_rule({"id": "X", "field": "f", "kind": "required",
                       "dimension": "COMPLETENESS", "severity": "BLOCKING"})
    assert "not stated" in rule.business_impact


# --- defect content ---------------------------------------------------------

def test_defect_message_carries_the_business_impact():
    """The register must be actionable by someone who wasn't in the room."""
    rule = make_rule(business_impact="stock cannot be valued")
    defect = run_one(rule, {"material_number": ""})[0]
    assert "stock cannot be valued" in defect.message


def test_defect_keys_on_the_business_key_not_the_row_number():
    rule = make_rule(field="d")
    defect = evaluate([rule], [{"material_number": "MAT-7", "d": ""}],
                      domain="material", key_field="material_number")[0]
    assert defect.record_key == "MAT-7"


def test_defect_carries_the_source_system():
    rule = make_rule(field="d")
    defect = evaluate(
        [rule],
        [{"material_number": "M1", "d": "", "source_system": "SAP_ECC_IN"}],
        domain="material",
        key_field="material_number",
    )[0]
    assert defect.source_system == "SAP_ECC_IN"


def test_record_with_no_key_is_still_reported():
    """Losing a defect because its key is missing is the worst failure mode."""
    rule = make_rule(field="d")
    defect = evaluate([rule], [{"material_number": "", "d": ""}],
                      domain="material", key_field="material_number")[0]
    assert defect.record_key == "<missing key>"


def test_every_rule_runs_against_every_record():
    rules = [make_rule(id="A", field="a"), make_rule(id="B", field="b")]
    records = [{"material_number": "M1", "a": "", "b": ""},
               {"material_number": "M2", "a": "", "b": "ok"}]
    defects = evaluate(rules, records, domain="t", key_field="material_number")
    assert len(defects) == 3


def test_defect_row_has_stable_column_order():
    rule = make_rule(field="d")
    row = run_one(rule, {"material_number": "M1", "d": ""})[0].as_row()
    assert list(row)[:4] == ["Domain", "Source system", "Record key", "Rule"]


def test_severity_ordering_puts_blocking_above_advisory():
    assert Severity.BLOCKING > Severity.ADVISORY


def test_dimension_parse_is_case_insensitive():
    assert Dimension.parse("completeness") is Dimension.COMPLETENESS
