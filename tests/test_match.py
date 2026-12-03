"""Matching, survivorship, and the customer-vendor Business Partner case."""

from __future__ import annotations

import pytest

from harmonia.match import (
    build_match_key,
    consolidate,
    find_groups,
    normalise_name,
    normalise_tax_id,
    survive,
)

STRATEGIES = [["tax_id", "country"], ["name", "country"]]
PRIORITY = ["SAP_ECC_EU", "SAP_ECC_IN", "LEGACY_CRM"]


def bp(number, name, *, record_type="CUSTOMER", country="NL", tax_id="",
       source="SAP_ECC_EU", **extra):
    return {
        "partner_number": number,
        "name": name,
        "record_type": record_type,
        "country": country,
        "tax_id": tax_id,
        "source_system": source,
        **extra,
    }


# --- normalisation ----------------------------------------------------------

@pytest.mark.parametrize("raw", [
    "Frostline Distributors B.V.",
    "FROSTLINE DISTRIBUTORS PRIVATE LIMITED",
    "Frostline Distributors BV",
    "  frostline   distributors  ltd  ",
])
def test_legal_suffixes_and_punctuation_fall_away(raw):
    assert normalise_name(raw) == "FROSTLINE DISTRIBUTORS"


@pytest.mark.parametrize("raw,expected", [
    ("Albero Supermercati S.p.A.", "ALBERO SUPERMERCATI"),
    ("Deccan Quick Commerce Pvt. Ltd.", "DECCAN QUICK COMMERCE"),
    ("Ben and Jerry's Homemade Inc", "BEN AND JERRYS HOMEMADE"),
])
def test_dotted_abbreviations_survive_as_one_token(raw, expected):
    """Regression: splitting on the dot left "B.V." as two stray letters,
    so it never matched the suffix list and "B V" stayed in the match key."""
    assert normalise_name(raw) == expected


def test_distinct_companies_do_not_collapse():
    assert normalise_name("Harbour Foods Ltd") != normalise_name("Harbour Freight Ltd")


def test_a_name_that_is_only_a_legal_form_normalises_to_nothing():
    assert normalise_name("Ltd.") == ""


def test_tax_id_formatting_is_stripped():
    assert normalise_tax_id("27-AABCS 1234 A1Z5") == "27AABCS1234A1Z5"


# --- match keys -------------------------------------------------------------

def test_match_key_combines_the_strategy_components():
    key = build_match_key(bp("C1", "Frostline BV", tax_id="NL812345678B01"),
                          ["tax_id", "country"])
    assert key == "NL812345678B01|NL"


def test_match_key_is_none_when_a_component_is_blank():
    """A key built from a blank would collide every incomplete record."""
    assert build_match_key(bp("C1", "Frostline BV", tax_id=""),
                           ["tax_id", "country"]) is None


def test_blank_component_anywhere_in_the_strategy_voids_the_key():
    assert build_match_key(bp("C1", "Frostline BV", tax_id="X", country=""),
                           ["tax_id", "country"]) is None


# --- grouping ---------------------------------------------------------------

def test_same_tax_id_groups_records_together():
    records = [
        bp("C-1", "Frostline Distributors B.V.", tax_id="NL812345678B01"),
        bp("V-1", "Frostline Distributors Private Limited",
           record_type="VENDOR", tax_id="NL812345678B01"),
    ]
    groups = [g for g in find_groups(records, STRATEGIES, key_field="partner_number")
              if g.is_duplicate]
    assert len(groups) == 1
    assert groups[0].size == 2


def test_name_and_country_catch_what_a_missing_tax_id_misses():
    records = [
        bp("C-1", "Harbour Foods Ltd", country="GB", tax_id=""),
        bp("C-2", "Harbour Foods Limited", country="GB", tax_id=""),
    ]
    groups = [g for g in find_groups(records, STRATEGIES, key_field="partner_number")
              if g.is_duplicate]
    assert len(groups) == 1
    assert groups[0].match_basis == "name+country"


def test_same_name_in_different_countries_stays_separate():
    records = [
        bp("C-1", "Alpine Foods", country="CH", tax_id=""),
        bp("C-2", "Alpine Foods", country="AT", tax_id=""),
    ]
    assert not any(g.is_duplicate
                   for g in find_groups(records, STRATEGIES, key_field="partner_number"))


def test_a_record_joins_only_its_strongest_group():
    """Otherwise one record counts as a duplicate twice over."""
    records = [
        bp("C-1", "Frostline", tax_id="NL1"),
        bp("V-1", "Frostline", tax_id="NL1"),
        bp("C-2", "Frostline", tax_id=""),
    ]
    groups = find_groups(records, STRATEGIES, key_field="partner_number")
    assert sum(g.size for g in groups) == 3


def test_unmatchable_record_stands_alone():
    records = [bp("C-1", "", country="", tax_id="")]
    groups = find_groups(records, STRATEGIES, key_field="partner_number")
    assert len(groups) == 1
    assert groups[0].match_basis == "unmatchable"
    assert not groups[0].is_duplicate


