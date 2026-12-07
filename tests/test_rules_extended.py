"""The rule kinds that read more than one value: cross-field, dates, GTIN."""

from __future__ import annotations

import pytest

from harmonia.rules import evaluate, parse_rule


def make(**overrides):
    base = {
        "id": "T-X",
        "field": "valid_from",
        "kind": "cross_field",
        "dimension": "CONSISTENCY",
        "severity": "BLOCKING",
        "business_impact": "test impact",
        "params": {"other_field": "valid_to", "compare": "lte"},
    }
    base.update(overrides)
    return parse_rule(base)


def run(rule, record, key_field="k"):
    return evaluate([rule], [record], domain="t", key_field=key_field)


# --- cross_field ------------------------------------------------------------

def test_validity_period_in_order_passes():
    assert run(make(), {"k": "1", "valid_from": "2026-01-01", "valid_to": "2026-12-31"}) == []


def test_inverted_validity_period_fails():
    """A single-field rule cannot see this; only reading both can."""
    assert len(run(make(), {"k": "1", "valid_from": "2026-12-31",
                            "valid_to": "2026-01-01"})) == 1


def test_equal_dates_satisfy_on_or_before():
    assert run(make(), {"k": "1", "valid_from": "2026-05-05",
                        "valid_to": "2026-05-05"}) == []


def test_numbers_compare_numerically_not_as_text():
    """As text "9" sorts after "10", which would pass an inverted pair."""
    rule = make(field="min_qty", params={"other_field": "max_qty", "compare": "lte"})
    assert len(run(rule, {"k": "1", "min_qty": "9", "max_qty": "10"})) == 0
    assert len(run(rule, {"k": "1", "min_qty": "10", "max_qty": "9"})) == 1


def test_mixed_date_formats_still_compare():
    assert run(make(), {"k": "1", "valid_from": "01.01.2026",
                        "valid_to": "2026-12-31"}) == []


def test_text_falls_back_to_case_insensitive_comparison():
    rule = make(field="a", params={"other_field": "b", "compare": "eq"})
    assert run(rule, {"k": "1", "a": "frozen", "b": "FROZEN"}) == []


@pytest.mark.parametrize("compare,left,right,fails", [
    ("lt", "1", "2", 0), ("lt", "2", "2", 1),
    ("gte", "2", "2", 0), ("gte", "1", "2", 1),
    ("gt", "3", "2", 0), ("gt", "2", "2", 1),
    ("neq", "1", "2", 0), ("neq", "2", "2", 1),
])
def test_every_comparator(compare, left, right, fails):
    rule = make(field="a", params={"other_field": "b", "compare": compare})
    assert len(run(rule, {"k": "1", "a": left, "b": right})) == fails


def test_either_side_blank_is_left_to_the_completeness_rule():
    assert run(make(), {"k": "1", "valid_from": "", "valid_to": "2026-01-01"}) == []
    assert run(make(), {"k": "1", "valid_from": "2026-01-01", "valid_to": ""}) == []


def test_unknown_comparator_is_rejected_at_load():
    with pytest.raises(ValueError, match="unknown comparison"):
        make(params={"other_field": "b", "compare": "roughly"})


def test_cross_field_without_params_is_rejected():
    with pytest.raises(ValueError, match="needs a 'other_field' param"):
        parse_rule({"id": "X", "field": "a", "kind": "cross_field",
                    "dimension": "CONSISTENCY", "severity": "BLOCKING"})


def test_cross_field_message_reads_as_english():
    rule = make()
    assert "on or before" in rule.message


# --- date_valid -------------------------------------------------------------

def date_rule(**params):
    return parse_rule({"id": "D-1", "field": "valid_to", "kind": "date_valid",
                       "dimension": "VALIDITY", "severity": "BLOCKING",
                       "params": params or {}})


@pytest.mark.parametrize("value", [
    "2026-05-05", "05.05.2026", "05/05/2026", "20260505", "05-May-2026",
])
def test_every_format_legacy_extracts_emit_is_accepted(value):
    assert run(date_rule(), {"k": "1", "valid_to": value}) == []


def test_nonsense_date_fails():
    assert len(run(date_rule(), {"k": "1", "valid_to": "sometime next year"})) == 1


def test_impossible_date_fails():
    assert len(run(date_rule(), {"k": "1", "valid_to": "2026-02-30"})) == 1


def test_sap_open_ended_sentinel_is_accepted_despite_an_upper_bound():
    """9999-12-31 means 'no end date'; rejecting it holds back good records."""
    rule = date_rule(not_after="2030-01-01")
    assert run(rule, {"k": "1", "valid_to": "9999-12-31"}) == []


def test_date_before_the_lower_bound_fails():
    rule = date_rule(not_before="2020-01-01")
    assert len(run(rule, {"k": "1", "valid_to": "1999-01-01"})) == 1


def test_date_after_the_upper_bound_fails():
    rule = date_rule(not_after="2030-01-01")
    assert len(run(rule, {"k": "1", "valid_to": "2031-01-01"})) == 1


def test_blank_date_is_left_to_the_completeness_rule():
    assert run(date_rule(), {"k": "1", "valid_to": ""}) == []


def test_unreadable_bound_is_rejected_at_load():
    with pytest.raises(ValueError, match="not a readable date"):
        date_rule(not_before="whenever")


# --- gtin_check_digit -------------------------------------------------------

def gtin_rule():
    return parse_rule({"id": "G-1", "field": "gtin", "kind": "gtin_check_digit",
                       "dimension": "VALIDITY", "severity": "BLOCKING"})


@pytest.mark.parametrize("gtin", [
    "4006381333931",   # GTIN-13
    "012345678905",    # GTIN-12
    "96385074",        # GTIN-8
    "00012345678905",  # GTIN-14
])
def test_valid_gtins_of_every_length_pass(gtin):
    assert run(gtin_rule(), {"k": "1", "gtin": gtin}) == []


def test_a_single_wrong_check_digit_fails():
    """The number is the right shape, so length and pattern rules miss it."""
    assert len(run(gtin_rule(), {"k": "1", "gtin": "4006381333932"})) == 1


def test_transposed_digits_are_caught():
    assert len(run(gtin_rule(), {"k": "1", "gtin": "4006381333913"})) == 1


def test_wrong_length_fails():
    assert len(run(gtin_rule(), {"k": "1", "gtin": "400638133393"})) == 1


def test_non_numeric_fails():
    assert len(run(gtin_rule(), {"k": "1", "gtin": "400638133393X"})) == 1


def test_blank_gtin_is_left_to_the_completeness_rule():
    assert run(gtin_rule(), {"k": "1", "gtin": ""}) == []


def test_gtin_message_says_what_actually_breaks():
    assert "will not scan" in gtin_rule().message
