"""Golden test: engine ECL must match the hand-built Excel workbook to ₹1 per loan.

Expected values come from evaluating the workbook's own formulas (``formulas`` package),
never from engine code (ADR 0008). The engine receives the same fixed inputs: PD curves,
LGD parameters, EIR and schedules from the ``Inputs`` and ``Curves`` sheets.
"""

from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from openpyxl import load_workbook

from ecl.compute.ecl import LGD_COLLATERAL, LGD_SCALAR, LoanArrays, compute_ecl, final_ecl

WB = Path(__file__).with_name("golden_ecl.xlsx")
TOLERANCE_INR = 1.0
HORIZON = 60


@pytest.fixture(scope="module")
def solved() -> dict[str, Any]:
    formulas = pytest.importorskip("formulas")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = formulas.ExcelModel().loads(str(WB)).finish()
        sol = model.calculate()
    return {k.split("]")[1]: v.value for k, v in sol.items() if "]" in k}


def _cell(sol: dict[str, Any], sheet: str, ref: str) -> Any:
    v = sol[f"{sheet.upper()}'!{ref}"]
    return v[0][0] if hasattr(v, "shape") else v


def _inputs() -> tuple[list[str], list[dict[str, Any]]]:
    ws = load_workbook(WB, data_only=False)["Inputs"]
    header = [c.value for c in ws[1]]
    rows = [dict(zip(header, (c.value for c in r), strict=True)) for r in ws.iter_rows(min_row=2)]
    return header, rows


def _f(x: Any, default: float = 0.0) -> float:
    return default if x is None or x == "" else float(x)


def test_engine_matches_golden_workbook(solved: dict[str, Any]) -> None:
    from openpyxl.utils import get_column_letter as col

    _, rows = _inputs()
    curve_ids = sorted({r["curve_id"] for r in rows})
    ws_curves = load_workbook(WB)["Curves"]
    scen_names = ["base", "downside"]
    cum = np.zeros((2, len(curve_ids), 1, HORIZON + 1))
    for r in range(2, ws_curves.max_row + 1):
        cid, scen = ws_curves.cell(r, 1).value, ws_curves.cell(r, 2).value
        for t in range(HORIZON + 1):
            cum[scen_names.index(scen), curve_ids.index(cid), 0, t] = float(
                _cell(solved, "Curves", f"{col(5 + t)}{r}")
            )
    weights = np.array(
        [float(_cell(solved, "Summary", "B2")), float(_cell(solved, "Summary", "C2"))]
    )
    n = len(rows)
    arr = lambda key, d=0.0: np.array([_f(r[key], d) for r in rows])  # noqa: E731
    revolving = np.array(
        [
            _f(r["outstanding"]) + _f(r["ccf"]) * max(_f(r["limit"]) - _f(r["outstanding"]), 0.0)
            if r["limit"] not in (None, "")
            else np.nan
            for r in rows
        ]
    )
    eir = arr("eir_annual")
    a = LoanArrays(
        segment_idx=np.array([curve_ids.index(r["curve_id"]) for r in rows], np.int64),
        bucket=np.zeros(n, np.int64),
        stage=arr("stage").astype(np.int64),
        poci=np.array([bool(r["poci"]) for r in rows]),
        remaining=arr("remaining_months").astype(np.int64),
        outstanding=arr("outstanding"),
        accrued=arr("accrued"),
        write_off_amount=arr("write_off"),
        rate_m_contract=arr("rate_annual") / 12.0,
        emi=arr("emi_given", np.nan),
        eir_annual=eir,
        lgd_discount_annual=eir,
        prepay_annual=arr("prepay_annual"),
        revolving_ead=revolving,
        lgd_method=np.array(
            [LGD_COLLATERAL if r["lgd_type"] == "collateral" else LGD_SCALAR for r in rows]
        ),
        lgd_scalar=arr("lgd_scalar"),
        cv_now=arr("cv_now"),
        cv_decline_annual=arr("cv_decline_annual"),
        haircut=arr("haircut"),
        recovery_cost_pct=arr("recovery_cost"),
        ttr_months=arr("ttr_months"),
    )
    res = compute_ecl(a, cum, HORIZON)
    engine = final_ecl(res, a, weights)
    expected = np.array([float(_cell(solved, "Summary", f"K{5 + i}")) for i in range(n)])
    diffs = np.abs(engine - expected)
    report = "\n".join(
        f"{rows[i]['loan_id']} {rows[i]['description']}: engine {engine[i]:.4f} "
        f"excel {expected[i]:.4f} diff {diffs[i]:.6f}"
        for i in range(n)
    )
    print(report)
    assert (diffs <= TOLERANCE_INR).all(), report
    # Sanity: the workbook is not trivially zero and covers every stage.
    assert expected.sum() > 1000
    assert {1, 2, 3} <= set(a.stage.tolist())
