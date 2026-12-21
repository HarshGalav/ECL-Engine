"""Build ``golden_ecl.xlsx``: 20 hand-built loans whose ECL is computed by Excel formulas.

Run once (``uv run python tests/golden/build_golden.py``), review the workbook, commit it.
This script writes *formulas only* for every calculated cell; it never imports engine code,
so the expected values are worked out apart from the engine (ADR 0008).

Sheets:
  Inputs   one row per loan (fixed parameters, typed in)
  Curves   cumulative PD by month for each curve and scenario (formulas from annual PDs)
  Calc     one row per loan-month: balance, EAD, prepayment survival, DF, LGD, marginal PD,
           expected loss per scenario
  Summary  per-loan 12-month / lifetime / Stage 3 ECL and the final ECL
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter as col

OUT = Path(__file__).with_name("golden_ecl.xlsx")
HORIZON = 60
SCENARIOS = (("base", 0.7), ("downside", 0.3))

# curve_id: (annual PD year 1, annual PD after year 1) for the base scenario.
# Downside multiplies both annual PDs by 1.5.
CURVES = {"C1": (0.01, 0.01), "C2": (0.03, 0.03), "C3": (0.08, 0.04), "C4": (0.0003, 0.0003)}

INPUT_COLS = [
    "loan_id",
    "description",
    "stage",
    "poci",
    "remaining_months",
    "outstanding",
    "accrued",
    "write_off",
    "rate_annual",
    "emi_given",
    "eir_annual",
    "prepay_annual",
    "lgd_type",
    "lgd_scalar",
    "cv_now",
    "cv_decline_annual",
    "haircut",
    "recovery_cost",
    "ttr_months",
    "limit",
    "ccf",
    "curve_id",
]
# Calculated input columns appended after the typed ones.
CALC_INPUT_COLS = [
    "r_m_contract",
    "emi",
    "r_m_eir",
    "p_m_prepay",
    "revolving",
    "ead_now",
    "lgd_now",
]

LOANS: list[dict[str, object]] = [
    dict(
        description="S1 amortising, collateral LGD, 48m",
        stage=1,
        remaining_months=48,
        outstanding=800000,
        rate_annual=0.12,
        emi_given=21067.03,
        eir_annual=0.1268,
        prepay_annual=0.08,
        lgd_type="collateral",
        cv_now=700000,
        cv_decline_annual=0.15,
        haircut=0.4,
        recovery_cost=0.05,
        ttr_months=9,
        curve_id="C2",
    ),
    dict(
        description="S1 short life (5m < 12m)",
        stage=1,
        remaining_months=5,
        outstanding=60000,
        rate_annual=0.18,
        eir_annual=0.1956,
        prepay_annual=0.08,
        lgd_type="scalar",
        lgd_scalar=0.75,
        curve_id="C2",
    ),
    dict(
        description="S2 unsecured, scalar LGD, 30m",
        stage=2,
        remaining_months=30,
        outstanding=250000,
        rate_annual=0.2,
        eir_annual=0.2194,
        prepay_annual=0.1,
        lgd_type="scalar",
        lgd_scalar=0.8,
        curve_id="C3",
    ),
    dict(
        description="S2 long life 60m",
        stage=2,
        remaining_months=60,
        outstanding=1200000,
        rate_annual=0.11,
        eir_annual=0.1157,
        prepay_annual=0.05,
        lgd_type="scalar",
        lgd_scalar=0.45,
        curve_id="C3",
    ),
    dict(
        description="S3 scalar LGD",
        stage=3,
        remaining_months=20,
        outstanding=150000,
        accrued=4500,
        rate_annual=0.2,
        eir_annual=0.2194,
        lgd_type="scalar",
        lgd_scalar=0.82,
        curve_id="C3",
    ),
    dict(
        description="S3 collateral fully covers (LGD 0)",
        stage=3,
        remaining_months=6,
        outstanding=90000,
        accrued=1000,
        rate_annual=0.12,
        eir_annual=0.1268,
        lgd_type="collateral",
        cv_now=200000,
        haircut=0.2,
        recovery_cost=0.02,
        ttr_months=3,
        curve_id="C1",
    ),
    dict(
        description="S3 collateral partial",
        stage=3,
        remaining_months=30,
        outstanding=600000,
        accrued=12000,
        rate_annual=0.13,
        eir_annual=0.138,
        lgd_type="collateral",
        cv_now=500000,
        cv_decline_annual=0.15,
        haircut=0.4,
        recovery_cost=0.05,
        ttr_months=9,
        curve_id="C2",
    ),
    dict(
        description="S1 bullet (interest-only EMI)",
        stage=1,
        remaining_months=9,
        outstanding=100000,
        rate_annual=0.12,
        emi_given=1000,
        eir_annual=0.1268,
        lgd_type="collateral",
        cv_now=130000,
        haircut=0.2,
        recovery_cost=0.02,
        ttr_months=3,
        curve_id="C1",
    ),
    dict(
        description="S2 bullet",
        stage=2,
        remaining_months=11,
        outstanding=200000,
        rate_annual=0.12,
        emi_given=2000,
        eir_annual=0.1268,
        lgd_type="collateral",
        cv_now=220000,
        haircut=0.2,
        recovery_cost=0.02,
        ttr_months=3,
        curve_id="C2",
    ),
    dict(
        description="S1 revolving line with CCF",
        stage=1,
        remaining_months=24,
        outstanding=300000,
        rate_annual=0.14,
        eir_annual=0.1493,
        lgd_type="scalar",
        lgd_scalar=0.6,
        limit=500000,
        ccf=0.5,
        curve_id="C2",
    ),
    dict(
        description="S2 revolving line",
        stage=2,
        remaining_months=18,
        outstanding=450000,
        rate_annual=0.14,
        eir_annual=0.1493,
        lgd_type="scalar",
        lgd_scalar=0.6,
        limit=500000,
        ccf=0.75,
        curve_id="C3",
    ),
    dict(
        description="S1 zero prepayment",
        stage=1,
        remaining_months=36,
        outstanding=500000,
        rate_annual=0.1,
        eir_annual=0.1047,
        prepay_annual=0.0,
        lgd_type="scalar",
        lgd_scalar=0.5,
        curve_id="C1",
    ),
    dict(
        description="S1 high prepayment 20%",
        stage=1,
        remaining_months=36,
        outstanding=500000,
        rate_annual=0.1,
        eir_annual=0.1047,
        prepay_annual=0.2,
        lgd_type="scalar",
        lgd_scalar=0.5,
        curve_id="C1",
    ),
    dict(
        description="S1 EMI missing (annuity derived)",
        stage=1,
        remaining_months=40,
        outstanding=350000,
        rate_annual=0.15,
        eir_annual=0.1608,
        prepay_annual=0.08,
        lgd_type="scalar",
        lgd_scalar=0.65,
        curve_id="C2",
    ),
    dict(
        description="POCI, stage 1 label, lifetime ECL at credit-adjusted EIR",
        stage=1,
        poci=True,
        remaining_months=24,
        outstanding=180000,
        rate_annual=0.16,
        eir_annual=0.25,
        lgd_type="scalar",
        lgd_scalar=0.7,
        curve_id="C3",
    ),
    dict(
        description="S1 with accrued interest",
        stage=1,
        remaining_months=30,
        outstanding=400000,
        accrued=3500,
        rate_annual=0.12,
        eir_annual=0.1268,
        prepay_annual=0.08,
        lgd_type="scalar",
        lgd_scalar=0.55,
        curve_id="C2",
    ),
    dict(
        description="S3 written off (exposure 0)",
        stage=3,
        remaining_months=10,
        outstanding=80000,
        write_off=80000,
        rate_annual=0.2,
        eir_annual=0.2194,
        lgd_type="scalar",
        lgd_scalar=0.82,
        curve_id="C3",
    ),
    dict(
        description="S1 one month left",
        stage=1,
        remaining_months=1,
        outstanding=20000,
        rate_annual=0.12,
        eir_annual=0.1268,
        lgd_type="scalar",
        lgd_scalar=0.5,
        curve_id="C2",
    ),
    dict(
        description="S2 collateral with depreciation",
        stage=2,
        remaining_months=42,
        outstanding=900000,
        rate_annual=0.115,
        eir_annual=0.1213,
        prepay_annual=0.06,
        lgd_type="collateral",
        cv_now=950000,
        cv_decline_annual=0.15,
        haircut=0.4,
        recovery_cost=0.05,
        ttr_months=9,
        curve_id="C3",
    ),
    dict(
        description="S1 tiny PD (0.03%), LGD 100%",
        stage=1,
        remaining_months=24,
        outstanding=300000,
        rate_annual=0.1,
        eir_annual=0.1047,
        lgd_type="scalar",
        lgd_scalar=1.0,
        curve_id="C4",
    ),
]
DEFAULTS: dict[str, object] = dict(
    poci=False,
    accrued=0,
    write_off=0,
    emi_given=None,
    prepay_annual=0.0,
    lgd_scalar=0.0,
    cv_now=0,
    cv_decline_annual=0.0,
    haircut=0.0,
    recovery_cost=0.0,
    ttr_months=0,
    limit=None,
    ccf=None,
)
BOLD = Font(bold=True)
INPUT_FILL = PatternFill("solid", fgColor="FFF2CC")


def _inputs(wb: Workbook) -> dict[str, int]:
    ws = wb.active
    ws.title = "Inputs"
    ws.append(INPUT_COLS + CALC_INPUT_COLS)
    for c in ws[1]:
        c.font = BOLD
    rows: dict[str, int] = {}
    idx = {name: col(i + 1) for i, name in enumerate(INPUT_COLS + CALC_INPUT_COLS)}
    for n, loan in enumerate(LOANS, start=1):
        r = n + 1
        lid = f"G{n:02d}"
        rows[lid] = r
        vals = {**DEFAULTS, **loan, "loan_id": lid}
        ws.append([vals[c] for c in INPUT_COLS])
        for c in range(1, len(INPUT_COLS) + 1):
            ws.cell(r, c).fill = INPUT_FILL
        i = {k: f"{v}{r}" for k, v in idx.items()}
        f = {
            "r_m_contract": f"={i['rate_annual']}/12",
            "emi": (
                f'=IF({i["emi_given"]}="",{i["outstanding"]}*{i["r_m_contract"]}/'
                f"(1-(1+{i['r_m_contract']})^(-{i['remaining_months']})),{i['emi_given']})"
            ),
            "r_m_eir": f"=(1+{i['eir_annual']})^(1/12)-1",
            "p_m_prepay": f"=1-(1-{i['prepay_annual']})^(1/12)",
            "revolving": f'=AND({i["limit"]}<>"",{i["ccf"]}<>"")',
            "ead_now": f"=MAX({i['outstanding']}+{i['accrued']}-{i['write_off']},0)",
            "lgd_now": (
                f'=IF({i["lgd_type"]}="collateral",IF({i["ead_now"]}>0,MAX({i["ead_now"]}-'
                f"{i['cv_now']}*(1-{i['haircut']})*(1-{i['recovery_cost']})*(1+{i['r_m_eir']})"
                f"^(-{i['ttr_months']}),0)/{i['ead_now']},0),{i['lgd_scalar']})"
            ),
        }
        for k, formula in f.items():
            ws[i[k]] = formula
    return rows


def _curves(wb: Workbook) -> dict[tuple[str, str], int]:
    ws = wb.create_sheet("Curves")
    ws.append(["curve_id", "scenario", "pd_annual_y1", "pd_annual_after", *range(HORIZON + 1)])
    for c in ws[1]:
        c.font = BOLD
    rows: dict[tuple[str, str], int] = {}
    r = 2
    for cid, (y1, after) in CURVES.items():
        for scen, _ in SCENARIOS:
            mult = 1.0 if scen == "base" else 1.5
            ws.append([cid, scen, y1 * mult, after * mult])
            ws.cell(r, 3).fill = INPUT_FILL
            ws.cell(r, 4).fill = INPUT_FILL
            for t in range(HORIZON + 1):
                cell = ws.cell(r, 5 + t)
                cell.value = (
                    f"=IF({t}<=12,1-(1-$C{r})^({t}/12),1-(1-$C{r})*(1-$D{r})^(({t}-12)/12))"
                )
            rows[(cid, scen)] = r
            r += 1
    return rows


CALC_COLS = ["loan_id", "t", "balance_start", "ead", "s_prepay", "df", "nrv", "lgd"] + [
    f"{k}_{s}" for s, _ in SCENARIOS for k in ("marg", "el")
]


def _calc(
    wb: Workbook, in_rows: dict[str, int], curve_rows: dict[tuple[str, str], int]
) -> dict[str, tuple[int, int]]:
    ws = wb.create_sheet("Calc")
    ws.append(CALC_COLS)
    for c in ws[1]:
        c.font = BOLD
    ci = {n: col(i + 1) for i, n in enumerate(CALC_COLS)}
    inc = {n: col(i + 1) for i, n in enumerate(INPUT_COLS + CALC_INPUT_COLS)}
    spans: dict[str, tuple[int, int]] = {}
    r = 2
    for n, loan in enumerate(LOANS, start=1):
        lid = f"G{n:02d}"
        ir = in_rows[lid]
        p = {k: f"Inputs!${v}${ir}" for k, v in inc.items()}
        first = r
        for t in range(1, int(loan["remaining_months"]) + 1):  # type: ignore[call-overload]
            c = {k: f"{v}{r}" for k, v in ci.items()}
            prev_bal = f"{ci['balance_start']}{r - 1}"
            ws[c["loan_id"]] = lid
            ws[c["t"]] = t
            ws[c["balance_start"]] = (
                f"={p['outstanding']}"
                if t == 1
                else f"=MAX({prev_bal}*(1+{p['r_m_contract']})-{p['emi']},0)"
            )
            ws[c["ead"]] = (
                f"=IF({p['revolving']},{p['outstanding']}+{p['ccf']}*MAX({p['limit']}-"
                f"{p['outstanding']},0),{c['balance_start']})+{p['accrued']}"
            )
            ws[c["s_prepay"]] = f"=(1-{p['p_m_prepay']})^({c['t']}-1)"
            ws[c["df"]] = f"=(1+{p['r_m_eir']})^(-{c['t']})"
            ws[c["nrv"]] = (
                f"={p['cv_now']}*(1-{p['cv_decline_annual']})^(({c['t']}-1)/12)*(1-{p['haircut']})"
                f"*(1-{p['recovery_cost']})*(1+{p['r_m_eir']})^(-{p['ttr_months']})"
            )
            ws[c["lgd"]] = (
                f'=IF({p["lgd_type"]}="collateral",IF({c["ead"]}>0,MAX({c["ead"]}-{c["nrv"]},0)'
                f"/{c['ead']},0),{p['lgd_scalar']})"
            )
            for s, _ in SCENARIOS:
                cr = curve_rows[(str(loan["curve_id"]), s)]
                ws[c[f"marg_{s}"]] = f"=Curves!{col(5 + t)}{cr}-Curves!{col(4 + t)}{cr}"
                ws[c[f"el_{s}"]] = (
                    f"={c[f'marg_{s}']}*{c['s_prepay']}*{c['lgd']}*{c['ead']}*{c['df']}"
                )
            r += 1
        spans[lid] = (first, r - 1)
    return spans


SUMMARY_COLS = (
    ["loan_id", "stage", "poci"]
    + [f"{k}_{s}" for s, _ in SCENARIOS for k in ("ecl12", "ecl_life")]
    + ["ecl12_weighted", "ecl_life_weighted", "ecl_stage3", "ecl_final"]
)


def _summary(wb: Workbook, in_rows: dict[str, int], spans: dict[str, tuple[int, int]]) -> None:
    ws = wb.create_sheet("Summary")
    ws.append(["scenario_weight", *[f"{s}={w}" for s, w in SCENARIOS]])
    weights = {}
    for j, (s, w) in enumerate(SCENARIOS):
        ws.cell(2, 2 + j, w).fill = INPUT_FILL
        ws.cell(2, 1, "weights")
        weights[s] = f"${col(2 + j)}$2"
    ws.append([])
    ws.append(SUMMARY_COLS)
    for c in ws[4]:
        c.font = BOLD
    sc = {n: col(i + 1) for i, n in enumerate(SUMMARY_COLS)}
    calc_cols = {n: col(i + 1) for i, n in enumerate(CALC_COLS)}
    inc = {n: col(i + 1) for i, n in enumerate(INPUT_COLS + CALC_INPUT_COLS)}
    for n, loan in enumerate(LOANS, start=1):
        r = 4 + n
        lid = f"G{n:02d}"
        ir = in_rows[lid]
        a, b = spans[lid]
        b12 = a + min(12, int(loan["remaining_months"])) - 1  # type: ignore[call-overload]
        c = {k: f"{v}{r}" for k, v in sc.items()}
        ws[c["loan_id"]] = lid
        ws[c["stage"]] = f"=Inputs!{inc['stage']}{ir}"
        ws[c["poci"]] = f"=Inputs!{inc['poci']}{ir}"
        for s, _ in SCENARIOS:
            el = calc_cols[f"el_{s}"]
            ws[c[f"ecl12_{s}"]] = f"=SUM(Calc!{el}{a}:{el}{b12})"
            ws[c[f"ecl_life_{s}"]] = f"=SUM(Calc!{el}{a}:{el}{b})"
        ws[c["ecl12_weighted"]] = "=" + "+".join(
            f"{weights[s]}*{c[f'ecl12_{s}']}" for s, _ in SCENARIOS
        )
        ws[c["ecl_life_weighted"]] = "=" + "+".join(
            f"{weights[s]}*{c[f'ecl_life_{s}']}" for s, _ in SCENARIOS
        )
        ws[c["ecl_stage3"]] = f"=Inputs!{inc['ead_now']}{ir}*Inputs!{inc['lgd_now']}{ir}"
        ws[c["ecl_final"]] = (
            f"=IF({c['stage']}=3,{c['ecl_stage3']},IF(OR({c['stage']}=2,{c['poci']}),"
            f"{c['ecl_life_weighted']},{c['ecl12_weighted']}))"
        )


def build(path: Path = OUT) -> Path:
    wb = Workbook()
    in_rows = _inputs(wb)
    curve_rows = _curves(wb)
    spans = _calc(wb, in_rows, curve_rows)
    _summary(wb, in_rows, spans)
    pinned = dt.datetime(2026, 12, 31)
    wb.properties.created = pinned
    wb.properties.modified = pinned
    wb.properties.creator = "ecl-engine golden builder"
    wb.save(path)
    return path


if __name__ == "__main__":
    print(build())
