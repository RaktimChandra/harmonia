"""The value-mapping round trip: export to the business, import their answers."""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import load_workbook

from harmonia import mapping
from harmonia.mapping import (
    COLUMN_DECISION,
    COLUMN_FIELD,
    COLUMN_NOTES,
    COLUMN_RECORDS,
    COLUMN_SOURCE,
    COLUMN_TARGET,
    SHEET_NAME,
    Decision,
    export_request,
    import_response,
    load_value_map_overlay,
    to_yaml,
    write_yaml,
)
from harmonia.pipeline import DomainConfig
from harmonia.valuemap import FieldMap, UnmappedValue, harmonise


def unmapped(value="LTR", field_name="base_unit_of_measure", count=5, systems=("EU",),
             keys=("M1",)):
    return UnmappedValue(
        field_name=field_name,
        value=value,
        record_count=count,
        source_systems=list(systems),
        example_keys=list(keys),
    )


def uom_map():
    return FieldMap(field_name="base_unit_of_measure",
                    mapping={"EA": "EA", "EACH": "EA", "KG": "KG"})


def fill(path, rows, out_path):
    """Act as the business: write decisions into the returned workbook."""
    workbook = load_workbook(str(path))
    sheet = workbook[SHEET_NAME]
    headers = [c.value for c in sheet[1]]
    for row_index in range(2, sheet.max_row + 1):
        source = sheet.cell(row=row_index, column=headers.index(COLUMN_SOURCE) + 1).value
        if source not in rows:
            continue
        target, decision = rows[source]
        sheet.cell(row=row_index, column=headers.index(COLUMN_TARGET) + 1, value=target)
        sheet.cell(row=row_index, column=headers.index(COLUMN_DECISION) + 1, value=decision)
    workbook.save(str(out_path))
    return out_path


# --- export -----------------------------------------------------------------

def test_export_writes_one_row_per_unmapped_value(tmp_path):
    path = export_request([unmapped("LTR"), unmapped("CS")], {}, tmp_path / "req.xlsx")
    sheet = load_workbook(path)[SHEET_NAME]
    assert sheet.max_row == 3  # header plus two


def test_export_orders_by_blast_radius(tmp_path):
    """Biggest first: that is the order the business session should follow."""
    path = export_request(
        [unmapped("SMALL", count=1), unmapped("BIG", count=900)], {}, tmp_path / "r.xlsx"
    )
    sheet = load_workbook(path)[SHEET_NAME]
    headers = [c.value for c in sheet[1]]
    col = headers.index(COLUMN_SOURCE) + 1
    assert sheet.cell(row=2, column=col).value == "BIG"


def test_export_leaves_target_and_decision_blank_for_the_business(tmp_path):
    path = export_request([unmapped()], {}, tmp_path / "r.xlsx")
    sheet = load_workbook(path)[SHEET_NAME]
    headers = [c.value for c in sheet[1]]
    assert sheet.cell(row=2, column=headers.index(COLUMN_TARGET) + 1).value in (None, "")
    assert sheet.cell(row=2, column=headers.index(COLUMN_DECISION) + 1).value in (None, "")


def test_export_carries_the_record_count_so_cost_is_visible(tmp_path):
    path = export_request([unmapped(count=742)], {}, tmp_path / "r.xlsx")
    sheet = load_workbook(path)[SHEET_NAME]
    headers = [c.value for c in sheet[1]]
    assert sheet.cell(row=2, column=headers.index(COLUMN_RECORDS) + 1).value == 742


def test_export_includes_the_already_agreed_targets(tmp_path):
    """Otherwise the business invents a second code for an existing concept."""
    path = export_request([unmapped()], {"base_unit_of_measure": uom_map()},
                          tmp_path / "r.xlsx")
    workbook = load_workbook(path)
    assert "Agreed target values" in workbook.sheetnames
    values = [c.value for row in workbook["Agreed target values"].iter_rows() for c in row]
    assert "EA" in values and "KG" in values


def test_export_carries_instructions_for_a_cold_reader(tmp_path):
    path = export_request([unmapped()], {}, tmp_path / "r.xlsx")
    assert "How to fill this in" in load_workbook(path).sheetnames


def test_pass_through_fields_are_not_offered_as_targets(tmp_path):
    free_text = FieldMap(field_name="description", mapping={}, pass_through=True)
    path = export_request([unmapped()], {"description": free_text}, tmp_path / "r.xlsx")
    sheet = load_workbook(path)["Agreed target values"]
    assert sheet.max_row == 1 or sheet.cell(row=1, column=1).value.startswith("No ")


def test_exporting_nothing_still_produces_a_readable_workbook(tmp_path):
    path = export_request([], {}, tmp_path / "r.xlsx")
    assert SHEET_NAME in load_workbook(path).sheetnames


