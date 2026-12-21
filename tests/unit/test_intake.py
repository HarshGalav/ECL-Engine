from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from ecl.errors import DataContractError
from ecl.intake.pii import looks_like_pii, pii_decisions
from ecl.intake.readers import find_input, read_table
from ecl.intake.schema import LOAN_TAPE, RECOVERIES, conform


@pytest.mark.parametrize(
    "col",
    [
        "Customer Name",
        "custName",
        "MOBILE_NO",
        "Phone",
        "e-mail",
        "EmailID",
        "PAN",
        "pan_no",
        "Aadhar Number",
        "AADHAAR",
        "DOB",
        "date_of_birth",
        "Address Line 1",
        "contact",
    ],
)
def test_pii_detected(col: str) -> None:
    assert looks_like_pii(col)


@pytest.mark.parametrize(
    "col", ["Company", "span_days", "product", "branch", "dpd", "POS", "Loan No"]
)
def test_not_pii(col: str) -> None:
    assert looks_like_pii(col) is None


def test_pii_decisions_respect_allow_and_canonical() -> None:
    d = {
        x.column: x
        for x in pii_decisions(["borrower_id", "Customer Name", "Branch Name"], ["branch name"])
    }
    assert not d["borrower_id"].dropped
    assert d["Customer Name"].dropped
    assert not d["Branch Name"].dropped and "allowed" in d["Branch Name"].reason


def test_conform_casts_text_and_fills_defaults() -> None:
    raw = pl.DataFrame(
        {
            "loan_id": ["L1"],
            "default_date": ["2025-01-31"],
            "cashflow_date": ["2025-03-15"],
            "amount": ["1000.5"],
            "source": ["borrower"],
        }
    )
    out = conform(raw, RECOVERIES, "rec")
    assert out.schema["default_date"] == pl.Date
    assert out["amount"][0] == 1000.5
    assert out["collection_cost"][0] == 0.0


def test_conform_reports_missing_and_bad_values() -> None:
    with pytest.raises(DataContractError, match="required column"):
        conform(pl.DataFrame({"loan_id": ["L1"]}), RECOVERIES, "rec")
    raw = pl.DataFrame(
        {
            "loan_id": ["L1"],
            "default_date": ["not a date"],
            "cashflow_date": ["2025-03-15"],
            "amount": ["x"],
            "source": ["borrower"],
        }
    )
    with pytest.raises(DataContractError, match=r"default_date.*\n.*amount"):
        conform(raw, RECOVERIES, "rec")


def test_conform_bool_strings() -> None:
    raw = {c: ["1"] for c, f in LOAN_TAPE.items() if f.required}
    raw.update(
        snapshot_date=["2026-12-31"],
        sanction_date=["2024-01-31"],
        maturity_date=["2028-01-31"],
        secured_flag=["Yes"],
        loan_id=["L1"],
        borrower_id=["B1"],
        product=["vehicle"],
        asset_classification=["Standard"],
        dpd=["0"],
    )
    out = conform(pl.DataFrame(raw), LOAN_TAPE, "tape")
    assert out["secured_flag"][0] is True
    assert out["snapshot_date"][0] == date(2026, 12, 31)
    assert out["write_off_flag"][0] is False


def test_readers(tmp_path: Path) -> None:
    df = pl.DataFrame({"a": [1, 2]})
    df.write_csv(tmp_path / "loan_tape.csv")
    p = find_input(tmp_path, "loan_tape")
    assert read_table(p)["a"].to_list() == ["1", "2"]  # text until conformed
    with pytest.raises(DataContractError, match="not found"):
        find_input(tmp_path, "recoveries")
    (tmp_path / "x.txt").write_text("hi")
    with pytest.raises(DataContractError, match="Unsupported"):
        read_table(tmp_path / "x.txt")
