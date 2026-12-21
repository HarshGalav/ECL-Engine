"""Calendar helpers. Months are counted as integer "month indexes" (year*12 + month-1)."""

from __future__ import annotations

import calendar
from datetime import date


def month_index(d: date) -> int:
    """Integer month index of a date: 2026-12-xx -> 2026*12 + 11."""
    return d.year * 12 + d.month - 1


def month_end_from_index(idx: int) -> date:
    year, month0 = divmod(idx, 12)
    return date(year, month0 + 1, calendar.monthrange(year, month0 + 1)[1])


def month_end(d: date) -> date:
    return month_end_from_index(month_index(d))


def is_month_end(d: date) -> bool:
    return d == month_end(d)


def months_between(start: date, end: date) -> int:
    """Whole calendar months from ``start`` to ``end`` (end-month index minus start-month index)."""
    return month_index(end) - month_index(start)


def quarter_label(d: date) -> str:
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def quarter_label_from_index(idx: int) -> str:
    return quarter_label(month_end_from_index(idx))


def parse_quarter(label: str) -> tuple[int, int]:
    """'2026Q4' -> (2026, 4). Raises ValueError on bad input."""
    s = label.strip().upper()
    if len(s) != 6 or s[4] != "Q" or not s[:4].isdigit() or s[5] not in "1234":
        raise ValueError(f"quarter must look like '2026Q4', got {label!r}")
    return int(s[:4]), int(s[5])


def quarter_end(label: str) -> date:
    year, q = parse_quarter(label)
    return month_end_from_index(year * 12 + q * 3 - 1)