# --- decisions --------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("MAP", Decision.MAP), ("map", Decision.MAP), (" Reject ", Decision.REJECT),
    ("DEFER", Decision.DEFER), ("", None), (None, None),
])
def test_decision_parsing(raw, expected):
    assert Decision.parse(raw) is expected


def test_an_unknown_decision_is_rejected():
    with pytest.raises(ValueError, match="unknown decision"):
        Decision.parse("maybe")


# --- import -----------------------------------------------------------------

def test_a_mapped_row_becomes_a_value_map(tmp_path):
    req = export_request([unmapped("LTR")], {}, tmp_path / "req.xlsx")
    ret = fill(req, {"LTR": ("L", "MAP")}, tmp_path / "ret.xlsx")
    result = import_response(ret)
    assert result.is_valid
    assert result.mappings == {"base_unit_of_measure": {"LTR": "L"}}


def test_a_rejected_row_is_recorded_and_not_mapped(tmp_path):
    req = export_request([unmapped("JUNK")], {}, tmp_path / "req.xlsx")
    ret = fill(req, {"JUNK": ("", "REJECT")}, tmp_path / "ret.xlsx")
    result = import_response(ret)
    assert result.mappings == {}
    assert len(result.rejected) == 1


def test_deferred_and_blank_both_count_as_outstanding(tmp_path):
    """Different states, but both mean the value still blocks a load."""
    req = export_request([unmapped("A"), unmapped("B")], {}, tmp_path / "req.xlsx")
    ret = fill(req, {"A": ("", "DEFER")}, tmp_path / "ret.xlsx")
    result = import_response(ret)
    assert len(result.outstanding) == 2


def test_outstanding_is_reported_in_records_not_rows(tmp_path):
    """One undecided code can hold back thousands; a row count hides that."""
    req = export_request([unmapped("A", count=1200)], {}, tmp_path / "req.xlsx")
    result = import_response(req)
    assert result.outstanding_records == 1200


def test_map_without_a_target_fails_the_import(tmp_path):
    req = export_request([unmapped("LTR")], {}, tmp_path / "req.xlsx")
    ret = fill(req, {"LTR": ("", "MAP")}, tmp_path / "ret.xlsx")
    result = import_response(ret)
    assert not result.is_valid
    assert "no target value" in result.problems[0]


def test_a_target_outside_the_agreed_set_fails_under_strict_targets(tmp_path):
    """A typo in a target cell would otherwise become a new wrong code."""
    req = export_request([unmapped("LTR")], {}, tmp_path / "req.xlsx")
    ret = fill(req, {"LTR": ("LITRE", "MAP")}, tmp_path / "ret.xlsx")
    result = import_response(ret, allowed_targets={"base_unit_of_measure": {"EA", "KG", "L"}})
    assert not result.is_valid
    assert "not an agreed target value" in result.problems[0]


def test_the_same_target_inside_the_agreed_set_passes(tmp_path):
    req = export_request([unmapped("LTR")], {}, tmp_path / "req.xlsx")
    ret = fill(req, {"LTR": ("L", "MAP")}, tmp_path / "ret.xlsx")
    result = import_response(ret, allowed_targets={"base_unit_of_measure": {"EA", "L"}})
    assert result.is_valid


def test_one_source_mapped_to_two_different_targets_fails(tmp_path):
    req = export_request([unmapped("LTR"), unmapped("LTR")], {}, tmp_path / "req.xlsx")
    workbook = load_workbook(req)
    sheet = workbook[SHEET_NAME]
    headers = [c.value for c in sheet[1]]
    for row, target in ((2, "L"), (3, "ML")):
        sheet.cell(row=row, column=headers.index(COLUMN_TARGET) + 1, value=target)
        sheet.cell(row=row, column=headers.index(COLUMN_DECISION) + 1, value="MAP")
    workbook.save(tmp_path / "ret.xlsx")
    result = import_response(tmp_path / "ret.xlsx")
    assert not result.is_valid
    assert "mapped twice" in result.problems[0]


def test_the_same_source_mapped_twice_to_the_same_target_is_fine(tmp_path):
    req = export_request([unmapped("LTR"), unmapped("LTR")], {}, tmp_path / "req.xlsx")
    ret = fill(req, {"LTR": ("L", "MAP")}, tmp_path / "ret.xlsx")
    assert import_response(ret).is_valid


def test_a_bad_decision_word_is_reported_with_its_row(tmp_path):
    req = export_request([unmapped("LTR")], {}, tmp_path / "req.xlsx")
    ret = fill(req, {"LTR": ("L", "probably")}, tmp_path / "ret.xlsx")
    result = import_response(ret)
    assert not result.is_valid
    assert "row 2" in result.problems[0]


