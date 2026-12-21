"""Presentation of money and ratios. Rounding happens only here (hard constraint 8)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

PAISE_PER_RUPEE = Decimal(100)
RUPEES_PER_CRORE = Decimal(10_000_000)


def rupees(paise: int) -> Decimal:
    """Integer paise -> exact rupees with two decimals."""
    return (Decimal(int(paise)) / PAISE_PER_RUPEE).quantize(Decimal("0.01"))


def _group_indian(digits: str) -> str:
    """'12345678' -> '1,23,45,678'."""
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while head:
        parts.append(head[-2:])
        head = head[:-2]
    return ",".join([*reversed(parts), tail])


def _fmt(x: Decimal, places: int) -> str:
    q = x.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
    sign = "-" if q < 0 else ""
    whole, _, frac = f"{abs(q):f}".partition(".")
    return sign + _group_indian(whole) + (f".{frac}" if frac else "")


def inr(paise: int) -> str:
    """Rupees with Indian digit grouping: 'INR 1,23,45,678.90'."""
    return "INR " + _fmt(rupees(paise), 2)


def crore(paise: int) -> str:
    """Rupees crore to two decimals: 'INR 23.04 Cr'."""
    return f"INR {_fmt(Decimal(int(paise)) / PAISE_PER_RUPEE / RUPEES_PER_CRORE, 2)} Cr"


def signed_crore(paise: int) -> str:
    text = crore(paise)
    return text.replace("INR ", "INR +", 1) if paise > 0 else text


def pct(x: float | None, places: int = 2) -> str:
    """Ratio -> percentage text; None -> 'n/a'."""
    if x is None:
        return "n/a"
    return f"{_fmt(Decimal(repr(float(x))) * 100, places)}%"


def ratio(num: int, den: int) -> float:
    return num / den if den else 0.0
