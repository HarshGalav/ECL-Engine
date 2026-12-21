"""``disclosures.xlsx``: tables for the notes to accounts (IFRS 7.35H-35M / Ind AS 107)."""

from __future__ import annotations

from pathlib import Path

import polars as pl
from openpyxl import Workbook

from ecl.report.data import ReportData
from ecl.report.money import ratio
from ecl.report.sheets import BOLD, PCT, Sheet, banner, money_cell, save

STAGES = (1, 2, 3)
Row = tuple[str, dict[int, int]]


def stage_movement(per_loan: pl.DataFrame, kind: str) -> list[Row]:
    """Opening-to-closing reconciliation by stage, in paise.

    ``kind`` is 'ecl' (model allowance) or 'gca' (gross carrying amount). Transfers move
    the *opening* amount of a loan from its old to its new stage (they net to zero); any
    later remeasurement is shown in the loan's current stage.
    """
    prior, current = (
        f"prior_{'model' if kind == 'ecl' else 'gca'}",
        ("current_model" if kind == "ecl" else "current_gca"),
    )
    cat, a, b = pl.col("category"), pl.col("prior_stage"), pl.col("stage")
    cont = cat == "continuing"

    def by(col: str, stage: pl.Expr, mask: pl.Expr, sign: int = 1) -> dict[int, int]:
        g = per_loan.filter(mask).group_by(stage.alias("s")).agg(pl.col(col).sum().alias("v"))
        found = dict(zip(g["s"].to_list(), g["v"].to_list(), strict=True))
        return {s: sign * int(found.get(s) or 0) for s in STAGES}

    def plus(*parts: dict[int, int]) -> dict[int, int]:
        return {s: sum(p[s] for p in parts) for s in STAGES}

    rows: list[Row] = [("Opening balance", by(prior, a, a.is_not_null()))]
    for to in STAGES:
        moved = cont & (a != b) & (b == to)
        rows.append(
            (f"Transfers to Stage {to}", plus(by(prior, b, moved), by(prior, a, moved, -1)))
        )
    rows.append(("New financial assets originated", by(current, b, cat == "new")))
    rows.append(("Assets derecognised or repaid", by(prior, a, cat == "derecognised", -1)))
    wo = cat == "write-off"
    rows.append(("Write-offs", plus(by(prior, a, wo, -1), by(current, b, wo & b.is_not_null()))))
    if kind == "ecl":
        for label, col in (
            ("Remeasurement: change of stage", "stage_transfer"),
            ("Remeasurement: exposure and ageing", "exposure_and_ageing"),
            ("Changes in models and parameters", "parameter_changes"),
            ("Changes in macro scenarios", "macro_scenario_changes"),
        ):
            rows.append((label, by(col, b, cont)))
    else:
        rows.append(
            (
                "Repayments and interest accrued (net)",
                plus(by(current, b, cont), by(prior, b, cont, -1)),
            )
        )
    closing = by(current, b, b.is_not_null())
    if plus(*[r[1] for r in rows]) != closing:
        raise AssertionError(f"Stage movement ({kind}) does not reconcile to closing by stage")
    rows.append(("Closing balance", closing))
    return rows


def write_disclosures(d: ReportData, path: Path) -> None:
    wb = Workbook(write_only=True)
    _credit_quality(wb, d)
    _movement(wb, d)
    if "iracp_paise" in d.totals:
        _iracp(wb, d)
    save(wb, path, d.cfg.client.reporting_date)


