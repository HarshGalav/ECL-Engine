"""The 'Trace' sheet: type a loan id and Excel recomputes that loan's ECL with formulas.

Every number comes from the 'Loans', 'PD curves' and 'Parameters' sheets, so a reviewer
can follow any loan without the engine (Phase 3 acceptance criterion). The formulas are
the ones in ``docs/decisions/0003``, ``0004`` and the docstrings of ``ecl.compute.ecl``,
``ecl.ead.amortisation`` and ``ecl.lgd.collateral``.
"""

from __future__ import annotations

from dataclasses import dataclass

from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from ecl.report.sheets import BOLD, INPUT_FILL, MONEY, PROB, Formula, Sheet

# trace label -> column of the Loans sheet
FIELDS: tuple[tuple[str, str], ...] = (
    ("Segment (modelling)", "segment"),
    ("Stage", "stage"),
    ("Stage triggers", "triggers"),
    ("DPD bucket index", "bucket"),
    ("POCI", "poci_flag"),
    ("Remaining months", "remaining_months"),
    ("Outstanding principal", "outstanding_principal"),
    ("Accrued interest", "accrued_interest"),
    ("Written-off amount", "write_off_amount"),
    ("Written off?", "write_off_flag"),
    ("Contract rate (annual, nominal)", "interest_rate"),
    ("EMI (blank = annuity)", "emi"),
    ("Limit (blank = term loan)", "limit"),
    ("CCF (blank = term loan)", "ccf"),
    ("Prepayment rate (annual)", "prepay_annual"),
    ("ECL discount rate (annual effective)", "eir_discount"),
    ("LGD code (1 = collateral, 0 = fixed)", "lgd_code"),
    ("Fixed LGD", "lgd_scalar"),
    ("LGD discount rate (annual effective)", "lgd_discount_rate"),
    ("Collateral value", "collateral_value"),
    ("Haircut", "haircut"),
    ("Recovery cost", "recovery_cost_pct"),
    ("Time to recovery (months)", "time_to_recovery_months"),
    ("Collateral decline (annual)", "collateral_decline_annual"),
    ("Engine model ECL", "model_ecl_paise"),
)


@dataclass(frozen=True)
class TraceLayout:
    """Where the source data sits in the workbook."""

    loans_columns: list[str]  # column names of the Loans sheet, header in row 1
    n_loans: int
    scenarios: dict[str, float]  # name -> weight, in the order used on this sheet
    curve_rows: int  # data rows of 'PD curves' (header row 1); key in A, month m in col m+5
    curve_months: int
    max_bucket: int  # highest non-default bucket index
    trace_months: int
    max_horizon: str  # absolute cell references on 'Parameters'
    include_accrued: str
    lgd_floor: str
    first_loan_id: str


def _loans_ref(lay: TraceLayout, column: str) -> str:
    c = get_column_letter(lay.loans_columns.index(column) + 1)
    return f"Loans!${c}$2:${c}${lay.n_loans + 1}"


