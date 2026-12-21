"""``ecl_workings.xlsx``: every table behind the reported number, plus a formula trace."""

from __future__ import annotations

from pathlib import Path

import polars as pl
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from ecl.report.data import ReportData
from ecl.report.money import ratio
from ecl.report.sheets import BOLD, MONEY, PCT, PROB, Formula, Sheet, banner, money_cell, save
from ecl.report.trace import TraceLayout, write_trace
from ecl.staging.default import bucket_labels

RATE_COLUMNS = (
    "coverage",
    "change_pct",
    "floor_rate",
    "lgd_scalar",
    "probability",
    "predicted_pd",
    "observed_dr",
    "default_rate_12m",
)
RATES = dict.fromkeys(RATE_COLUMNS, PCT)


def write_workings(d: ReportData, path: Path) -> None:
    wb = Workbook(write_only=True)
    loans = d.loans.drop("borrower_id")
    _summary(wb, d, loans)
    max_remaining = int(d.loans["remaining_months"].max() or 1)  # type: ignore[arg-type]
    horizon = int(d.curves["month"].max())  # type: ignore[arg-type]
    curve_rows = int(d.curves.select("scenario", "segment", "bucket").unique().height)
    layout = TraceLayout(
        loans_columns=loans.columns,
        n_loans=loans.height,
        scenarios=d.scenarios,
        curve_rows=curve_rows,
        curve_months=horizon,
        max_bucket=int(d.curves["bucket"].max()),  # type: ignore[arg-type]
        trace_months=max(min(max_remaining, horizon), 12),
        max_horizon="Parameters!$B$2",
        include_accrued="Parameters!$B$3",
        lgd_floor="Parameters!$B$4",
        first_loan_id=str(loans["loan_id"][0]),
    )
    write_trace(wb, layout)
    _staging(wb, d)
    _transfers(wb, d)
    _pd_curves(wb, d)
    _lgd(wb, d)
    _ead(wb, d)
    _scenarios(wb, d)
    _floors(wb, d)
    _overlays(wb, d)
    _movement(wb, d)
    _simple(
        wb,
        d,
        "Sensitivity",
        "sensitivity.csv",
        "Model ECL recomputed with one input changed (before floors and overlays)",
    )
    _simple(wb, d, "Exceptions", "exceptions.csv", "Data-quality exceptions raised at intake")
    _validation(wb, d)
    _regulatory_inputs(wb, d)
    _parameters(wb, d, horizon)
    s = Sheet(wb, "Loans", [16] * loans.width)
    s.ws.freeze_panes = "B2"
    s.frame(loans, {"pd_12m": PROB, "pd_lifetime": PROB, "lgd_t1": PROB})
    save(wb, path, d.cfg.client.reporting_date)


