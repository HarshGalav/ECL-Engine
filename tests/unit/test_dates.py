from __future__ import annotations

from datetime import date

import pytest

from ecl.dates import (
    is_month_end,
    month_end,
    month_end_from_index,
    month_index,
    months_between,
    parse_quarter,
    quarter_end,
    quarter_label,
)


def test_month_index_roundtrip() -> None:
    d = date(2024, 2, 29)
    assert month_end_from_index(month_index(d)) == d
    assert month_end(date(2026, 12, 3)) == date(2026, 12, 31)
    assert is_month_end(date(2026, 11, 30)) and not is_month_end(date(2026, 11, 29))
    assert months_between(date(2024, 1, 31), date(2026, 12, 31)) == 35


def test_quarters() -> None:
    assert quarter_label(date(2026, 12, 31)) == "2026Q4"
    assert quarter_end("2027q1") == date(2027, 3, 31)
    with pytest.raises(ValueError, match="2026Q4"):
        parse_quarter("2026-12")
