"""Reports — the Excel workbook an MDM team actually works from.

The audience here is a data steward and a domain lead, not an engineer. They
work in Excel, they filter and sort, and they hand tabs to business owners. So
the defect register is a flat sheet with frozen headers and an autofilter, one
row per defect, and every sheet is readable without reference to the code that
produced it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="1F4E5F")
HEADER_FONT = Font(color="FFFFFF", bold=True)
BLOCKING_FILL = PatternFill("solid", fgColor="FCE4E4")

MAX_COLUMN_WIDTH = 60
MIN_COLUMN_WIDTH = 10


def _write_sheet(workbook: Workbook, title: str, rows: Sequence[dict[str, Any]]) -> None:
    """Write one sheet. An empty result still gets a sheet, with a note.

    A missing sheet is ambiguous — it could mean "no findings" or "this check
    never ran". Saying so explicitly costs one line and removes the doubt.
    """
    # Excel caps sheet names at 31 characters and rejects several punctuation
    # marks; truncating here beats an exception at save time.
    safe_title = title[:31]
    sheet = workbook.create_sheet(safe_title)

    if not rows:
        sheet["A1"] = f"No {title.lower()} found."
        sheet["A1"].font = Font(italic=True)
        return

    headers = list(rows[0].keys())
    sheet.append(headers)
    for cell in sheet[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center")

    for row in rows:
        sheet.append([row.get(h, "") for h in headers])

    # Highlight blocking rows so the eye lands on what stops the load.
    if "Severity" in headers:
        severity_index = headers.index("Severity") + 1
        for excel_row in range(2, len(rows) + 2):
            if str(sheet.cell(row=excel_row, column=severity_index).value).lower() == "blocking":
                for column in range(1, len(headers) + 1):
                    sheet.cell(row=excel_row, column=column).fill = BLOCKING_FILL

    for index, header in enumerate(headers, start=1):
        longest = max(
            [len(str(header))] + [len(str(r.get(header, ""))) for r in rows]
        )
        width = min(MAX_COLUMN_WIDTH, max(MIN_COLUMN_WIDTH, longest + 2))
        sheet.column_dimensions[get_column_letter(index)].width = width

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def write_workbook(path: str, sheets: dict[str, Sequence[dict[str, Any]]]) -> str:
    """Write the full migration-readiness workbook and return its path."""
    workbook = Workbook()
    # openpyxl opens with one blank sheet; drop it so the first real sheet
    # is what the user sees on open.
    workbook.remove(workbook.active)

    for title, rows in sheets.items():
        _write_sheet(workbook, title, list(rows))

    if not workbook.sheetnames:
        workbook.create_sheet("Empty")

    workbook.save(path)
    return path


def scorecard_rows(scorecard: dict[str, int], total_records: int) -> list[dict[str, Any]]:
    """Scorecard as rows: defects per dimension, and per 1,000 records.

    The rate matters more than the count when comparing domains of different
    sizes — 400 defects across 2,000 customers is a different conversation
    from 400 across 900,000 materials.
    """
    rows = []
    for dimension, count in scorecard.items():
        per_thousand = round(count / total_records * 1000, 1) if total_records else 0.0
        rows.append(
            {
                "Quality dimension": dimension,
                "Defects": count,
                "Defects per 1,000 records": per_thousand,
            }
        )
    return rows


def summary_rows(result: Any, unmapped_count: int, duplicate_groups: int) -> list[dict[str, Any]]:
    """One-glance summary of the gate outcome for the domain."""
    return [
        {"Measure": "Records in scope", "Value": result.total_records},
        {"Measure": "Load ready", "Value": result.load_ready},
        {"Measure": "Held at gate", "Value": result.held},
        {"Measure": "Gate pass rate %", "Value": round(result.pass_rate * 100, 1)},
        {"Measure": "Total defects", "Value": len(result.defects)},
        {"Measure": "Blocking defects", "Value": len(result.blocking_defects)},
        {"Measure": "Unmapped source values", "Value": unmapped_count},
        {"Measure": "Duplicate groups found", "Value": duplicate_groups},
    ]
