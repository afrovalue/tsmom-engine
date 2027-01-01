"""Shared Excel styling for the reports the tools write (universe screen, implementation).

Each report is a Summary sheet of label/value pairs plus one filterable table, with problem
rows shaded: RED for a rejection or a failed fill, AMBER for a warning.
"""

from __future__ import annotations

import math

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

BOLD = Font(bold=True)
HEAD = PatternFill("solid", fgColor="E8ECF1")
RED = PatternFill("solid", fgColor="FBE3E3")
AMBER = PatternFill("solid", fgColor="FFF4D6")

USD = '"$"#,##0'
SIGNED_USD = '+"$"#,##0;-"$"#,##0;"$"0'
MULT = '+0.000"x";-0.000"x";0"x"'


def new(title: str) -> tuple[Workbook, object]:
    """Workbook whose first sheet is 'Summary' with a title in A1."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14)
    ws.column_dimensions["A"].width = 52
    ws.column_dimensions["B"].width = 18
    return wb, ws


def pairs(ws, rows: list[tuple], start: int = 3) -> int:
    """Write (label, value[, number_format]) rows; returns the next free row."""
    for i, row in enumerate(rows, start=start):
        ws.cell(i, 1, row[0])
        c = ws.cell(i, 2, row[1])
        if len(row) > 2 and row[2]:
            c.number_format = row[2]
    return start + len(rows)


def note(ws, row: int, heading: str, text: str, width_cols: int = 4, height: int = 60) -> int:
    """A bold heading and a wrapped paragraph merged across `width_cols` columns."""
    ws.cell(row, 1, heading).font = BOLD
    c = ws.cell(row + 1, 1, text)
    c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells(start_row=row + 1, start_column=1, end_row=row + 1, end_column=width_cols)
    ws.row_dimensions[row + 1].height = height
    return row + 3


def table(ws, records: list[dict], cols: list[tuple], fill=None, start: int = 1,
          freeze: bool = True) -> None:
    """cols: (header, key, width, number_format); width None leaves the column as is.
    `fill(record)` returns a row fill or None. With freeze, the header is frozen and filterable
    (use freeze=False for small tables placed under other content)."""
    for j, (h, _, w, _) in enumerate(cols, start=1):
        c = ws.cell(start, j, h)
        c.font, c.fill = BOLD, HEAD
        if w:
            ws.column_dimensions[get_column_letter(j)].width = w
    for i, rec in enumerate(records, start=start + 1):
        f = fill(rec) if fill else None
        for j, (_, key, _, fmt) in enumerate(cols, start=1):
            v = rec.get(key)
            if isinstance(v, float) and math.isnan(v):
                v = None
            c = ws.cell(i, j, v)
            if fmt:
                c.number_format = fmt
            if f:
                c.fill = f
    if not freeze:
        return
    ws.freeze_panes = ws.cell(start + 1, 2)
    ws.auto_filter.ref = f"A{start}:{get_column_letter(len(cols))}{start + len(records)}"
