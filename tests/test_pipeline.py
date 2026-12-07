"""Profiling, integrity, the gate, reconciliation, and the end-to-end run."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from harmonia.gate import apply_gate, held_rows, load_file_rows
from harmonia.integrity import (
    Reference,
    build_key_set,
    check_references,
    find_duplicate_keys,
    parse_references,
)
from harmonia.model import Defect, Dimension, Severity
from harmonia.pipeline import DomainConfig, build_workbook, read_csv, run_domain, write_csv
from harmonia.profile import (
    candidate_keys,
    normalise,
    profile_extract,
    profile_field,
    value_set_fields,
)
from harmonia.reconcile import control_total, reconcile

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
DATA = ROOT / "data"


# --- profiling --------------------------------------------------------------

def test_profile_counts_blanks_as_unpopulated():
    frame = pd.DataFrame({"f": ["a", "", "   ", None, "b"]})
    profile = profile_field(frame, "f")
    assert profile.total == 5
    assert profile.populated == 2
    assert profile.blanks == 3


def test_completeness_is_populated_over_total():
    frame = pd.DataFrame({"f": ["a", "b", "", ""]})
    assert profile_field(frame, "f").completeness == 0.5


def test_completeness_of_an_empty_frame_is_zero_not_an_error():
    frame = pd.DataFrame({"f": []})
    assert profile_field(frame, "f").completeness == 0.0


def test_a_full_and_unique_field_is_a_candidate_key():
    frame = pd.DataFrame({"id": ["A", "B", "C"], "other": ["x", "x", "y"]})
    assert candidate_keys(profile_extract(frame)) == ["id"]


def test_a_field_with_one_blank_is_not_a_candidate_key():
    frame = pd.DataFrame({"id": ["A", "B", ""]})
    assert candidate_keys(profile_extract(frame)) == []


def test_profiling_an_absent_field_raises():
    with pytest.raises(KeyError):
        profile_field(pd.DataFrame({"a": [1]}), "nope")


def test_a_code_list_is_flagged_as_needing_a_value_map():
    frame = pd.DataFrame({"uom": ["EA", "EA", "KG", "KG", "EA", "KG"]})
    assert value_set_fields(profile_extract(frame)) == ["uom"]


def test_a_unique_identifier_is_not_mistaken_for_a_code_list():
    """Low cardinality alone misfires on a small extract; the ratio saves it."""
    frame = pd.DataFrame({"material_number": ["M1", "M2", "M3", "M4"]})
    assert value_set_fields(profile_extract(frame)) == []


@pytest.mark.parametrize("marker", ["", "  ", "NULL", "N/A", "nan"])
def test_normalise_collapses_every_absence_marker(marker):
    assert normalise(marker) == ""


# --- integrity --------------------------------------------------------------

def test_a_reference_outside_scope_raises_an_orphan_defect():
    reference = Reference(rule_id="R1", field_name="plant",
                          target_domain="plant", description="out of scope")
    defects = check_references(
        [{"material_number": "M1", "plant": "NL99"}],
        [reference],
        {"plant": {"NL01"}},
        domain="material",
        key_field="material_number",
    )
    assert len(defects) == 1
    assert defects[0].dimension is Dimension.INTEGRITY


def test_an_in_scope_reference_is_clean():
    reference = Reference(rule_id="R1", field_name="plant",
                          target_domain="plant", description="x")
    assert check_references([{"material_number": "M1", "plant": "NL01"}], [reference],
                            {"plant": {"NL01"}}, domain="m",
                            key_field="material_number") == []


def test_a_blank_reference_is_left_to_the_completeness_rule():
    """Counting it here too would make one missing value two defects."""
    reference = Reference(rule_id="R1", field_name="plant",
                          target_domain="plant", description="x")
    assert check_references([{"material_number": "M1", "plant": ""}], [reference],
                            {"plant": {"NL01"}}, domain="m",
                            key_field="material_number") == []


def test_reference_matching_ignores_case():
    reference = Reference(rule_id="R1", field_name="plant",
                          target_domain="plant", description="x")
    assert check_references([{"material_number": "M1", "plant": "nl01"}], [reference],
                            {"plant": {"NL01"}}, domain="m",
                            key_field="material_number") == []


def test_a_target_domain_with_no_scope_is_skipped_not_failed():
    """Regression: a missing scope file marked every record an orphan.

    Treating "no scope supplied" as "an empty scope" buried the real findings
    under one false defect per record and taught the reader to ignore the
    integrity dimension entirely.
    """
    reference = Reference(rule_id="R1", field_name="plant",
                          target_domain="plant", description="x")
    skipped: list[str] = []
    defects = check_references(
        [{"material_number": "M1", "plant": "NL01"}],
        [reference],
        {},                      # no scope for 'plant' at all
        domain="m",
        key_field="material_number",
        skipped=skipped,
    )
    assert defects == []
    assert skipped == ["plant"]


def test_an_explicitly_empty_scope_still_fails_everything():
    """Different from no scope: an empty list says nothing is in scope."""
    reference = Reference(rule_id="R1", field_name="plant",
                          target_domain="plant", description="x")
    defects = check_references(
        [{"material_number": "M1", "plant": "NL01"}],
        [reference],
        {"plant": set()},
        domain="m",
        key_field="material_number",
    )
    assert len(defects) == 1


def test_a_skipped_dependency_is_reported_on_the_run():
    config = DomainConfig.load(CONFIG / "material.yaml")
    records = read_csv(DATA / "material_legacy_eu.csv")
    result = run_domain(records, config)          # no known_keys
    assert set(result.skipped_references) == {"plant", "profit_center"}


def test_a_run_with_scope_reports_nothing_skipped():
    _, _, result = material_run()
    assert result.skipped_references == []


def test_build_key_set_skips_blanks():
    assert build_key_set([{"plant": "NL01"}, {"plant": ""}], "plant") == {"NL01"}


def test_a_repeated_business_key_is_a_blocking_uniqueness_defect():
    defects = find_duplicate_keys(
        [{"material_number": "M1"}, {"material_number": "M1"}],
        domain="material",
        key_field="material_number",
    )
    assert len(defects) == 2
    assert all(d.severity is Severity.BLOCKING for d in defects)
    assert all(d.dimension is Dimension.UNIQUENESS for d in defects)


def test_distinct_keys_raise_nothing():
    assert find_duplicate_keys([{"material_number": "M1"}, {"material_number": "M2"}],
                               domain="m", key_field="material_number") == []


def test_parse_references_rejects_an_incomplete_entry():
    with pytest.raises(ValueError, match="missing required keys"):
        parse_references([{"id": "R1", "field": "plant"}])


# --- the gate ---------------------------------------------------------------

def defect(key, severity=Severity.BLOCKING):
    return Defect(domain="m", record_key=key, rule_id="R", field_name="f",
                  dimension=Dimension.COMPLETENESS, severity=severity, message="m")


def test_a_blocking_defect_holds_its_record():
    records = [{"material_number": "M1"}, {"material_number": "M2"}]
    result = apply_gate(records, [defect("M1")], domain="m", key_field="material_number")
    assert result.held_keys == ["M1"]
    assert result.load_ready_keys == ["M2"]


def test_an_advisory_defect_does_not_hold_its_record():
    records = [{"material_number": "M1"}]
    result = apply_gate(records, [defect("M1", Severity.ADVISORY)],
                        domain="m", key_field="material_number")
    assert result.load_ready_keys == ["M1"]


def test_an_unmapped_value_holds_its_record_without_a_per_record_defect():
    records = [{"material_number": "M1"}, {"material_number": "M2"}]
    result = apply_gate(records, [], domain="m", key_field="material_number",
                        extra_held_keys=["M1"])
    assert result.held_keys == ["M1"]


def test_several_defects_on_one_record_hold_it_once():
    records = [{"material_number": "M1"}]
    result = apply_gate(records, [defect("M1"), defect("M1")],
                        domain="m", key_field="material_number")
    assert result.held == 1


def test_pass_rate_reflects_what_cleared():
    records = [{"material_number": f"M{i}"} for i in range(4)]
    result = apply_gate(records, [defect("M0")], domain="m", key_field="material_number")
    assert result.pass_rate == 0.75


def test_pass_rate_of_an_empty_extract_is_one_not_a_crash():
    assert apply_gate([], [], domain="m", key_field="k").pass_rate == 1.0


def test_the_scorecard_names_every_dimension_including_the_clean_ones():
    """Omitting a dimension reads as 'never checked', not 'nothing found'."""
    result = apply_gate([{"material_number": "M1"}], [defect("M1")],
                        domain="m", key_field="material_number")
    assert set(result.scorecard()) == {d.name.title() for d in Dimension}
    assert result.scorecard()["Completeness"] == 1
    assert result.scorecard()["Uniqueness"] == 0


def test_load_file_holds_only_what_cleared():
    records = [{"material_number": "M1"}, {"material_number": "M2"}]
    result = apply_gate(records, [defect("M1")], domain="m", key_field="material_number")
    assert load_file_rows(records, result, key_field="material_number") == [
        {"material_number": "M2"}
    ]
    assert held_rows(records, result, key_field="material_number") == [
        {"material_number": "M1"}
    ]


# --- reconciliation ---------------------------------------------------------

def rec(key, amount="10"):
    return {"k": key, "amount": amount}


def test_a_clean_load_reconciles():
    rows = [rec("A"), rec("B")]
    result = reconcile(rows, rows, domain="d", key_field="k",
                       compare_fields=["amount"], total_fields=["amount"])
    assert result.passed


def test_a_missing_record_fails_reconciliation():
    result = reconcile([rec("A"), rec("B")], [rec("A")], domain="d", key_field="k")
    assert not result.passed
    assert result.missing_keys == ["B"]


def test_an_unexpected_record_fails_reconciliation():
    result = reconcile([rec("A")], [rec("A"), rec("B")], domain="d", key_field="k")
    assert result.unexpected_keys == ["B"]
    assert not result.passed


def test_matching_counts_with_changed_values_still_fails():
    """The dangerous case: the dashboard is green and the ledger is wrong."""
    result = reconcile([rec("A", "10")], [rec("A", "100")], domain="d",
                       key_field="k", compare_fields=["amount"])
    assert result.counts.passed
    assert not result.passed
    assert result.mismatches[0].sent == "10"


def test_a_control_total_drift_fails_even_when_counts_agree():
    result = reconcile([rec("A", "10")], [rec("A", "10.5")], domain="d",
                       key_field="k", total_fields=["amount"])
    assert result.counts.passed
    assert not result.passed


def test_a_drift_inside_tolerance_passes():
    result = reconcile([rec("A", "10.00")], [rec("A", "10.005")], domain="d",
                       key_field="k", total_fields=["amount"], tolerance=0.01)
    assert result.passed


def test_control_total_skips_non_numeric_rather_than_zeroing_it():
    assert control_total([rec("A", "10"), rec("B", "abc")], "amount") == 10.0


def test_control_total_reads_thousands_separators():
    assert control_total([rec("A", "1,500")], "amount") == 1500.0


def test_summary_states_the_verdict_in_words():
    result = reconcile([rec("A")], [rec("A")], domain="material", key_field="k")
    assert result.summary()["Result"] == "RECONCILED"


# --- end to end on the shipped sample data ---------------------------------

def material_run():
    config = DomainConfig.load(CONFIG / "material.yaml")
    records = read_csv(DATA / "material_legacy_eu.csv") + read_csv(
        DATA / "material_legacy_in.csv"
    )
    scope = {
        "plant": build_key_set(read_csv(DATA / "scope_plant.csv"), "plant"),
        "profit_center": build_key_set(
            read_csv(DATA / "scope_profit_center.csv"), "profit_center"
        ),
    }
    return config, records, run_domain(records, config, known_keys=scope)


def test_the_shipped_material_config_loads():
    config = DomainConfig.load(CONFIG / "material.yaml")
    assert config.domain == "material"
    assert config.key_field == "material_number"
    assert len(config.rules) >= 10


def test_the_shipped_business_partner_config_loads():
    config = DomainConfig.load(CONFIG / "business_partner.yaml")
    assert config.match_strategies
    assert config.source_priority


def test_a_config_without_a_domain_is_rejected(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("key_field: k\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no 'domain' key"):
        DomainConfig.load(path)


def test_material_run_finds_defects_and_holds_records():
    _, records, result = material_run()
    assert result.gate.total_records == len(records)
    assert result.gate.held > 0
    assert result.gate.load_ready > 0


def test_material_run_finds_the_unmapped_units_and_types():
    _, _, result = material_run()
    fields = {u.field_name for u in result.unmapped}
    assert "material_type" in fields  # KITTING has no target equivalent


def test_material_run_finds_the_out_of_scope_plants():
    _, _, result = material_run()
    orphans = [d for d in result.defects if d.rule_id == "MAT-REF-001"]
    assert orphans, "NL99 and IN03 are not in the plant scope file"


def test_held_and_load_ready_partition_the_extract():
    """Every record goes exactly one way; none is lost or counted twice."""
    _, records, result = material_run()
    assert len(result.load_file()) + len(result.held_file()) == len(records)


def test_no_record_appears_in_both_files():
    _, _, result = material_run()
    ready = {r["material_number"] for r in result.load_file()}
    held = {r["material_number"] for r in result.held_file()}
    assert ready & held == set()


def test_every_blocking_defect_actually_held_its_record():
    _, _, result = material_run()
    held = set(result.gate.held_keys)
    for blocking in result.gate.blocking_defects:
        assert blocking.record_key in held


def test_business_partner_run_merges_a_customer_and_a_vendor():
    config = DomainConfig.load(CONFIG / "business_partner.yaml")
    records = read_csv(DATA / "business_partner_legacy.csv")
    scope = {
        "company_code": build_key_set(
            read_csv(DATA / "scope_company_code.csv"), "company_code"
        )
    }
    result = run_domain(records, config, known_keys=scope)

    assert result.business_partner_groups, "Frostline and Sunrise trade both ways"
    for group in result.business_partner_groups:
        assert set(group.roles()) == {"CUSTOMER", "VENDOR"}


def test_the_workbook_is_written_with_every_expected_sheet(tmp_path):
    from openpyxl import load_workbook

    _, _, result = material_run()
    path = build_workbook(result, str(tmp_path / "readiness.xlsx"))
    sheets = load_workbook(path).sheetnames
    assert "Summary" in sheets
    assert "Defect register" in sheets
    assert "Quality scorecard" in sheets
    assert "Unmapped values" in sheets


def test_csv_round_trip_preserves_a_leading_zero(tmp_path):
    """Type inference turning 0012345 into 12345 breaks every downstream join."""
    path = tmp_path / "x.csv"
    write_csv(path, [{"material_number": "0012345", "d": "x"}])
    assert read_csv(path)[0]["material_number"] == "0012345"


def test_writing_no_rows_produces_an_empty_file_not_a_crash(tmp_path):
    path = tmp_path / "empty.csv"
    write_csv(path, [])
    assert read_csv(path) == []