def _summary(wb: Workbook, d: ReportData, loans: pl.DataFrame) -> None:
    s = Sheet(wb, "Summary", [44, 14, 22, 22, 22, 22, 14, 18])
    banner(s, d.unverified)
    s.title(
        f"{d.cfg.client.name}: expected credit loss at {d.cfg.client.reporting_date}",
        f"{d.framework_label}. Run {d.manifest.run_id}. Amounts in INR. The stage table is "
        "live SUMIFS over the Loans sheet; 'Check' compares it with the engine output.",
    )

    def ref(col: str) -> str:
        c = get_column_letter(loans.columns.index(col) + 1)
        return f"Loans!${c}$2:${c}${loans.height + 1}"

    s.header(
        [
            "Stage",
            "Loans",
            "Gross carrying amount",
            "Model ECL",
            "Floor top-up",
            "Final ECL (before overlays)",
            "Coverage",
            "Check (0 = agrees)",
        ]
    )
    by_stage = d.csv("summary_by_stage.csv")
    assert by_stage is not None  # always written by the run
    first = s.row + 1
    money = (
        "gross_carrying_amount_paise",
        "model_ecl_paise",
        "floor_topup_paise",
        "final_ecl_paise",
    )
    for r in by_stage.iter_rows(named=True):
        n = s.row + 1
        sums = [Formula(f"=SUMIFS({ref(c)},{ref('stage')},$A{n})") for c in money]
        s.add(
            [
                r["stage"],
                Formula(f"=COUNTIFS({ref('stage')},$A{n})"),
                *[s.cell(f, MONEY) for f in sums],
                s.cell(Formula(f"=IF(C{n}=0,0,F{n}/C{n})"), PCT),
                s.cell(Formula(f"=ROUND(F{n}-{r['final_ecl_paise'] / 100:.2f},2)"), MONEY),
            ]
        )
    n = s.row + 1
    s.add(
        [
            s.cell("Total before overlays", font=BOLD),
            *[
                s.cell(
                    Formula(f"=SUM({c}{first}:{c}{n - 1})"), "#,##0" if c == "B" else MONEY, BOLD
                )
                for c in "BCDEF"
            ],
            s.cell(Formula(f"=IF(C{n}=0,0,F{n}/C{n})"), PCT, BOLD),
        ]
    )
    s.add([])
    s.add([s.cell("Reported position", font=BOLD)])
    t = d.totals
    for label, key in (
        ("Model ECL", "model_ecl_paise"),
        ("Prudential floor top-up", "floor_topup_paise"),
        ("Management overlays", "overlays_paise"),
        ("Final ECL", "final_ecl_paise"),
        ("IRACP provision (comparison)", "iracp_paise"),
        ("Impairment reserve required", "impairment_reserve_paise"),
    ):
        if key in t:
            s.add([label, None, money_cell(s, t[key])])
    cov = ratio(t["final_ecl_paise"], t["gross_carrying_amount_paise"])
    s.add(["Coverage (final ECL / gross carrying amount)", None, s.cell(cov, PCT)])
    s.add([])
    seg = d.csv("summary_by_segment_stage.csv")
    assert seg is not None
    s.add([s.cell("By segment and stage", font=BOLD)])
    s.frame(seg, RATES)


