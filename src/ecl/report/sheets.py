"""Small helpers over openpyxl's write-only mode, shared by both workbooks."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from ecl.errors import EclError
from ecl.report.money import rupees
from ecl.report.ooxml import normalise

EXCEL_MAX_ROWS = 1_048_576
BOLD = Font(bold=True)
TITLE = Font(bold=True, size=14)
WARN = Font(bold=True, color="FFFFFF")
NOTE = Font(italic=True, color="666666")
HEAD_FILL = PatternFill("solid", fgColor="D9E1F2")
WARN_FILL = PatternFill("solid", fgColor="C00000")
INPUT_FILL = PatternFill("solid", fgColor="FFF2CC")
MONEY = "#,##0.00"
PCT = "0.00%"
PROB = "0.000000"


class Formula(str):
    """Marks text that is meant to be a formula. All other text is written as plain text,
    so a client value such as '=HYPERLINK(...)' can never execute."""

    __slots__ = ()


class Sheet:
    def __init__(self, wb: Workbook, title: str, widths: Sequence[float] = ()) -> None:
        self.ws = wb.create_sheet(title)
        self.row = 0
        for i, w in enumerate(widths, start=1):
            self.ws.column_dimensions[get_column_letter(i)].width = w

    def cell(
        self,
        value: Any,
        fmt: str | None = None,
        font: Font | None = None,
        fill: PatternFill | None = None,
    ) -> Any:
        c = WriteOnlyCell(self.ws, value=value)
        if isinstance(value, str) and not isinstance(value, Formula):
            c.data_type = "s"
        if fmt:
            c.number_format = fmt
        if font:
            c.font = font
        if fill:
            c.fill = fill
        return c

    def add(self, values: Iterable[Any]) -> int:
        """Append one row; returns its 1-based row number."""
        self.ws.append([self.cell(v) if isinstance(v, str) else v for v in values])
        self.row += 1
        if self.row > EXCEL_MAX_ROWS:
            raise EclError(
                f"Sheet '{self.ws.title}' exceeds Excel's {EXCEL_MAX_ROWS:,} rows. "
                "Use outputs/loans.parquet for the full loan list."
            )
        return self.row

    def title(self, text: str, note: str | None = None) -> None:
        self.add([self.cell(text, font=TITLE)])
        if note:
            self.add([self.cell(note, font=NOTE)])
        self.add([])

    def header(self, names: Sequence[str]) -> int:
        return self.add([self.cell(n, font=BOLD, fill=HEAD_FILL) for n in names])

    def frame(self, df: pl.DataFrame, formats: dict[str, str] | None = None) -> tuple[int, int]:
        """Write a frame with a header; ``*_paise`` columns become ``*_inr`` in rupees.

        Returns (first data row, last data row).
        """
        fmts = formats or {}
        self.header(
            [c.removesuffix("_paise") + "_inr" if c.endswith("_paise") else c for c in df.columns]
        )
        first = self.row + 1
        money = [c.endswith("_paise") for c in df.columns]
        fmt = [MONEY if m else fmts.get(c) for c, m in zip(df.columns, money, strict=True)]
        for r in df.iter_rows():
            self.add(self._value(v, m, f) for v, m, f in zip(r, money, fmt, strict=True))
        return first, self.row

    def _value(self, v: Any, is_paise: bool, fmt: str | None) -> Any:
        if v is None:
            return None
        if is_paise:
            return self.cell(rupees(v), MONEY)
        return self.cell(v, fmt) if fmt else v


def money_cell(sheet: Sheet, paise: int) -> Any:
    value: Decimal = rupees(paise)
    return sheet.cell(value, MONEY)


def banner(sheet: Sheet, unverified: list[str]) -> None:
    if unverified:
        text = (
            f"UNVERIFIED REGULATORY INPUTS: {len(unverified)} regulatory values have not been "
            "checked against the RBI text (list in sheet 'Regulatory inputs'). Not for filing."
        )
        sheet.add([sheet.cell(text, font=WARN, fill=WARN_FILL)])


def save(wb: Workbook, path: Path, as_of: date) -> None:
    wb.calculation.fullCalcOnLoad = True
    wb.save(path)
    normalise(path, as_of)