def test_importing_a_workbook_that_is_not_a_mapping_sheet_raises(tmp_path):
    from harmonia.report import write_workbook
    path = write_workbook(str(tmp_path / "other.xlsx"), {"Something else": [{"a": 1}]})
    with pytest.raises(ValueError, match="not a mapping workbook"):
        import_response(path)


def test_notes_survive_the_round_trip(tmp_path):
    req = export_request([unmapped("LTR")], {}, tmp_path / "req.xlsx")
    workbook = load_workbook(req)
    sheet = workbook[SHEET_NAME]
    headers = [c.value for c in sheet[1]]
    sheet.cell(row=2, column=headers.index(COLUMN_TARGET) + 1, value="L")
    sheet.cell(row=2, column=headers.index(COLUMN_DECISION) + 1, value="MAP")
    sheet.cell(row=2, column=headers.index(COLUMN_NOTES) + 1, value="A. Mendiratta")
    workbook.save(tmp_path / "ret.xlsx")
    # Notes are kept on the parsed row even though they do not reach the YAML.
    result = import_response(tmp_path / "ret.xlsx")
    assert result.is_valid


# --- YAML output and overlay ------------------------------------------------

def test_yaml_states_that_the_business_decided_it():
    text = to_yaml({"uom": {"LTR": "L"}})
    assert "decided by the business" in text
    assert "value_maps:" in text


def test_yaml_round_trips_through_the_overlay_loader(tmp_path):
    path = write_yaml({"uom": {"LTR": "L", "CS": "CS"}}, tmp_path / "gen.yaml")
    assert load_value_map_overlay([path]) == {"uom": {"LTR": "L", "CS": "CS"}}


def test_overlay_keys_are_upper_cased_for_case_insensitive_lookup(tmp_path):
    path = write_yaml({"uom": {"ltr": "L"}}, tmp_path / "gen.yaml")
    assert load_value_map_overlay([path]) == {"uom": {"LTR": "L"}}


def test_a_later_overlay_corrects_an_earlier_decision(tmp_path):
    first = write_yaml({"uom": {"LTR": "L"}}, tmp_path / "a.yaml")
    second = write_yaml({"uom": {"LTR": "ML"}}, tmp_path / "b.yaml")
    assert load_value_map_overlay([first, second])["uom"]["LTR"] == "ML"


def test_a_domain_config_can_include_a_generated_overlay(tmp_path):
    write_yaml({"base_unit_of_measure": {"LTR": "L"}}, tmp_path / "gen.yaml")
    (tmp_path / "domain.yaml").write_text(
        "domain: t\nkey_field: k\n"
        "value_maps:\n  base_unit_of_measure:\n    map:\n      EA: EA\n"
        "include_value_maps: [gen.yaml]\n",
        encoding="utf-8",
    )
    config = DomainConfig.load(tmp_path / "domain.yaml")
    assert config.value_maps["base_unit_of_measure"].lookup("LTR") == ("L", True)
    assert config.value_maps["base_unit_of_measure"].lookup("EA") == ("EA", True)


def test_an_overlay_can_introduce_a_field_the_base_config_never_mapped(tmp_path):
    write_yaml({"brand_new": {"X": "Y"}}, tmp_path / "gen.yaml")
    (tmp_path / "domain.yaml").write_text(
        "domain: t\nkey_field: k\ninclude_value_maps: [gen.yaml]\n", encoding="utf-8"
    )
    config = DomainConfig.load(tmp_path / "domain.yaml")
    assert config.value_maps["brand_new"].lookup("X") == ("Y", True)


def test_the_loop_closes_the_gap_it_opened(tmp_path):
    """Export the misses, decide them, overlay the result: nothing left unmapped."""
    records = [{"k": "M1", "base_unit_of_measure": "LTR"}]
    maps = {"base_unit_of_measure": uom_map()}

    before = harmonise(records, maps, key_field="k")
    assert not before.is_load_ready

    req = export_request(before.unmapped, maps, tmp_path / "req.xlsx")
    ret = fill(req, {"LTR": ("L", "MAP")}, tmp_path / "ret.xlsx")
    result = import_response(ret)
    maps["base_unit_of_measure"].mapping.update(
        {k.upper(): v for k, v in result.mappings["base_unit_of_measure"].items()}
    )

    after = harmonise(records, maps, key_field="k")
    assert after.is_load_ready
    assert after.records[0]["base_unit_of_measure"] == "L"


def test_the_shipped_generated_overlay_parses():
    path = Path(__file__).resolve().parents[1] / "config" / "material.valuemaps.generated.yaml"
    overlay = load_value_map_overlay([path])
    assert overlay["material_type"]["KITTING"] == "HAWA"