def test_unmatchable_records_do_not_pool_into_one_group():
    records = [bp("C-1", "", country="", tax_id=""), bp("C-2", "", country="", tax_id="")]
    groups = find_groups(records, STRATEGIES, key_field="partner_number")
    assert len(groups) == 2


# --- the CVI business partner case -----------------------------------------

def test_customer_and_vendor_together_need_a_business_partner():
    records = [
        bp("C-1", "Sunrise Cold Chain Pvt Ltd", country="IN", tax_id="27AABCS1234A1Z5"),
        bp("V-1", "Sunrise Cold Chain Private Limited", record_type="VENDOR",
           country="IN", tax_id="27AABCS1234A1Z5"),
    ]
    group = [g for g in find_groups(records, STRATEGIES, key_field="partner_number")
             if g.is_duplicate][0]
    assert group.needs_business_partner
    assert group.roles() == ["CUSTOMER", "VENDOR"]


def test_two_customers_are_a_duplicate_but_not_a_business_partner_merge():
    records = [
        bp("C-1", "Harbour Foods Ltd", country="GB", tax_id="GB1"),
        bp("C-2", "Harbour Foods Limited", country="GB", tax_id="GB1"),
    ]
    group = [g for g in find_groups(records, STRATEGIES, key_field="partner_number")
             if g.is_duplicate][0]
    assert group.is_duplicate
    assert not group.needs_business_partner


# --- survivorship -----------------------------------------------------------

def test_higher_priority_source_wins_a_contested_field():
    records = [
        bp("C-1", "Frostline EU", tax_id="NL1", source="LEGACY_CRM"),
        bp("C-2", "Frostline Official", tax_id="NL1", source="SAP_ECC_EU"),
    ]
    group = find_groups(records, STRATEGIES, key_field="partner_number")[0]
    golden = survive(group, key_field="partner_number", source_priority=PRIORITY)
    assert golden.values["name"] == "Frostline Official"
    assert golden.provenance["name"] == "SAP_ECC_EU"


def test_a_field_only_the_lower_priority_source_holds_still_survives():
    """Taking the whole record from the winner would discard good data."""
    records = [
        bp("C-1", "Frostline", tax_id="NL1", source="LEGACY_CRM", email="a@b.example"),
        bp("C-2", "Frostline", tax_id="NL1", source="SAP_ECC_EU", email=""),
    ]
    group = find_groups(records, STRATEGIES, key_field="partner_number")[0]
    golden = survive(group, key_field="partner_number", source_priority=PRIORITY)
    assert golden.values["email"] == "a@b.example"
    assert golden.provenance["email"] == "LEGACY_CRM"


def test_an_unlisted_source_sorts_last_not_first():
    records = [
        bp("C-1", "From Nowhere", tax_id="NL1", source="MYSTERY_SYSTEM"),
        bp("C-2", "From SAP", tax_id="NL1", source="SAP_ECC_EU"),
    ]
    group = find_groups(records, STRATEGIES, key_field="partner_number")[0]
    golden = survive(group, key_field="partner_number", source_priority=PRIORITY)
    assert golden.values["name"] == "From SAP"


def test_golden_record_lists_every_key_it_merged():
    records = [
        bp("C-1", "Frostline", tax_id="NL1"),
        bp("V-1", "Frostline", record_type="VENDOR", tax_id="NL1"),
    ]
    group = find_groups(records, STRATEGIES, key_field="partner_number")[0]
    golden = survive(group, key_field="partner_number", source_priority=PRIORITY)
    assert golden.contributing_keys == ["C-1", "V-1"]


def test_every_surviving_field_carries_its_provenance():
    """A merged record without provenance cannot be audited."""
    records = [bp("C-1", "Frostline", tax_id="NL1", email="a@b.example")]
    group = find_groups(records, STRATEGIES, key_field="partner_number")[0]
    golden = survive(group, key_field="partner_number", source_priority=PRIORITY)
    assert set(golden.provenance) == set(golden.values)


# --- consolidate ------------------------------------------------------------

def test_consolidate_returns_one_golden_record_per_group():
    records = [
        bp("C-1", "Frostline", tax_id="NL1"),
        bp("V-1", "Frostline", record_type="VENDOR", tax_id="NL1"),
        bp("C-2", "Noordzee", tax_id="NL2"),
    ]
    golden, groups = consolidate(records, STRATEGIES,
                                 key_field="partner_number", source_priority=PRIORITY)
    assert len(golden) == len(groups) == 2


def test_consolidate_preserves_every_input_record_in_some_group():
    records = [bp(f"C-{i}", f"Company {i}", tax_id=f"NL{i}") for i in range(6)]
    _, groups = consolidate(records, STRATEGIES,
                            key_field="partner_number", source_priority=PRIORITY)
    assert sum(g.size for g in groups) == 6
