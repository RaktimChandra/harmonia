"""Waivers — defects the business accepted, on the record."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from harmonia.model import Defect, Dimension, Severity
from harmonia.pipeline import DomainConfig, read_csv, run_domain
from harmonia.waiver import (
    Waiver,
    apply_waivers,
    load_waivers,
    parse_waiver,
    register_rows,
)

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 7)
LATER = TODAY + timedelta(days=90)
EARLIER = TODAY - timedelta(days=1)


def defect(rule="MAT-001", key="M1", severity=Severity.BLOCKING, domain="material"):
    return Defect(
        domain=domain, record_key=key, rule_id=rule, field_name="f",
        dimension=Dimension.COMPLETENESS, severity=severity, message="broken",
    )


def waiver(**overrides):
    base = {
        "id": "WV-1", "rule": "MAT-001", "owner": "A. Owner",
        "reason": "accepted for go-live", "expires": LATER.isoformat(),
        "domain": "material",
    }
    base.update(overrides)
    return parse_waiver(base)


# --- parsing ----------------------------------------------------------------

def test_a_valid_waiver_parses():
    w = waiver()
    assert w.waiver_id == "WV-1"
    assert w.expires == LATER
    assert w.is_blanket


@pytest.mark.parametrize("missing", ["id", "rule", "owner", "reason", "expires"])
def test_a_waiver_without_accountability_is_refused(missing):
    """An acceptance nobody owns, for no stated reason, is not a decision."""
    raw = {"id": "W", "rule": "R", "owner": "O", "reason": "because",
           "expires": LATER.isoformat()}
    raw.pop(missing)
    with pytest.raises(ValueError, match="is missing"):
        parse_waiver(raw)


def test_a_waiver_with_no_expiry_is_refused():
    """An open-ended acceptance becomes permanent debt nobody revisits."""
    with pytest.raises(ValueError, match="is missing"):
        parse_waiver({"id": "W", "rule": "R", "owner": "O", "reason": "x", "expires": ""})


def test_an_unreadable_expiry_is_refused():
    with pytest.raises(ValueError, match="not a readable date"):
        waiver(expires="whenever")


@pytest.mark.parametrize("raw", ["2027-06-30", "30.06.2027", "30/06/2027"])
def test_every_common_date_format_is_accepted(raw):
    assert waiver(expires=raw).expires == date(2027, 6, 30)


def test_naming_records_makes_a_waiver_targeted_not_blanket():
    assert not waiver(record_keys=["M1", "M2"]).is_blanket


def test_duplicate_waiver_ids_are_refused(tmp_path):
    path = tmp_path / "w.yaml"
    path.write_text(
        "waivers:\n"
        f"  - {{id: W1, rule: R, owner: O, reason: r, expires: '{LATER}'}}\n"
        f"  - {{id: W1, rule: S, owner: O, reason: r, expires: '{LATER}'}}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="more than once"):
        load_waivers(path)


# --- coverage ---------------------------------------------------------------

def test_a_blanket_waiver_covers_every_record_failing_its_rule():
    w = waiver()
    assert w.covers(defect(key="M1"), TODAY)
    assert w.covers(defect(key="M999"), TODAY)


def test_a_targeted_waiver_covers_only_its_named_records():
    w = waiver(record_keys=["M1"])
    assert w.covers(defect(key="M1"), TODAY)
    assert not w.covers(defect(key="M2"), TODAY)


def test_a_waiver_does_not_cover_another_rule():
    assert not waiver(rule="MAT-001").covers(defect(rule="MAT-002"), TODAY)


def test_a_waiver_does_not_cross_domains():
    assert not waiver(domain="material").covers(defect(domain="business_partner"), TODAY)


def test_a_wildcard_waiver_covers_any_domain():
    assert waiver(domain="*").covers(defect(domain="anything"), TODAY)


def test_an_expired_waiver_covers_nothing():
    assert not waiver(expires=EARLIER.isoformat()).covers(defect(), TODAY)


def test_a_waiver_is_live_on_its_expiry_date_itself():
    """Expiry is inclusive: a waiver valid 'until the 28th' works on the 28th."""
    assert waiver(expires=TODAY.isoformat()).covers(defect(), TODAY)


# --- applying ---------------------------------------------------------------

def test_a_waived_blocking_defect_becomes_advisory():
    outcome = apply_waivers([defect()], [waiver()], as_of=TODAY)
    assert outcome.defects[0].severity is Severity.ADVISORY


def test_a_waived_defect_is_never_deleted():
    """Deleting it would say the data is clean when it merely has permission."""
    outcome = apply_waivers([defect()], [waiver()], as_of=TODAY)
    assert len(outcome.defects) == 1
    assert outcome.defects[0].rule_id == "MAT-001"


def test_the_waiver_owner_reason_and_expiry_travel_on_the_message():
    outcome = apply_waivers([defect()], [waiver()], as_of=TODAY)
    message = outcome.defects[0].message
    assert "WV-1" in message and "A. Owner" in message and str(LATER) in message


def test_an_uncovered_defect_is_untouched():
    outcome = apply_waivers([defect(rule="OTHER")], [waiver()], as_of=TODAY)
    assert outcome.defects[0].severity is Severity.BLOCKING
    assert outcome.waived_count == 0


def test_an_expired_waiver_leaves_the_defect_blocking_and_is_reported():
    outcome = apply_waivers([defect()], [waiver(expires=EARLIER.isoformat())], as_of=TODAY)
    assert outcome.defects[0].severity is Severity.BLOCKING
    assert len(outcome.expired) == 1


def test_a_waiver_matching_nothing_is_reported_as_unused():
    """Usually the defect was fixed, or a rule was renamed and it now covers nothing."""
    outcome = apply_waivers([defect(rule="OTHER")], [waiver()], as_of=TODAY)
    assert [w.waiver_id for w in outcome.unused] == ["WV-1"]


def test_a_waiver_on_an_already_advisory_rule_is_redundant_not_unused():
    """Harmless but pointless — distinct from 'this covers nothing'."""
    outcome = apply_waivers([defect(severity=Severity.ADVISORY)], [waiver()], as_of=TODAY)
    assert [w.waiver_id for w in outcome.redundant] == ["WV-1"]
    assert outcome.unused == []
    assert outcome.waived_count == 0


def test_another_domains_waiver_is_out_of_scope_not_stale():
    """Otherwise every run complains about every other domain's register."""
    outcome = apply_waivers([defect(domain="material")],
                            [waiver(domain="business_partner")], as_of=TODAY)
    assert [w.waiver_id for w in outcome.out_of_scope] == ["WV-1"]
    assert outcome.unused == []


