"""The command line: every subcommand, its output, and its exit code.

Exit codes matter more than they look. `run --strict` and `delta` and
`reconcile` are meant to sit in a pipeline as gates, and a gate that always
exits zero is not a gate.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from harmonia.cli import main

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
DATA = ROOT / "data"

MATERIAL_SOURCES = [
    str(DATA / "material_legacy_eu.csv"),
    str(DATA / "material_legacy_in.csv"),
]
MATERIAL_SCOPE = [str(DATA / "scope_plant.csv"), str(DATA / "scope_profit_center.csv")]


def run_cli(*args) -> int:
    return main([str(a) for a in args])


# --- profile ----------------------------------------------------------------

def test_profile_reports_completeness_and_candidate_keys(capsys):
    assert run_cli("profile", "--source", *MATERIAL_SOURCES) == 0
    out = capsys.readouterr().out
    assert "Profiled 60 records" in out
    assert "Candidate keys" in out
    assert "Needs a value map" in out


def test_profile_of_an_empty_source_fails_cleanly(tmp_path, capsys):
    empty = tmp_path / "empty.csv"
    empty.write_text("a,b\n", encoding="utf-8")
    assert run_cli("profile", "--source", empty) == 1
    assert "no records" in capsys.readouterr().err


# --- run --------------------------------------------------------------------

def test_run_writes_every_artefact(tmp_path, capsys):
    assert run_cli("run", "--config", CONFIG / "material.yaml",
                   "--source", *MATERIAL_SOURCES,
                   "--scope", *MATERIAL_SCOPE, "--out", tmp_path) == 0
    out = capsys.readouterr().out
    assert "Load ready" in out and "Held at gate" in out

    assert (tmp_path / "material_readiness.xlsx").exists()
    assert (tmp_path / "material_load_ready.csv").exists()
    assert (tmp_path / "material_held.csv").exists()
    assert list(tmp_path.glob("material_snapshot_*.json"))


def test_run_reports_every_quality_dimension(tmp_path, capsys):
    run_cli("run", "--config", CONFIG / "material.yaml", "--source", *MATERIAL_SOURCES,
            "--out", tmp_path)
    out = capsys.readouterr().out
    for dimension in ("Completeness", "Validity", "Consistency", "Uniqueness",
                      "Integrity", "Conformity"):
        assert dimension in out


def test_run_names_the_unmapped_values_that_block_the_load(tmp_path, capsys):
    run_cli("run", "--config", CONFIG / "material.yaml", "--source", *MATERIAL_SOURCES,
            "--out", tmp_path)
    assert "KITTING" in capsys.readouterr().out


def test_strict_exits_non_zero_when_records_are_held(tmp_path):
    """So it can gate a pipeline."""
    assert run_cli("run", "--config", CONFIG / "material.yaml",
                   "--source", *MATERIAL_SOURCES, "--out", tmp_path, "--strict") == 1


def test_without_strict_a_held_record_still_exits_zero(tmp_path):
    assert run_cli("run", "--config", CONFIG / "material.yaml",
                   "--source", *MATERIAL_SOURCES, "--out", tmp_path) == 0


def test_run_with_waivers_reports_and_applies_them(tmp_path, capsys):
    assert run_cli("run", "--config", CONFIG / "material.yaml",
                   "--source", *MATERIAL_SOURCES, "--scope", *MATERIAL_SCOPE,
                   "--waivers", CONFIG / "waivers.yaml", "--out", tmp_path) == 0
    out = capsys.readouterr().out
    assert "Defects waived" in out
    sheets = load_workbook(tmp_path / "material_readiness.xlsx").sheetnames
    assert "Waiver register" in sheets


def test_the_workbook_carries_the_source_profile(tmp_path):
    run_cli("run", "--config", CONFIG / "material.yaml", "--source", *MATERIAL_SOURCES,
            "--out", tmp_path)
    assert "Source profile" in load_workbook(tmp_path / "material_readiness.xlsx").sheetnames


def test_the_business_partner_run_reports_its_merges(tmp_path, capsys):
    assert run_cli("run", "--config", CONFIG / "business_partner.yaml",
                   "--source", DATA / "business_partner_legacy.csv",
                   "--scope", DATA / "scope_company_code.csv", "--out", tmp_path) == 0
    assert "customer+vendor merges" in capsys.readouterr().out


def test_the_finance_run_works(tmp_path, capsys):
    assert run_cli("run", "--config", CONFIG / "profit_center.yaml",
                   "--source", DATA / "profit_center_legacy.csv",
                   "--scope", DATA / "scope_company_code.csv", "--out", tmp_path) == 0
    assert "profit_center" in capsys.readouterr().out


def test_run_with_no_records_fails_cleanly(tmp_path, capsys):
    empty = tmp_path / "e.csv"
    empty.write_text("material_number\n", encoding="utf-8")
    assert run_cli("run", "--config", CONFIG / "material.yaml", "--source", empty,
                   "--out", tmp_path) == 1
    assert "no records" in capsys.readouterr().err


# --- spec -------------------------------------------------------------------

def test_spec_writes_markdown_and_a_workbook(tmp_path, capsys):
    assert run_cli("spec", "--config", CONFIG / "material.yaml", "--out", tmp_path) == 0
    assert (tmp_path / "material_data_requirements.md").exists()
    assert (tmp_path / "material_data_requirements.xlsx").exists()
    assert "Fields governed" in capsys.readouterr().out


# --- plan -------------------------------------------------------------------

def test_plan_sequences_the_shipped_domains(tmp_path, capsys):
    assert run_cli("plan", "--config", CONFIG / "profit_center.yaml",
                   CONFIG / "material.yaml", CONFIG / "business_partner.yaml",
                   "--out", tmp_path / "plan.md") == 0
    out = capsys.readouterr().out
    assert "Wave 1" in out and "Wave 2" in out
    assert "Must already exist" in out
    assert (tmp_path / "plan.md").exists()


def test_plan_exits_non_zero_on_a_cycle(tmp_path, capsys):
    for name, target in (("a", "b"), ("b", "a")):
        (tmp_path / f"{name}.yaml").write_text(
            f"domain: {name}\nkey_field: k\nreferences:\n"
            f"  - {{id: R, field: f, target_domain: {target}}}\n",
            encoding="utf-8",
        )
    assert run_cli("plan", "--config", tmp_path / "a.yaml", tmp_path / "b.yaml") == 1
    assert "Cycles blocking" in capsys.readouterr().out


# --- mapping ----------------------------------------------------------------

def test_mapping_export_writes_the_request_workbook(tmp_path, capsys):
    out = tmp_path / "req.xlsx"
    assert run_cli("mapping", "export", "--config", CONFIG / "material.yaml",
                   "--source", *MATERIAL_SOURCES, "--out", out) == 0
    assert out.exists()
    assert "Records blocked" in capsys.readouterr().out


def test_mapping_export_says_so_when_there_is_nothing_to_ask(tmp_path, capsys):
    config = tmp_path / "clean.yaml"
    config.write_text("domain: t\nkey_field: k\n", encoding="utf-8")
    source = tmp_path / "s.csv"
    source.write_text("k\nM1\n", encoding="utf-8")
    assert run_cli("mapping", "export", "--config", config, "--source", source,
                   "--out", tmp_path / "r.xlsx") == 0
    assert "every value already maps" in capsys.readouterr().out


def test_mapping_import_round_trips_into_yaml(tmp_path, capsys):
    request = tmp_path / "req.xlsx"
    run_cli("mapping", "export", "--config", CONFIG / "material.yaml",
            "--source", *MATERIAL_SOURCES, "--out", request)

    workbook = load_workbook(request)
    sheet = workbook["Value mapping"]
    headers = [c.value for c in sheet[1]]
    for row in range(2, sheet.max_row + 1):
        sheet.cell(row=row, column=headers.index("Target value") + 1, value="HAWA")
        sheet.cell(row=row, column=headers.index("Decision") + 1, value="MAP")
    returned = tmp_path / "ret.xlsx"
    workbook.save(returned)

    generated = tmp_path / "gen.yaml"
    assert run_cli("mapping", "import", "--workbook", returned, "--out", generated) == 0
    assert "agreed mappings" in capsys.readouterr().out
    assert "HAWA" in generated.read_text(encoding="utf-8")


def test_mapping_import_fails_and_writes_nothing_on_a_bad_target(tmp_path, capsys):
    request = tmp_path / "req.xlsx"
    run_cli("mapping", "export", "--config", CONFIG / "material.yaml",
            "--source", *MATERIAL_SOURCES, "--out", request)

    workbook = load_workbook(request)
    sheet = workbook["Value mapping"]
    headers = [c.value for c in sheet[1]]
    sheet.cell(row=2, column=headers.index("Target value") + 1, value="NOT_A_REAL_CODE")
    sheet.cell(row=2, column=headers.index("Decision") + 1, value="MAP")
    returned = tmp_path / "ret.xlsx"
    workbook.save(returned)

    generated = tmp_path / "gen.yaml"
    assert run_cli("mapping", "import", "--workbook", returned,
                   "--config", CONFIG / "material.yaml", "--strict-targets",
                   "--out", generated) == 1
    assert "nothing written" in capsys.readouterr().out
    assert not generated.exists()


# --- delta ------------------------------------------------------------------

def _snapshot(tmp_path, name, sources, taken):
    out = tmp_path / name
    run_cli("run", "--config", CONFIG / "material.yaml", "--source", *sources,
            "--scope", *MATERIAL_SCOPE, "--out", out)
    path = next(out.glob("material_snapshot_*.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["taken"] = taken
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _improved_extract(tmp_path):
    import csv

    rows = list(csv.DictReader((DATA / "material_legacy_eu.csv").open(encoding="utf-8")))
    for row in rows:
        if row["material_number"] == "MAT-100021":
            row["material_description"] = "Magnum Ruby 110ml single"
    path = tmp_path / "week2.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_delta_reports_an_improvement_and_exits_zero(tmp_path, capsys):
    first = _snapshot(tmp_path, "w1", MATERIAL_SOURCES, "2026-11-30")
    better = _improved_extract(tmp_path)
    second = _snapshot(tmp_path, "w2", [better, MATERIAL_SOURCES[1]], "2026-12-07")

    assert run_cli("delta", "--before", first, "--after", second) == 0
    out = capsys.readouterr().out
    assert "Improved" in out
    assert "Movement by rule" in out


def test_delta_exits_non_zero_on_a_regression(tmp_path, capsys):
    """Reversed arguments turn the fix into a new defect."""
    first = _snapshot(tmp_path, "w1", MATERIAL_SOURCES, "2026-11-30")
    better = _improved_extract(tmp_path)
    second = _snapshot(tmp_path, "w2", [better, MATERIAL_SOURCES[1]], "2026-12-07")

    # Re-date so the better run is 'before' and the worse one is 'after'.
    for path, taken in ((second, "2026-11-30"), (first, "2026-12-07")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["taken"] = taken
        path.write_text(json.dumps(data), encoding="utf-8")

    assert run_cli("delta", "--before", second, "--after", first) == 1
    assert "REGRESSED" in capsys.readouterr().out


def test_delta_writes_a_workbook_when_asked(tmp_path):
    first = _snapshot(tmp_path, "w1", MATERIAL_SOURCES, "2026-11-30")
    second = _snapshot(tmp_path, "w2", MATERIAL_SOURCES, "2026-12-07")
    out = tmp_path / "delta.xlsx"
    run_cli("delta", "--before", first, "--after", second, "--out", out)
    assert "Movement by rule" in load_workbook(out).sheetnames


def test_trend_needs_at_least_two_snapshots(tmp_path, capsys):
    first = _snapshot(tmp_path, "w1", MATERIAL_SOURCES, "2026-11-30")
    assert run_cli("delta", "--trend", first) == 1
    assert "at least two" in capsys.readouterr().err


def test_trend_prints_a_table(tmp_path, capsys):
    first = _snapshot(tmp_path, "w1", MATERIAL_SOURCES, "2026-11-30")
    second = _snapshot(tmp_path, "w2", MATERIAL_SOURCES, "2026-12-07")
    assert run_cli("delta", "--trend", first, second) == 0
    assert "Pass rate %" in capsys.readouterr().out


# --- reconcile --------------------------------------------------------------

def test_reconcile_passes_on_an_identical_load(tmp_path, capsys):
    run_cli("run", "--config", CONFIG / "material.yaml", "--source", *MATERIAL_SOURCES,
            "--out", tmp_path)
    loaded = tmp_path / "material_load_ready.csv"
    assert run_cli("reconcile", "--sent", loaded, "--loaded", loaded,
                   "--key", "material_number", "--total", "gross_weight") == 0
    assert "RECONCILED" in capsys.readouterr().out


def test_reconcile_fails_on_a_truncated_load(tmp_path, capsys):
    run_cli("run", "--config", CONFIG / "material.yaml", "--source", *MATERIAL_SOURCES,
            "--out", tmp_path)
    sent = tmp_path / "material_load_ready.csv"
    lines = sent.read_text(encoding="utf-8").splitlines(keepends=True)
    short = tmp_path / "short.csv"
    short.write_text("".join(lines[:-5]), encoding="utf-8")

    assert run_cli("reconcile", "--sent", sent, "--loaded", short,
                   "--key", "material_number", "--total", "gross_weight") == 1
    out = capsys.readouterr().out
    assert "NOT RECONCILED" in out
    assert "Missing in target" in out


def test_reconcile_reports_a_field_mismatch(tmp_path, capsys):
    import csv

    run_cli("run", "--config", CONFIG / "material.yaml", "--source", *MATERIAL_SOURCES,
            "--out", tmp_path)
    sent = tmp_path / "material_load_ready.csv"
    rows = list(csv.DictReader(sent.open(encoding="utf-8")))
    rows[0]["material_description"] = "SOMETHING ELSE ENTIRELY"
    changed = tmp_path / "changed.csv"
    with changed.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    assert run_cli("reconcile", "--sent", sent, "--loaded", changed,
                   "--key", "material_number", "--compare", "material_description") == 1
    assert "Field mismatches" in capsys.readouterr().out


# --- argument handling ------------------------------------------------------

def test_no_command_is_an_error():
    with pytest.raises(SystemExit):
        main([])


def test_an_unknown_command_is_an_error():
    with pytest.raises(SystemExit):
        main(["frobnicate"])