def _credit_quality(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Stage-wise", [40, 12, 26, 26, 14])
    banner(s, d.unverified)
    s.title(
        "Gross carrying amount and loss allowance by stage",
        f"{d.cfg.client.name}, {d.cfg.client.reporting_date}. Amounts in INR.",
    )
    s.header(["Stage", "Loans", "Gross carrying amount", "Loss allowance", "Coverage"])
    for title, by in (("", ["stage"]), ("By product", ["product", "stage"])):
        if title:
            s.add([])
            s.add([s.cell(title, font=BOLD)])
        g = (
            d.loans.group_by(by)
            .agg(
                pl.len().alias("n"),
                pl.col("gross_carrying_amount_paise").sum().alias("gca"),
                pl.col("final_ecl_paise").sum().alias("ecl"),
            )
            .sort(by)
        )
        for r in g.iter_rows(named=True):
            name = " / ".join([str(r[k]) for k in by[:-1]] + [f"Stage {r['stage']}"])
            s.add(
                [
                    name,
                    r["n"],
                    money_cell(s, r["gca"]),
                    money_cell(s, r["ecl"]),
                    s.cell(ratio(r["ecl"], r["gca"]), PCT),
                ]
            )
        if not title:
            t = d.totals
            if t["overlays_paise"]:
                s.add(
                    [
                        "Management overlays (not allocated to loans)",
                        None,
                        None,
                        money_cell(s, t["overlays_paise"]),
                    ]
                )
            s.add(
                [
                    s.cell("Total", font=BOLD),
                    d.loans.height,
                    money_cell(s, t["gross_carrying_amount_paise"]),
                    money_cell(s, t["final_ecl_paise"]),
                    s.cell(ratio(t["final_ecl_paise"], t["gross_carrying_amount_paise"]), PCT),
                ]
            )


def _movement(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Movement", [52, 24, 24, 24, 24])
    per_loan = d.waterfall_loans
    if per_loan is None:
        s.title("Movement reconciliation", "No prior run was given; run `ecl explain` first.")
        return
    for kind, title in (("ecl", "Loss allowance (model ECL)"), ("gca", "Gross carrying amount")):
        s.title(
            f"{title}: opening to closing by stage",
            f"Prior run {d.manifest.prior_run_id}. Amounts in INR.",
        )
        s.header(["", "Stage 1", "Stage 2", "Stage 3", "Total"])
        for label, v in stage_movement(per_loan, kind):
            s.add([label, *[money_cell(s, v[k]) for k in STAGES], money_cell(s, sum(v.values()))])
        if kind == "ecl":
            t = d.totals
            for label, key in (
                ("Prudential floor top-up (closing)", "floor_topup_paise"),
                ("Management overlays (closing)", "overlays_paise"),
                ("Closing loss allowance as reported", "final_ecl_paise"),
            ):
                s.add([label, None, None, None, money_cell(s, t[key])])
        s.add([])


def _iracp(wb: Workbook, d: ReportData) -> None:
    s = Sheet(wb, "Ind AS vs IRACP", [30, 10, 26, 26, 26, 26])
    banner(s, d.unverified)
    s.title(
        "Comparison of IRACP provisions and Ind AS 109 impairment allowances",
        "Layout follows the usual RBI disclosure: asset class by stage. TODO(verify) the "
        "exact template against the current direction.",
    )
    s.header(
        [
            "Asset classification",
            "Stage",
            "Gross carrying amount",
            "Ind AS allowance",
            "IRACP provision",
            "Difference (Ind AS - IRACP)",
        ]
    )
    g = (
        d.loans.group_by("iracp_class", "stage")
        .agg(
            pl.col("gross_carrying_amount_paise").sum().alias("gca"),
            pl.col("final_ecl_paise").sum().alias("ecl"),
            pl.col("iracp_paise").sum().alias("ir"),
        )
        .sort("iracp_class", "stage")
    )
    for r in g.iter_rows(named=True):
        s.add(
            [
                r["iracp_class"],
                r["stage"],
                *[money_cell(s, v) for v in (r["gca"], r["ecl"], r["ir"], r["ecl"] - r["ir"])],
            ]
        )
    t = d.totals
    if t["overlays_paise"]:
        s.add(
            [
                "Management overlays",
                None,
                None,
                money_cell(s, t["overlays_paise"]),
                None,
                money_cell(s, t["overlays_paise"]),
            ]
        )
    diff = t["final_ecl_paise"] - t["iracp_paise"]
    s.add(
        [
            s.cell("Total", font=BOLD),
            None,
            *[
                money_cell(s, v)
                for v in (
                    t["gross_carrying_amount_paise"],
                    t["final_ecl_paise"],
                    t["iracp_paise"],
                    diff,
                )
            ],
        ]
    )
    s.add(
        [
            "Impairment reserve required",
            None,
            None,
            None,
            None,
            money_cell(s, t["impairment_reserve_paise"]),
        ]
    )
