"""Run-over-run comparison: what is new, what is fixed, what has not moved."""

from __future__ import annotations

import json
from datetime import date

import pytest

from harmonia.delta import (
    Snapshot,
    compare,
    fingerprint,
    read_snapshot,
    snapshot_run,
    trend,
    write_snapshot,
)
from harmonia.model import Defect, Dimension, Severity

WEEK1 = date(2026, 11, 30)
WEEK2 = date(2026, 12, 7)


def defect(rule="R1", key="M1", severity=Severity.BLOCKING, message="broken"):
    return Defect(
        domain="material", record_key=key, rule_id=rule, field_name="f",
        dimension=Dimension.COMPLETENESS, severity=severity, message=message,
    )


def snap(taken, defects, *, total=100, ready=90, unmapped=None, domain="material"):
    s = Snapshot(
        domain=domain, taken=taken, total_records=total,
        load_ready=ready, held=total - ready, unmapped=unmapped or {},
    )
    for d in defects:
        s.defects[fingerprint(d)] = d
    return s


# --- identity ---------------------------------------------------------------

def test_a_defect_is_identified_by_domain_record_and_rule():
    assert fingerprint(defect()) == ("material", "M1", "R1")


def test_identity_survives_an_edited_message():
    """Editing a business-impact line must not report every defect as fresh."""
    before = snap(WEEK1, [defect(message="old wording")])
    after = snap(WEEK2, [defect(message="rewritten wording entirely")])
    movement = compare(before, after)
    assert movement.new == [] and movement.fixed == []
    assert len(movement.persisting) == 1


def test_identity_is_not_row_position():
    """Re-cutting an extract reorders rows; that is not a change in the data."""
    before = snap(WEEK1, [defect(key="A"), defect(key="B")])
    after = snap(WEEK2, [defect(key="B"), defect(key="A")])
    assert compare(before, after).new == []


# --- compare ----------------------------------------------------------------

def test_a_defect_only_in_the_later_run_is_new():
    movement = compare(snap(WEEK1, []), snap(WEEK2, [defect()]))
    assert len(movement.new) == 1 and movement.fixed == []


def test_a_defect_only_in_the_earlier_run_is_fixed():
    movement = compare(snap(WEEK1, [defect()]), snap(WEEK2, []))
    assert len(movement.fixed) == 1 and movement.new == []


def test_a_defect_in_both_runs_is_persisting():
    movement = compare(snap(WEEK1, [defect()]), snap(WEEK2, [defect()]))
    assert len(movement.persisting) == 1


def test_days_between_is_reported():
    assert compare(snap(WEEK1, []), snap(WEEK2, [])).days_between == 7


def test_comparing_different_domains_is_refused():
    """A delta across domains is not meaningful and is usually a typo."""
    with pytest.raises(ValueError, match="only meaningful within one domain"):
        compare(snap(WEEK1, [], domain="material"),
                snap(WEEK2, [], domain="business_partner"))


def test_passing_the_snapshots_in_the_wrong_order_is_caught():
    with pytest.raises(ValueError, match="wrong way round"):
        compare(snap(WEEK2, []), snap(WEEK1, []))


def test_comparing_a_snapshot_with_itself_shows_no_movement():
    s = snap(WEEK1, [defect()])
    movement = compare(s, s)
    assert movement.new == [] and movement.fixed == []


# --- verdict ----------------------------------------------------------------

def test_a_falling_pass_rate_is_a_regression():
    movement = compare(snap(WEEK1, [], ready=95), snap(WEEK2, [], ready=80))
    assert movement.is_regression


def test_more_new_than_fixed_is_a_regression_even_when_the_rate_rises():
    """The two measures can move in opposite directions, so both are checked.

    One blanket issue fixed unblocks many records and lifts the pass rate,
    while several new individual defects appear. The rate says 'better'; the
    data is in a worse state and the source team needs telling.
    """
    before = snap(WEEK1, [defect(key="A")], ready=80)
    after = snap(WEEK2, [defect(key="B"), defect(key="C"), defect(key="D")], ready=95)
    movement = compare(before, after)
    assert movement.pass_rate_change > 0
    assert len(movement.new) > len(movement.fixed)
    assert movement.is_regression


def test_a_clean_improvement_is_not_a_regression():
    before = snap(WEEK1, [defect(key="A"), defect(key="B")], ready=80)
    after = snap(WEEK2, [defect(key="A")], ready=90)
    assert not compare(before, after).is_regression


def test_the_summary_states_the_verdict_in_words():
    movement = compare(snap(WEEK1, [defect()], ready=80), snap(WEEK2, [], ready=95))
    assert movement.summary()["Verdict"] == "Improved"


def test_pass_rate_change_is_reported_in_points():
    movement = compare(snap(WEEK1, [], ready=80), snap(WEEK2, [], ready=90))
    assert movement.summary()["Pass rate change pp"] == 10.0


# --- by rule ----------------------------------------------------------------

def test_movement_is_grouped_by_rule_not_by_record():
    """A team acts on a rule: they fix a whole class with the source owner."""
    before = snap(WEEK1, [defect(rule="R1", key="A"), defect(rule="R1", key="B")])
    after = snap(WEEK2, [defect(rule="R1", key="A")])
    rows = compare(before, after).by_rule()
    assert len(rows) == 1
    assert rows[0] == {"Rule": "R1", "New": 0, "Fixed": 1, "Persisting": 1,
                       "Net change": -1}