def _staging(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Staging", [40, 14, 24, 24])
    s.title(
        "Why each loan is in its stage",
        "A loan can have several triggers; it is counted once per trigger.",
    )
    trig = (
        d.loans.select(
            "stage",
            pl.col("triggers").str.split(";"),
            "gross_carrying_amount_paise",
            "final_ecl_paise",
        )
        .explode("triggers")
        .with_columns(pl.col("triggers").fill_null("").replace("", "(none)"))
        .group_by("triggers", "stage")
        .agg(
            pl.len().alias("loans"),
            pl.col("gross_carrying_amount_paise").sum(),
            pl.col("final_ecl_paise").sum(),
        )
        .sort("stage", "triggers")
    )
    s.frame(trig)
    c = d.cfg
    s.add([])
    s.add([s.cell("Rules applied", font=BOLD)])
    dd, st = c.default_definition, c.staging
    s.add(
        [
            "Default",
            f"DPD {dd.comparison} {dd.dpd_threshold}, NPA class, restructured-impaired, "
            "written off (per config)",
        ]
    )
    s.add(["Stage 2 DPD backstop", f"DPD {st.stage2_comparison} {st.stage2_dpd_threshold}"])
    s.add(
        [
            "Cure probation (months)",
            f"Stage 2 to 1: {st.cure_probation_months.stage2_to_1}; "
            f"Stage 3 to 2: {st.cure_probation_months.stage3_to_2}",
        ]
    )


def _simple(wb: Workbook, d: ReportData, title: str, name: str, note: str) -> None:
    s = Sheet(wb, title, [30, 46, 22, 22, 22, 18])
    s.title(title, note)
    df = d.csv(name)
    if df is None or df.height == 0:
        s.add(["Nothing to report"])
    else:
        s.frame(df, RATES)


def _transfers(wb: Workbook, d: ReportData) -> None:
    _simple(
        wb,
        d,
        "Transfers",
        "stage_transfers.csv",
        "Stage three months earlier vs stage at the reporting date (current model)",
    )


def _pd_curves(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "PD curves", [44, 14, 24, 12])
    s.ws.freeze_panes = "E2"
    labels = bucket_labels(d.cfg.pd)
    cur = d.curves.sort("scenario", "segment", "bucket", "month")
    h = int(cur["month"].max())  # type: ignore[arg-type]
    s.header(
        [
            "key (scenario|segment|bucket)",
            "scenario",
            "segment",
            "DPD bucket",
            *[f"Cumulative PD month {m}" if m == 0 else str(m) for m in range(h + 1)],
        ]
    )
    keys = cur.filter(pl.col("month") == 0).select("scenario", "segment", "bucket").rows()
    vals = cur["cumulative_pd"].to_numpy().reshape(len(keys), h + 1)
    for (sc, seg, b), row in zip(keys, vals, strict=True):
        s.add([f"{sc}|{seg}|{b}", sc, seg, labels[b], *[float(x) for x in row]])
    m = Sheet(wb, "Roll rates", [28, 14, 14, 12, 14, 12])
    m.title(
        "Monthly DPD transition matrices",
        "Estimated per modelling segment; pooled rows use the whole portfolio (thin data)",
    )
    df = d.csv("transition_matrices.csv")
    assert df is not None
    m.frame(df, RATES)


def _lgd(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "LGD", [30, 16, 14, 20, 44, 18, 18, 18])
    s.title(
        "LGD by segment",
        "Fixed LGD applies to workout/backstop; collateral LGD is computed "
        "per loan and month from the parameters below",
    )
    seg = d.csv("lgd_segments.csv")
    assert seg is not None
    s.frame(seg, RATES)
    lc = d.cfg.lgd
    s.add([])
    s.header(
        [
            "Collateral type",
            "Haircut",
            "Recovery cost",
            "Months to recovery",
            "Annual value decline",
        ]
    )
    for k in sorted(lc.collateral_haircuts):
        s.add(
            [
                k,
                s.cell(lc.collateral_haircuts[k], PCT),
                s.cell(lc.recovery_cost_pct.get(k, 0.0), PCT),
                lc.time_to_recovery_months.get(k),
                s.cell(lc.collateral_value_decline_annual.get(k, 0.0), PCT),
            ]
        )
    wk = d.csv("workout_lgd_loans.csv")
    if wk is not None and wk.height:
        s.add([])
        s.add([s.cell("Completed workouts used", font=BOLD)])
        s.frame(wk)


def _ead(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "EAD", [30, 12, 22, 22, 22, 18, 18])
    s.title(
        "Exposure by segment and stage",
        "EAD month 1 = principal + accrued interest (undrawn x CCF for revolving lines); "
        "later months follow the amortisation schedule (see Trace)",
    )
    df = (
        d.loans.group_by("segment_rule", "stage")
        .agg(
            pl.len().alias("loans"),
            pl.col("gross_carrying_amount_paise").sum(),
            (pl.col("ead_t1") * 100).round(0).cast(pl.Int64).sum().alias("ead_month1_paise"),
            pl.col("prepay_annual").first().alias("prepayment_rate_annual"),
            pl.col("remaining_months").mean().alias("mean_remaining_months"),
        )
        .sort("segment_rule", "stage")
    )
    s.frame(df, {"prepayment_rate_annual": PCT, "mean_remaining_months": "0.0"})


def _scenarios(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Scenarios", [30, 16, 16, 16, 16, 16])
    s.title(
        "Macro scenarios",
        f"Model: {d.cfg.macro.model}. The multiplier scales monthly "
        "default hazards against the through-the-cycle curve.",
    )
    s.header(["Scenario", "Weight"])
    for k, w in d.scenarios.items():
        s.add([k, s.cell(w, PCT)])
    fit = d.params.get("macro_fit")
    if fit:
        s.add([])
        s.add([s.cell("Regression (binomial GLM, quarterly default rate)", font=BOLD)])
        s.header(["Term", "Coefficient", "p-value"])
        for k in sorted(fit["params"]):
            s.add([k, float(fit["params"][k]), float(fit["pvalues"][k])])
        for k in ("pseudo_r2", "durbin_watson", "n_quarters", "history_mean_dr"):
            s.add([k, fit[k]])
        for w in fit["warnings"]:
            s.add(["Warning", str(w)])
    mult = d.csv("model_state/macro_multipliers.csv")
    if mult is not None and mult.height:
        s.add([])
        s.add([s.cell("Default-hazard multiplier by month", font=BOLD)])
        wide = mult.pivot(on="scenario", index="month", values="multiplier").sort("month")
        s.frame(wide)


def _floors(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Floors and IRACP", [30, 20, 20, 20, 20, 20, 20, 20, 20])
    banner(s, d.unverified)
    iracp, floors = d.csv("iracp_comparison.csv"), d.csv("regulatory_floors.csv")
    if iracp is not None:
        s.title(
            "Ind AS allowance vs RBI IRACP provision, by asset class",
            "Reserve required = max(0, total IRACP - total Ind AS allowance)",
        )
        s.frame(iracp)
        s.add(["Impairment reserve required", money_cell(s, d.totals["impairment_reserve_paise"])])
    if floors is not None:
        s.title(
            "RBI prudential floors, by product category and stage",
            "Top-up = max(0, floor - model ECL), allocated to loans by exposure",
        )
        s.frame(floors, RATES)
    if iracp is None and floors is None:
        s.add(["Not applicable to this framework"])


def _overlays(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Overlays", [40, 22, 8, 22, 60, 24, 14])
    s.title("Management overlays", "Added to model ECL as separate lines; never spread to loans")
    ov = d.csv("overlays.csv")
    if ov is None or not ov.height:
        s.add(["No overlays"])
    else:
        s.frame(ov)


def _movement(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Movement", [48, 24, 12, 24])
    wf = d.waterfall
    if wf is None:
        s.title("Movement", "No prior run was given. Use `ecl explain` to add the waterfall.")
        return
    s.title("Movement from prior to current ECL", f"Prior run {d.manifest.prior_run_id}")
    s.header(["Step", "Amount (INR)", "Loans", "Running total (formula)"])
    first = s.row + 1
    rows = wf.rows(named=True)
    for i, r in enumerate(rows):
        n = s.row + 1
        closing = i == len(rows) - 1
        f = f"=D{n - 1}-B{n}" if closing else (f"=B{n}" if n == first else f"=D{n - 1}+B{n}")
        label = r["step"] + ("  (right: difference, must be 0.00)" if closing else "")
        s.add([label, money_cell(s, r["amount_paise"]), r["loans"], s.cell(Formula(f), MONEY)])


def _validation(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Validation", [40, 24, 14, 20, 20, 16, 20, 22, 26])
    s.title("Model validation", "See the methodology document for how to read these tests")
    for k, v in sorted(d.validation.items()):
        s.add([k.replace("_", " "), v])
    for title, name in (
        ("Calibration by segment (12-month PD, Jeffreys test)", "calibration_segment"),
        ("Calibration by DPD bucket", "calibration_bucket"),
        ("Staging quality: default rate in the next 12 months", "staging_quality"),
        ("Stability (PSI) vs start of estimation window", "psi"),
        ("Out-of-time backtest: 12-month ECL one year ago vs realised losses", "backtest_12m"),
    ):
        df = d.csv(f"validation/{name}.csv")
        s.add([])
        s.add([s.cell(title, font=BOLD)])
        if df is None:
            s.add(["Not available (needs more history)"])
        else:
            s.frame(df, RATES)


def _regulatory_inputs(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Regulatory inputs", [110])
    banner(s, d.unverified)
    s.title(
        "Regulatory values not yet verified against the RBI text",
        "Verify each value in configs/regulatory/*.yaml and set verified: true",
    )
    for line in d.unverified or ["All regulatory values are marked verified"]:
        s.add([line])


def _parameters(wb: Workbook, d: ReportData, horizon: int) -> None:
    """Rows 2-4 are read by the Trace sheet; keep their positions."""
    s = Sheet(wb, "Parameters", [44, 30])
    s.header(["Parameter", "Value"])
    s.add(["Maximum horizon (months)", horizon])
    s.add(["Accrued interest included in EAD (1 = yes)", int(d.cfg.ead.include_accrued_interest)])
    s.add(["LGD floor", d.cfg.lgd.lgd_floor])
    m = d.manifest
    for k, v in (
        ("PD floor (12-month)", d.cfg.regulatory.pd_floor),
        ("Seed", d.cfg.seed),
        ("Run ID", m.run_id),
        ("Outputs digest", m.outputs_digest),
        ("Config SHA-256", m.config_sha256),
        ("Code commit", m.git.commit),
        ("Uncommitted code changes", str(m.git.dirty)),
    ):
        s.add([k, v])
