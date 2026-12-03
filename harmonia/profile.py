"""Data profiling — what is actually in the legacy extract.

Profiling runs before any rule does. The point is to learn the shape of the
source before asserting anything about it: which fields are populated, which
could serve as a key, and which carry a small enough value set to need a value
map into the target system.
"""

from __future__ import annotations

import pandas as pd

from .model import FieldProfile

# A field whose distinct values number fewer than this, and which is not
# effectively unique per row, behaves like a code list rather than free text.
# Code lists are what need harmonising into the target's value set.
VALUE_SET_MAX_CARDINALITY = 40

# ...and a field that is nearly unique per row is an identifier or free text,
# never a code list, however few rows the extract happens to have.
VALUE_SET_MAX_DISTINCT_RATIO = 0.5


def _is_blank(value: object) -> bool:
    """Blank means absent for migration purposes.

    SAP extracts routinely render an empty field as an empty string, a string
    of spaces, or a literal marker; all of them load as nothing, so all of them
    profile as nothing. Treating " " as populated is how a field shows 100%
    complete in a profile and then fails at load.
    """
    if value is None:
        return True
    if isinstance(value, float) and pd.isna(value):
        return True
    text = str(value).strip()
    return text == "" or text.upper() in {"NULL", "N/A", "#N/A", "NAN", "NONE"}


def normalise(value: object) -> str:
    """Canonical string form of a cell: trimmed, blanks collapsed to ''."""
    if _is_blank(value):
        return ""
    return str(value).strip()


def profile_field(frame: pd.DataFrame, field_name: str, sample_size: int = 5) -> FieldProfile:
    """Profile one column of an extract."""
    if field_name not in frame.columns:
        raise KeyError(f"field {field_name!r} is not in the extract")

    values = [normalise(v) for v in frame[field_name].tolist()]
    populated = [v for v in values if v != ""]
    distinct = sorted(set(populated))

    return FieldProfile(
        field_name=field_name,
        total=len(values),
        populated=len(populated),
        distinct=len(distinct),
        blanks=len(values) - len(populated),
        samples=distinct[:sample_size],
    )


def profile_extract(frame: pd.DataFrame, sample_size: int = 5) -> dict[str, FieldProfile]:
    """Profile every column of an extract, keyed by field name."""
    return {
        name: profile_field(frame, name, sample_size=sample_size) for name in frame.columns
    }


def candidate_keys(profiles: dict[str, FieldProfile]) -> list[str]:
    """Fields that are fully populated and fully distinct."""
    return sorted(name for name, p in profiles.items() if p.is_candidate_key)


def value_set_fields(
    profiles: dict[str, FieldProfile],
    max_cardinality: int = VALUE_SET_MAX_CARDINALITY,
    max_distinct_ratio: float = VALUE_SET_MAX_DISTINCT_RATIO,
) -> list[str]:
    """Fields that behave like code lists and therefore need a value map.

    Both tests have to pass. Cardinality alone misfires on a small extract,
    where a unique material number has few enough distinct values to look like
    a code list; the ratio test rules that out.
    """
    found = []
    for name, p in profiles.items():
        if p.populated == 0 or p.distinct == 0:
            continue
        if p.distinct > max_cardinality:
            continue
        if p.distinct / p.populated > max_distinct_ratio:
            continue
        found.append(name)
    return sorted(found)


def profile_table(profiles: dict[str, FieldProfile]) -> list[dict[str, object]]:
    """Profile results as rows, ready for the Excel report."""
    rows = []
    for name in sorted(profiles):
        p = profiles[name]
        rows.append(
            {
                "Field": p.field_name,
                "Rows": p.total,
                "Populated": p.populated,
                "Blank": p.blanks,
                "Completeness %": round(p.completeness * 100, 1),
                "Distinct values": p.distinct,
                "Candidate key": "Yes" if p.is_candidate_key else "",
                "Sample values": ", ".join(p.samples),
            }
        )
    return rows