def test_rules_sort_worst_regression_first():
    before = snap(WEEK1, [defect(rule="GOOD", key="A")])
    after = snap(WEEK2, [defect(rule="BAD", key="B"), defect(rule="BAD", key="C")])
    assert compare(before, after).by_rule()[0]["Rule"] == "BAD"


def test_a_rule_with_only_persisting_defects_is_stale():
    before = snap(WEEK1, [defect(rule="UNTOUCHED")])
    after = snap(WEEK2, [defect(rule="UNTOUCHED")])
    assert compare(before, after).stale_rules() == ["UNTOUCHED"]


def test_a_rule_being_worked_on_is_not_stale():
    """Partly fixed is different from nobody having started."""
    before = snap(WEEK1, [defect(rule="R", key="A"), defect(rule="R", key="B")])
    after = snap(WEEK2, [defect(rule="R", key="A")])
    assert compare(before, after).stale_rules() == []


# --- unmapped values --------------------------------------------------------

def test_a_resolved_unmapped_value_is_reported():
    movement = compare(snap(WEEK1, [], unmapped={"LTR": 9}), snap(WEEK2, [], unmapped={}))
    assert movement.unmapped_change() == [
        {"Source value": "LTR", "Records before": 9, "Records after": 0,
         "Status": "Resolved"}
    ]


def test_a_newly_appearing_unmapped_value_is_reported():
    movement = compare(snap(WEEK1, [], unmapped={}), snap(WEEK2, [], unmapped={"X": 3}))
    assert movement.unmapped_change()[0]["Status"] == "New"


def test_an_unchanged_unmapped_value_is_not_noise_in_the_report():
    movement = compare(snap(WEEK1, [], unmapped={"LTR": 9}),
                       snap(WEEK2, [], unmapped={"LTR": 9}))
    assert movement.unmapped_change() == []


def test_a_shrinking_unmapped_value_is_reported_as_changed():
    movement = compare(snap(WEEK1, [], unmapped={"LTR": 9}),
                       snap(WEEK2, [], unmapped={"LTR": 2}))
    assert movement.unmapped_change()[0]["Status"] == "Changed"


# --- persistence ------------------------------------------------------------

def test_a_snapshot_round_trips_through_json(tmp_path):
    original = snap(WEEK1, [defect(), defect(key="M2", severity=Severity.ADVISORY)],
                    unmapped={"LTR": 4})
    path = write_snapshot(original, tmp_path / "s.json")
    restored = read_snapshot(path)

    assert restored.domain == original.domain
    assert restored.taken == original.taken
    assert set(restored.defects) == set(original.defects)
    assert restored.unmapped == original.unmapped


def test_severity_and_dimension_survive_the_round_trip(tmp_path):
    path = write_snapshot(snap(WEEK1, [defect(severity=Severity.ADVISORY)]),
                          tmp_path / "s.json")
    restored = read_snapshot(path)
    stored = next(iter(restored.defects.values()))
    assert stored.severity is Severity.ADVISORY
    assert stored.dimension is Dimension.COMPLETENESS


def test_an_unknown_snapshot_version_is_refused(tmp_path):
    """Silently misreading an older format would produce a nonsense delta."""
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"version": 99, "domain": "x", "taken": "2026-01-01",
                                "total_records": 0, "load_ready": 0, "held": 0}),
                    encoding="utf-8")
    with pytest.raises(ValueError, match="not supported"):
        read_snapshot(path)


def test_an_empty_snapshot_has_a_full_pass_rate_not_a_crash():
    assert snap(WEEK1, [], total=0, ready=0).pass_rate == 1.0


def test_blocking_defects_are_counted_on_the_snapshot():
    s = snap(WEEK1, [defect(key="A"), defect(key="B", severity=Severity.ADVISORY)])
    assert s.blocking == 1


# --- trend ------------------------------------------------------------------

def test_a_trend_orders_oldest_first_whatever_order_it_is_given():
    rows = trend([snap(WEEK2, []), snap(WEEK1, [])])
    assert [r["Date"] for r in rows] == [WEEK1.isoformat(), WEEK2.isoformat()]


def test_the_first_trend_row_has_no_movement_to_report():
    rows = trend([snap(WEEK1, [defect()]), snap(WEEK2, [])])
    assert rows[0]["New"] == "" and rows[0]["Fixed"] == ""


def test_later_trend_rows_carry_movement():
    rows = trend([snap(WEEK1, [defect()]), snap(WEEK2, [])])
    assert rows[1]["Fixed"] == 1


# --- against a real run -----------------------------------------------------

def test_a_run_result_snapshots_and_compares():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    from harmonia.pipeline import DomainConfig, read_csv, run_domain

    config = DomainConfig.load(root / "config" / "material.yaml")
    records = read_csv(root / "data" / "material_legacy_eu.csv")
    result = run_domain(records, config)

    first = snapshot_run(result, taken=WEEK1)
    assert first.domain == "material"
    assert len(first.defects) == len(result.gate.defects)

    # Fixing a record's description removes exactly that defect, no others.
    patched = [dict(r) for r in records]
    for row in patched:
        if row["material_number"] == "MAT-100021":
            row["material_description"] = "Magnum Ruby 110ml single"
    second = snapshot_run(run_domain(patched, config), taken=WEEK2)

    movement = compare(first, second)
    assert movement.new == []
    assert any(d.record_key == "MAT-100021" for d in movement.fixed)
    assert not movement.is_regression
