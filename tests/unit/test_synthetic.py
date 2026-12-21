"""Synthetic generator: determinism and internal consistency."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

from ecl.audit.hashing import hash_tree
from ecl.dates import month_index
from ecl.synthetic import SynthParams, generate
from ecl.synthetic.generator import dpd_from_arrears, scheduled_balance

SMALL = SynthParams(n_loans=1500, months=18, seed=7)


def test_same_seed_gives_identical_files(tmp_path: Path) -> None:
    generate(SMALL, tmp_path / "a")
    generate(SMALL, tmp_path / "b")
    assert hash_tree(tmp_path / "a") == hash_tree(tmp_path / "b")


def test_different_seed_differs(tmp_path: Path) -> None:
    generate(SMALL, tmp_path / "a")
    generate(SynthParams(n_loans=1500, months=18, seed=8), tmp_path / "b")
    assert hash_tree(tmp_path / "a") != hash_tree(tmp_path / "b")


def test_tape_is_consistent(tmp_path: Path) -> None:
    paths = generate(SMALL, tmp_path)
    tape = pl.read_parquet(paths["loan_tape"])
    assert tape.select(pl.struct("loan_id", "snapshot_date").is_unique().all()).item()
    assert tape["snapshot_date"].n_unique() == 18
    assert (tape["outstanding_principal"] >= 0).all()
    assert (tape["maturity_date"] > tape["sanction_date"]).all()
    # classification consistent with DPD
    sma = tape.filter(pl.col("asset_classification") == "SMA-1")
    assert sma["dpd"].is_between(31, 60).all()
    npa = tape.filter(pl.col("dpd") > 90)
    assert (npa["asset_classification"] != "Standard").all()
    assert set(tape["product"].unique()) == {"vehicle", "personal", "gold"}
    assert tape.filter(pl.col("dpd") > 90).height > 0  # there are defaults
    rec = pl.read_csv(paths["recoveries"], try_parse_dates=True)
    assert (rec["cashflow_date"] > rec["default_date"]).all()
    assert rec["cashflow_date"].max() <= tape["snapshot_date"].max()  # type: ignore[operator]
    scen = pl.read_csv(paths["macro_scenarios"])
    w = scen.group_by("scenario").agg(pl.col("weight").first())["weight"].sum()
    assert abs(w - 1.0) < 1e-12


def test_scheduled_balance_annuity_reaches_zero() -> None:
    p = np.array([100_000.0])
    r = np.array([0.01])
    n = np.array([12])
    emi = p * r / (1 - (1 + r) ** -n)
    bal = scheduled_balance(p, r, emi, np.array([12]), np.array([False]), n)
    assert abs(bal[0]) < 1e-6
    half = scheduled_balance(p, r, emi, np.array([6]), np.array([False]), n)
    assert 0 < half[0] < p[0]


def test_dpd_bands() -> None:
    m = np.array([0, 1, 2, 3, 4])
    due = np.full(5, 10)
    dpd = dpd_from_arrears(m, month_index(date(2026, 12, 31)), due)
    assert dpd[0] == 0
    assert 1 <= dpd[1] <= 30 and 31 <= dpd[2] <= 60 and 61 <= dpd[3] <= 90 and dpd[4] > 90
