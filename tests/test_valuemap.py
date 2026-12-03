"""Value mapping and harmonisation — the unmapped value is the whole point."""

from __future__ import annotations

from harmonia.valuemap import FieldMap, coverage, harmonise


def uom_map(**overrides) -> FieldMap:
    base = {
        "field_name": "base_unit_of_measure",
        "mapping": {"EA": "EA", "EACH": "EA", "PC": "EA", "KG": "KG", "KILO": "KG"},
    }
    base.update(overrides)
    return FieldMap(**base)


def run(records, maps=None, key_field="material_number"):
    return harmonise(records, maps or {"base_unit_of_measure": uom_map()},
                     key_field=key_field)


# --- lookup -----------------------------------------------------------------

def test_maps_a_known_value():
    assert uom_map().lookup("EACH") == ("EA", True)


def test_lookup_is_case_insensitive():
    """Legacy extracts are not consistent about case; the map must not care."""
    assert uom_map().lookup("each") == ("EA", True)
    assert uom_map().lookup("Each") == ("EA", True)


def test_lookup_trims_surrounding_space():
    assert uom_map().lookup("  KG  ") == ("KG", True)


def test_unmapped_value_reports_as_unmapped():
    assert uom_map().lookup("LTR") == (None, False)


def test_blank_is_not_an_unmapped_value():
    """A blank is a completeness defect the rule engine already owns."""
    assert uom_map().lookup("") == ("", True)
    assert uom_map().lookup(None) == ("", True)


def test_pass_through_accepts_anything_non_blank():
    free_text = FieldMap(field_name="d", mapping={}, pass_through=True)
    assert free_text.lookup("Magnum Classic 110ml") == ("Magnum Classic 110ml", True)


def test_default_catches_what_the_map_misses():
    with_default = uom_map(default="EA")
    assert with_default.lookup("WIDGET") == ("EA", True)


def test_explicit_map_entry_beats_the_default():
    with_default = uom_map(default="EA")
    assert with_default.lookup("KG") == ("KG", True)


# --- harmonise --------------------------------------------------------------

def test_harmonise_rewrites_values_to_the_target_set():
    result = run([{"material_number": "M1", "base_unit_of_measure": "EACH"}])
    assert result.records[0]["base_unit_of_measure"] == "EA"


def test_harmonise_collapses_synonyms_onto_one_target_value():
    result = run([
        {"material_number": "M1", "base_unit_of_measure": "EACH"},
        {"material_number": "M2", "base_unit_of_measure": "PC"},
        {"material_number": "M3", "base_unit_of_measure": "EA"},
    ])
    assert {r["base_unit_of_measure"] for r in result.records} == {"EA"}


def test_unmapped_value_is_collected_with_its_record_count():
    result = run([
        {"material_number": "M1", "base_unit_of_measure": "LTR"},
        {"material_number": "M2", "base_unit_of_measure": "LTR"},
    ])
    assert len(result.unmapped) == 1
    assert result.unmapped[0].record_count == 2
    assert result.unmapped[0].value == "LTR"


def test_unmapped_value_leaves_the_original_in_place():
    """Substituting a placeholder would hide the problem from the file."""
    result = run([{"material_number": "M1", "base_unit_of_measure": "LTR"}])
    assert result.records[0]["base_unit_of_measure"] == "LTR"


def test_unmapped_value_records_which_systems_it_came_from():
    result = run([
        {"material_number": "M1", "base_unit_of_measure": "LTR", "source_system": "EU"},
        {"material_number": "M2", "base_unit_of_measure": "LTR", "source_system": "IN"},
    ])
    assert result.unmapped[0].source_systems == ["EU", "IN"]


def test_unmapped_values_sort_by_blast_radius():
    """Biggest first: that is the order the business session should follow."""
    result = run([
        {"material_number": "M1", "base_unit_of_measure": "LTR"},
        {"material_number": "M2", "base_unit_of_measure": "CS"},
        {"material_number": "M3", "base_unit_of_measure": "CS"},
    ])
    assert [u.value for u in result.unmapped] == ["CS", "LTR"]


def test_case_variants_of_one_unmapped_value_group_together():
    result = run([
        {"material_number": "M1", "base_unit_of_measure": "ltr"},
        {"material_number": "M2", "base_unit_of_measure": "LTR"},
    ])
    assert len(result.unmapped) == 1
    assert result.unmapped[0].record_count == 2


def test_example_keys_are_capped():
    records = [{"material_number": f"M{i}", "base_unit_of_measure": "LTR"} for i in range(20)]
    result = harmonise(records, {"base_unit_of_measure": uom_map()},
                       key_field="material_number", max_examples=3)
    assert len(result.unmapped[0].example_keys) == 3
    assert result.unmapped[0].record_count == 20


def test_clean_extract_is_load_ready():
    result = run([{"material_number": "M1", "base_unit_of_measure": "EA"}])
    assert result.is_load_ready


def test_any_unmapped_value_makes_the_extract_not_load_ready():
    result = run([{"material_number": "M1", "base_unit_of_measure": "LTR"}])
    assert not result.is_load_ready


def test_unmapped_keys_names_the_records_to_hold():
    result = run([
        {"material_number": "M1", "base_unit_of_measure": "LTR"},
        {"material_number": "M2", "base_unit_of_measure": "EA"},
    ])
    assert result.unmapped_keys() == {"M1"}


def test_field_absent_from_the_record_is_skipped_not_flagged():
    result = run([{"material_number": "M1"}])
    assert result.unmapped == []


def test_harmonise_does_not_mutate_the_input():
    source = [{"material_number": "M1", "base_unit_of_measure": "EACH"}]
    run(source)
    assert source[0]["base_unit_of_measure"] == "EACH"


def test_other_fields_survive_harmonisation_untouched():
    result = run([{"material_number": "M1", "base_unit_of_measure": "EACH",
                   "material_description": "Magnum Classic"}])
    assert result.records[0]["material_description"] == "Magnum Classic"


# --- coverage ---------------------------------------------------------------

def test_coverage_is_reported_per_field():
    records = [
        {"base_unit_of_measure": "EA"},
        {"base_unit_of_measure": "EACH"},
        {"base_unit_of_measure": "LTR"},
        {"base_unit_of_measure": "CS"},
    ]
    assert coverage(records, uom_map()) == 0.5


def test_coverage_ignores_blanks():
    """A blank is not a mapping failure, so it must not drag coverage down."""
    records = [{"base_unit_of_measure": "EA"}, {"base_unit_of_measure": ""}]
    assert coverage(records, uom_map()) == 1.0


def test_coverage_of_an_empty_field_is_total_not_zero():
    assert coverage([{"base_unit_of_measure": ""}], uom_map()) == 1.0
