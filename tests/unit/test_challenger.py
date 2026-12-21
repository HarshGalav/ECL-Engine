"""Benchmark models against hand-worked values, and their isolation from the booked ECL."""

from __future__ import annotations

import subprocess
import sys
from datetime import date

import numpy as np
import polars as pl
import pytest
from pydantic import ValidationError

from ecl.challenger.ccf import estimate_ccf
from ecl.challenger.scorecard import fit_scorecard
from ecl.challenger.vintage import vintage_curves
from ecl.config.models import PdConfig
from tests.helpers import loan_history, tape


def _with_default(rows: list[dict[str, object]]) -> pl.DataFrame:
    return tape(rows).with_columns(
        (pl.col("dpd") > 90).alias("is_default"), pl.lit("s").alias("segment")
    )


def test_booked_path_never_imports_challenger() -> None:
    code = (
        "import sys, ecl.engine, ecl.run, ecl.report.build, ecl.audit.verify;"
        "print([m for m in sys.modules if m.startswith(('ecl.challenger', 'sklearn', 'shap',"
        " 'ecl.llm.client', 'anthropic'))])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


@pytest.mark.parametrize("method", ["vintage", "scorecard", "external"])
def test_only_roll_rate_can_be_booked(method: str) -> None:
    with pytest.raises(ValidationError, match="roll_rate"):
        PdConfig(method=method)  # type: ignore[arg-type]


def test_vintage_hazard_by_hand() -> None:
    # Four loans sanctioned 31 Jan 2026, seen from month 0. One defaults at month 2, so
    # hazard(1) = 0/4, hazard(2) = 1/4, hazard(3) = 0/3 and the curve is 0, 0.25, 0.25.
    rows: list[dict[str, object]] = []
    for i, dpds in enumerate([[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 60, 95, 125]]):
        rows += loan_history(f"L{i}", date(2026, 4, 30), dpds, sanction_date=date(2026, 1, 31))
    c = vintage_curves(_with_default(rows), min_at_risk=3)
    assert c["mob"].to_list() == [1, 2, 3]
    assert c["at_risk"].to_list() == [4, 4, 3]
    assert c["cumulative_pd"].to_list() == pytest.approx([0.0, 0.25, 0.25])
    # with a higher minimum the curve stops where the evidence stops
    assert vintage_curves(_with_default(rows), min_at_risk=4)["mob"].to_list() == [1, 2]


def test_ccf_by_hand() -> None:
    # Limit 100. A: drawn 20 a year before default, 60 at default -> 40/80 = 0.5.
    # B: drawn 50 then 40 -> negative, limited to 0. C: fully drawn at reference -> left out.
    def line(name: str, start: float, end: float) -> list[dict[str, object]]:
        dpds = [0] * 12 + [95]
        bal = [start] * 12 + [end]
        return loan_history(
            name, date(2026, 12, 31), dpds, product="credit_line", limit=100.0,
            outstanding_principal=bal,
        )  # fmt: skip

    out = estimate_ccf(_with_default(line("A", 20, 60) + line("B", 50, 40) + line("C", 99, 100)))
    assert out["defaulted_lines"].to_list() == [2]
    assert out["ccf_mean"].to_list() == pytest.approx([0.25])
    assert estimate_ccf(_with_default(loan_history("T", date(2026, 12, 31), [0, 95]))).height == 0


def _sample(n: int = 4000) -> pl.DataFrame:
    rng = np.random.default_rng(1)
    score = rng.uniform(500, 900, n)
    p = 1 / (1 + np.exp((score - 600) / 40))
    base = {
        c: np.zeros(n)
        for c in (
            "dpd", "max_dpd_so_far", "bureau_drop", "months_on_book", "remaining_months",
            "balance_to_sanction", "loan_to_value",
        )
    }  # fmt: skip
    noise = rng.uniform(0.1, 0.2, n)
    return pl.DataFrame(
        {**base, "bureau_score_current": score, "interest_rate": noise, "product": ["a"] * n,
         "target": rng.uniform(size=n) < p}
    )  # fmt: skip


def test_scorecard_keeps_signal_and_drops_noise() -> None:
    df = _sample()
    card = fit_scorecard(df)
    assert set(card.params) == {"const", "bureau_score_current"}
    assert card.params["bureau_score_current"] == pytest.approx(-1.0, abs=0.05)  # one WoE variable
    pred = card.predict(df)
    assert pred.sum() == pytest.approx(df["target"].sum(), rel=1e-6)  # logistic property
    lo, hi = df["bureau_score_current"].arg_min(), df["bureau_score_current"].arg_max()
    assert lo is not None and hi is not None and pred[lo] > pred[hi]


def test_scorecard_handles_missing_and_new_values() -> None:
    card = fit_scorecard(_sample())
    odd = _sample(3).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("bureau_score_current"), pl.lit("new").alias("product")
    )
    assert np.isfinite(card.predict(odd)).all()
