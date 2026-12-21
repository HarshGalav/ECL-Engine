"""Presentation helpers: money text, template markup, OOXML normalisation, cell safety."""

from __future__ import annotations

import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import polars as pl
from openpyxl import Workbook, load_workbook

from ecl.report.disclosures import stage_movement
from ecl.report.markup import parse
from ecl.report.money import crore, inr, pct, rupees, signed_crore
from ecl.report.sheets import Formula, Sheet, save


def test_money_text() -> None:
    assert rupees(-12345) == Decimal("-123.45")
    assert inr(12_345_678_90) == "INR 1,23,45,678.90"
    assert inr(-5) == "INR -0.05"
    assert inr(99_999) == "INR 999.99"
    assert crore(2_304_404_71_04) == "INR 23.04 Cr"
    assert signed_crore(10_000_000_00) == "INR +1.00 Cr"
    assert signed_crore(-10_000_000_00) == "INR -1.00 Cr"
    assert pct(0.02451) == "2.45%"
    assert pct(None) == "n/a"


def test_rounding_is_half_up_and_exact() -> None:
    # 0.005 Cr = 50,000 rupees rounds up; float formatting could give 0.00
    assert crore(50_000_00) == "INR 0.01 Cr"
    assert crore(49_999_99) == "INR 0.00 Cr"


def test_markup_parse() -> None:
    b = parse("# T\n!! warn\n| a | b |\n| 1 | |\n\n| c |\n- x\ntext")
    assert [x.kind for x in b] == ["h1", "banner", "table", "table", "bullet", "p"]
    assert b[2].rows == [["a", "b"], ["1", ""]]


def test_client_text_is_never_a_formula_and_files_are_reproducible(tmp_path: Path) -> None:
    def build(p: Path) -> bytes:
        wb = Workbook(write_only=True)
        s = Sheet(wb, "S")
        s.add(["=1+1", Formula("=1+1")])
        s.frame(pl.DataFrame({"id": ["=HYPERLINK(1)"], "x_paise": [12345]}))
        save(wb, p, date(2026, 12, 31))
        return p.read_bytes()

    first = build(tmp_path / "a.xlsx")
    assert first == build(tmp_path / "b.xlsx")
    ws = load_workbook(tmp_path / "a.xlsx")["S"]
    assert (ws["A1"].data_type, ws["B1"].data_type) == ("s", "f")
    assert ws["A3"].data_type == "s"
    assert ws["B2"].value == "x_inr"
    assert ws["B3"].value == 123.45
    core = zipfile.ZipFile(tmp_path / "a.xlsx").read("docProps/core.xml")
    assert b"2026-12-31T00:00:00Z" in core


def test_stage_movement_reconciles_by_stage() -> None:
    zero = dict.fromkeys(
        ("exposure_and_ageing", "stage_transfer", "parameter_changes", "macro_scenario_changes"), 0
    )
    rows = [
        # continuing 1 -> 2: 10 moves, then +5 for the stage change and +2 parameters
        {**zero, "category": "continuing", "prior_stage": 1, "stage": 2, "prior_model": 10,
         "current_model": 17, "stage_transfer": 5, "parameter_changes": 2,
         "prior_gca": 100, "current_gca": 90},
        {**zero, "category": "new", "prior_stage": None, "stage": 1, "prior_model": 0,
         "current_model": 4, "prior_gca": 0, "current_gca": 50},
        {**zero, "category": "derecognised", "prior_stage": 2, "stage": None, "prior_model": 6,
         "current_model": 0, "prior_gca": 60, "current_gca": 0},
        {**zero, "category": "write-off", "prior_stage": 3, "stage": None, "prior_model": 30,
         "current_model": 0, "prior_gca": 40, "current_gca": 0},
    ]  # fmt: skip
    df = pl.DataFrame(rows)
    ecl = dict(stage_movement(df, "ecl"))
    assert ecl["Opening balance"] == {1: 10, 2: 6, 3: 30}
    assert ecl["Transfers to Stage 2"] == {1: -10, 2: 10, 3: 0}
    assert ecl["Assets derecognised or repaid"] == {1: 0, 2: -6, 3: 0}
    assert ecl["Write-offs"] == {1: 0, 2: 0, 3: -30}
    assert ecl["Closing balance"] == {1: 4, 2: 17, 3: 0}
    gca = dict(stage_movement(df, "gca"))
    assert gca["Repayments and interest accrued (net)"] == {1: 0, 2: -10, 3: 0}
    assert gca["Closing balance"] == {1: 50, 2: 90, 3: 0}