def write_trace(wb: Workbook, lay: TraceLayout) -> None:
    s = Sheet(wb, "Trace", [40, 20, 16, 16, 16, 16, 16, 16, 16, 16, 16, 16])
    s.ws.freeze_panes = "A4"
    s.add(
        [
            s.cell("Loan ID (type any loan_id from the Loans sheet)", font=BOLD),
            s.cell(lay.first_loan_id, "@", fill=INPUT_FILL),
        ]
    )
    ids = _loans_ref(lay, "loan_id")
    s.add(["Row in Loans sheet", Formula(f"=MATCH($B$1,{ids},0)")])
    s.add(["If cells look empty, click 'Enable Editing' so Excel calculates the formulas."])
    ref: dict[str, str] = {}
    for label, column in FIELDS:
        src = f"INDEX({_loans_ref(lay, column)},$B$2)"
        # keep blanks blank: INDEX of an empty cell would otherwise show 0
        n = s.add([label, Formula(f'=IF(ISBLANK({src}),"",{src})')])
        ref[column] = f"$B${n}"
    r = ref
    calc: dict[str, str] = {}

    def line(key: str, label: str, formula: str, fmt: str = PROB) -> None:
        n = s.add([label, s.cell(Formula(formula), fmt)])
        calc[key] = f"$B${n}"

    s.add([])
    s.add([s.cell("Derived values", font=BOLD)])
    line(
        "life", "Horizon: lifetime months", f"=MIN({r['remaining_months']},{lay.max_horizon})", "0"
    )
    line("rm", "Contract rate per month", f"={r['interest_rate']}/12")
    b = r["outstanding_principal"]
    line(
        "emi",
        "EMI used",
        f'=IF({r["emi"]}<>"",{r["emi"]},IF({calc["rm"]}>0,{b}*{calc["rm"]}'
        f"/(1-(1+{calc['rm']})^(-{calc['life']})),{b}/MAX({calc['life']},1)))",
        MONEY,
    )
    line(
        "acc",
        "Accrued interest used",
        f"=IF({lay.include_accrued}=1,{r['accrued_interest']},0)",
        MONEY,
    )
    line(
        "rev",
        "Revolving EAD before interest (blank = term loan)",
        f'=IF(OR({r["limit"]}="",{r["ccf"]}=""),"",{b}+{r["ccf"]}*MAX({r["limit"]}-{b},0))',
        MONEY,
    )
    line("pm", "Prepayment per month", f"=1-(1-{r['prepay_annual']})^(1/12)")
    line("dm", "Discount rate per month", f"=(1+{r['eir_discount']})^(1/12)-1")
    line("lm", "LGD discount rate per month", f"=(1+{r['lgd_discount_rate']})^(1/12)-1")
    line(
        "nrv0",
        "Net realisable value today",
        f'=IF({r["collateral_value"]}="",0,{r["collateral_value"]})*(1-{r["haircut"]})'
        f"*(1-{r['recovery_cost_pct']})*(1+{calc['lm']})^(-{r['time_to_recovery_months']})",
        MONEY,
    )
    line(
        "ead0",
        "Exposure today (Stage 3)",
        f"=MAX({b}+{calc['acc']}-IF({r['write_off_flag']},N({r['write_off_amount']}),0),0)",
        MONEY,
    )
    line(
        "lgd0",
        "LGD today (Stage 3)",
        f"=IF({r['lgd_code']}=1,IF({calc['ead0']}>0,MIN(MAX(({calc['ead0']}-{calc['nrv0']})"
        f"/{calc['ead0']},0,{lay.lgd_floor}),1),0),{r['lgd_scalar']})",
    )
    s.add([])
    names = list(lay.scenarios)
    n_sc = len(names)
    first = s.row + 10  # first month row; checked below
    last = first + lay.trace_months - 1

    def total(col: str, limit: str) -> str:
        return f'SUMIFS({col}${first}:{col}${last},$A${first}:$A${last},"<="&{limit})'

    el_cols = [get_column_letter(7 + n_sc + i) for i in range(n_sc)]
    s.add(
        [
            s.cell("Scenario results", font=BOLD),
            *[s.cell(x, font=BOLD) for x in names],
            s.cell("Weighted", font=BOLD),
        ]
    )
    sc_letters = [get_column_letter(2 + i) for i in range(n_sc)]
    w_row = s.add(["Scenario weight", *lay.scenarios.values()])
    rng = f"$B${w_row}:${sc_letters[-1]}${w_row}"
    key_row = s.row + 1
    s.add(
        [
            "Row in PD curves sheet",
            *[
                Formula(
                    f'=MATCH("{x}|"&{r["segment"]}&"|"&MIN({r["bucket"]},{lay.max_bucket}),'
                    f"'PD curves'!$A$2:$A${lay.curve_rows + 1},0)"
                )
                for x in names
            ],
        ]
    )

    def result_row(label: str, limit: str) -> int:
        n = s.row + 1
        cells = [s.cell(Formula("=" + total(c, limit)), MONEY) for c in el_cols]
        w = f"=SUMPRODUCT({rng},$B{n}:{sc_letters[-1]}{n})"
        return s.add([label, *cells, s.cell(Formula(w), MONEY)])

    wcol = get_column_letter(2 + n_sc)
    r12 = result_row("12-month ECL", f"MIN({calc['life']},12)")
    rl = result_row("Lifetime ECL", calc["life"])
    st, poci = r["stage"], r["poci_flag"]
    rt = s.add(
        [
            s.cell("Recomputed ECL", font=BOLD),
            s.cell(
                Formula(
                    f"=ROUND(IF({st}=3,{calc['ead0']}*{calc['lgd0']},"
                    f"IF(OR({st}=2,{poci}),{wcol}{rl},{wcol}{r12})),2)"
                ),
                MONEY,
                BOLD,
            ),
        ]
    )
    s.add(
        [
            s.cell("Difference from engine (should be 0.00)", font=BOLD),
            s.cell(Formula(f"=ROUND($B${rt}-{r['model_ecl_paise']},2)"), MONEY, BOLD),
        ]
    )
    s.add([])
    s.header(
        [
            "Month t",
            "Balance B(t-1)",
            "EAD(t)",
            "Prepayment survival",
            "LGD(t)",
            "Discount factor",
            *[f"Marginal PD: {x}" for x in names],
            *[f"Expected loss: {x}" for x in names],
        ]
    )
    if s.row + 1 != first:
        raise AssertionError(f"Trace layout: month rows start at {s.row + 1}, expected {first}")
    end = get_column_letter(lay.curve_months + 5)
    block = f"'PD curves'!$E$2:${end}${lay.curve_rows + 1}"
    for t in range(1, lay.trace_months + 1):
        n = s.row + 1
        bal = f"={b}" if t == 1 else f"=MAX(B{n - 1}*(1+{calc['rm']})-{calc['emi']},0)"
        ead = f'=IF($A{n}>{calc["life"]},0,IF({calc["rev"]}<>"",{calc["rev"]},B{n})+{calc["acc"]})'
        nrv = f"{calc['nrv0']}*(1-{r['collateral_decline_annual']})^(($A{n}-1)/12)"
        lgd = (
            f"=IF({r['lgd_code']}=1,IF(C{n}>0,MIN(MAX((C{n}-{nrv})/C{n},0,{lay.lgd_floor}),1),"
            f"0),{r['lgd_scalar']})"
        )
        marg = [
            s.cell(
                Formula(
                    f"=INDEX({block},{c}${key_row},$A{n}+1)-INDEX({block},{c}${key_row},$A{n})"
                ),
                PROB,
            )
            for c in sc_letters
        ]
        els = [
            s.cell(Formula(f"={get_column_letter(7 + i)}{n}*$C{n}*$D{n}*$E{n}*$F{n}"), MONEY)
            for i in range(n_sc)
        ]
        s.add(
            [
                t,
                s.cell(Formula(bal), MONEY),
                s.cell(Formula(ead), MONEY),
                s.cell(Formula(f"=(1-{calc['pm']})^($A{n}-1)"), PROB),
                s.cell(Formula(lgd), PROB),
                s.cell(Formula(f"=(1+{calc['dm']})^(-$A{n})"), PROB),
                *marg,
                *els,
            ]
        )
