from __future__ import annotations

from pathlib import Path

import numpy as np
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ecl.compute.regulatory import (
    allocate_pro_rata,
    bank_floors,
    impairment_reserve,
    iracp_provision,
    overlays_frame,
)
from ecl.config import load_bank_floors_table, load_iracp_table
from ecl.config.models import ClientConfig


@pytest.fixture(scope="module")
def iracp(repo_root: Path):  # type: ignore[no-untyped-def]
    return load_iracp_table(repo_root / "configs/regulatory/iracp_nbfc.yaml")


@pytest.fixture(scope="module")
def floors(repo_root: Path):  # type: ignore[no-untyped-def]
    return load_bank_floors_table(repo_root / "configs/regulatory/rbi_bank_floors.yaml")


def _loans() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "loan_id": ["std", "sub", "d1", "d3", "loss", "wo"],
            "asset_classification": [
                "SMA-1",
                "Substandard",
                "Doubtful-1",
                "Doubtful-3",
                "Loss",
                "Loss",
            ],
            "outstanding_principal": [100_000.0] * 6,
            "collateral_value": [None, None, 50_000.0, 250_000.0, None, None],
            "collateral_type": ["none", "none", "vehicle", "vehicle", "none", "none"],
            "write_off_flag": [False] * 5 + [True],
        }
    )


def test_iracp_by_class(template_cfg: ClientConfig, iracp) -> None:  # type: ignore[no-untyped-def]
    out = dict(
        iracp_provision(_loans(), iracp, template_cfg).select("loan_id", "iracp_paise").iter_rows()
    )
    assert out["std"] == 40_000  # 0.40% of 1 lakh = 400 rupees
    assert out["sub"] == 1_000_000  # 10%
    # d1: realisable = 50k * (1 - 0.4 haircut) = 30k secured @20%, 70k unsecured @100%
    assert out["d1"] == (30_000 * 0.20 + 70_000) * 100
    assert out["d3"] == 100_000 * 0.50 * 100  # fully secured, >3y band
    assert out["loss"] == 10_000_000 and out["wo"] == 0


def test_impairment_reserve() -> None:
    loans = pl.DataFrame(
        {
            "iracp_class": ["Standard", "Doubtful"],
            "iracp_paise": [100, 900],
            "final_ecl_paise": [300, 500],
        }
    )
    by, reserve = impairment_reserve(loans, overlays_paise=50)
    assert reserve == 1000 - 850
    assert by.filter(pl.col("iracp_class") == "Doubtful")["shortfall_paise"].item() == 400
    _, none = impairment_reserve(loans.with_columns(pl.col("final_ecl_paise") * 10), 0)
    assert none == 0


@settings(max_examples=100, deadline=None)
@given(st.integers(0, 10**12), st.lists(st.integers(0, 10**9), min_size=1, max_size=30))
def test_allocation_sums_exactly(total: int, weights: list[int]) -> None:
    out = allocate_pro_rata(total, np.array(weights, np.int64))
    assert int(out.sum()) == total and (out >= 0).all()


def test_bank_floors(template_cfg: ClientConfig, floors) -> None:  # type: ignore[no-untyped-def]
    loans = pl.DataFrame(
        {
            "loan_id": ["a", "b", "c"],
            "stage": [1, 1, 3],
            "product": ["x", "x", "x"],
            "gross_carrying_amount_paise": [1_000_000, 3_000_000, 500_000],
            "model_ecl_paise": [1_000, 2_000, 99_999],
        }
    )
    table, topup = bank_floors(loans, floors, template_cfg)
    row = table.row(0, named=True)
    assert row["floor_paise"] == 16_000 and row["topup_paise"] == 13_000  # 0.40% of 40 lakh paise
    assert topup.tolist() == [3_250, 9_750, 0]


def test_overlays_frame(template_cfg: ClientConfig) -> None:
    ov = overlays_frame(template_cfg)
    assert ov["amount_paise"].to_list() == [250_000_000]
