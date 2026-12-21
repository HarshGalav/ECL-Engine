"""Helpers to build small canonical loan tapes for tests."""

from __future__ import annotations

from datetime import date
from typing import Any

import polars as pl

from ecl.dates import month_end_from_index, month_index
from ecl.intake.schema import LOAN_TAPE, conform

BASE: dict[str, Any] = {
    "borrower_id": "B1",
    "product": "vehicle",
    "secured_flag": True,
    "collateral_type": "vehicle",
    "sanction_date": date(2023, 1, 31),
    "maturity_date": date(2028, 1, 31),
    "sanctioned_amount": 500_000.0,
    "outstanding_principal": 300_000.0,
    "accrued_interest": 0.0,
    "interest_rate": 0.12,
    "eir": 0.1268,
    "emi": 11_000.0,
    "dpd": 0,
    "asset_classification": "Standard",
    "restructured_flag": False,
    "poci_flag": False,
    "write_off_flag": False,
    "write_off_amount": 0.0,
    "collateral_value": 350_000.0,
    "bureau_score_origination": 750,
    "bureau_score_current": 750,
    "watchlist_flag": False,
}


def classify(dpd: int) -> str:
    if dpd > 90:
        return "Substandard"
    if dpd > 60:
        return "SMA-2"
    if dpd > 30:
        return "SMA-1"
    return "SMA-0" if dpd > 0 else "Standard"


def loan_history(loan_id: str, end: date, dpds: list[int], **over: Any) -> list[dict[str, Any]]:
    """Rows for one loan, one per month-end, the last at ``end``; DPD per month as given."""
    e = month_index(end)
    rows = []
    for i, d in enumerate(dpds):
        snap = month_end_from_index(e - len(dpds) + 1 + i)
        row = {
            **BASE,
            "loan_id": loan_id,
            "snapshot_date": snap,
            "dpd": d,
            "asset_classification": classify(d),
        }
        row.update({k: (v[i] if isinstance(v, list) else v) for k, v in over.items()})
        rows.append(row)
    return rows


def tape(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return conform(pl.DataFrame(rows, infer_schema_length=None), LOAN_TAPE, "test")