def test_an_applied_waiver_is_listed_as_applied():
    outcome = apply_waivers([defect()], [waiver()], as_of=TODAY)
    assert [w.waiver_id for w in outcome.applied] == ["WV-1"]


def test_one_waiver_can_cover_many_records():
    defects = [defect(key=f"M{i}") for i in range(5)]
    outcome = apply_waivers(defects, [waiver()], as_of=TODAY)
    assert outcome.waived_count == 5
    assert len(outcome.applied) == 1


def test_waivers_with_no_defects_at_all_do_not_crash():
    outcome = apply_waivers([], [waiver()], as_of=TODAY)
    assert outcome.defects == []


def test_the_summary_separates_every_category():
    outcome = apply_waivers([defect()], [waiver()], as_of=TODAY)
    summary = outcome.summary(TODAY)
    assert summary["Defects waived"] == 1
    assert summary["Waivers applied"] == 1
    assert "As of" in summary


# --- register ---------------------------------------------------------------

def test_the_register_sorts_by_expiry_soonest_first():
    """The question is 'what lapses before go-live', not 'what is alphabetical'."""
    soon = waiver(id="WV-Z", expires=(TODAY + timedelta(days=5)).isoformat())
    late = waiver(id="WV-A", expires=(TODAY + timedelta(days=500)).isoformat())
    rows = register_rows([late, soon], TODAY)
    assert [r["Waiver"] for r in rows] == ["WV-Z", "WV-A"]


def test_the_register_counts_days_left():
    rows = register_rows([waiver(expires=(TODAY + timedelta(days=30)).isoformat())], TODAY)
    assert rows[0]["Days left"] == 30


def test_the_register_marks_expired_waivers():
    rows = register_rows([waiver(expires=EARLIER.isoformat())], TODAY)
    assert rows[0]["Status"] == "EXPIRED"


def test_the_register_distinguishes_blanket_from_targeted_scope():
    rows = register_rows([waiver(), waiver(id="WV-2", record_keys=["M1", "M2"])], TODAY)
    scopes = {r["Waiver"]: r["Scope"] for r in rows}
    assert scopes["WV-1"] == "All failing records"
    assert "2 named record" in scopes["WV-2"]


# --- end to end on the shipped register ------------------------------------

def test_the_shipped_waiver_register_loads():
    waivers = load_waivers(ROOT / "config" / "waivers.yaml")
    assert len(waivers) >= 3
    assert all(w.owner and w.reason for w in waivers)


def test_waivers_raise_the_gate_pass_rate_without_hiding_defects():
    config = DomainConfig.load(ROOT / "config" / "material.yaml")
    records = read_csv(ROOT / "data" / "material_legacy_eu.csv") + read_csv(
        ROOT / "data" / "material_legacy_in.csv"
    )
    scope = {
        "plant": {r["plant"].upper() for r in read_csv(ROOT / "data" / "scope_plant.csv")},
        "profit_center": {
            r["profit_center"].upper()
            for r in read_csv(ROOT / "data" / "scope_profit_center.csv")
        },
    }
    waivers = load_waivers(ROOT / "config" / "waivers.yaml")

    plain = run_domain(records, config, known_keys=scope)
    waived = run_domain(records, config, known_keys=scope, waivers=waivers, as_of=TODAY)

    assert waived.gate.load_ready > plain.gate.load_ready
    # Same number of defects: they were downgraded, not removed.
    assert len(waived.defects) == len(plain.defects)
    assert len(waived.gate.blocking_defects) < len(plain.gate.blocking_defects)


def test_a_run_without_waivers_reports_no_waiver_state():
    config = DomainConfig.load(ROOT / "config" / "material.yaml")
    records = read_csv(ROOT / "data" / "material_legacy_eu.csv")
    assert run_domain(records, config).waivers is None
