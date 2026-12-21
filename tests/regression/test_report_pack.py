"""Phase 3 acceptance: trace a loan from the workbook alone; verify reproduces all hashes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import polars as pl
import pytest
import yaml
from docx import Document
from openpyxl import load_workbook
from typer.testing import CliRunner

from ecl.audit.manifest import read_manifest
from ecl.audit.verify import check_integrity, sign_off, verify_run
from ecl.cli import app
from ecl.errors import ReproducibilityError
from ecl.report.build import report_run
from ecl.run import execute_run, explain_run
from ecl.synthetic import SynthParams, generate

REPO = Path(__file__).resolve().parents[2]


def _config(folder: Path, name: str, date: str) -> Path:
    data: dict[str, Any] = yaml.safe_load((REPO / "configs/client_template.yaml").read_text())
    data["client"]["reporting_date"] = date
    data["regulatory"]["iracp_file"] = str(REPO / "configs/regulatory/iracp_nbfc.yaml")
    data["lgd"]["backstop_file"] = str(REPO / "configs/regulatory/rbi_bank_floors.yaml")
    p = folder / f"{name}.yaml"
    p.write_text(yaml.safe_dump(data))
    return p


@pytest.fixture(scope="module")
def pack(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Q3 and Q4 runs on a tape with a PII column; Q4 has a waterfall and a report pack."""
    d = tmp_path_factory.mktemp("pack")
    inputs = d / "in"
    generate(SynthParams(n_loans=6000, months=36, seed=11), inputs)
    tape = pl.read_parquet(inputs / "loan_tape.parquet")
    tape.with_columns(pl.lit("Asha Example").alias("customer_name")).write_parquet(
        inputs / "loan_tape.parquet"
    )
    q3, _ = execute_run(
        _config(d, "q3", "2026-09-30"), inputs, d / "runs", allow_dirty=True, run_id="q3"
    )
    q4, _ = execute_run(
        _config(d, "q4", "2026-12-31"), inputs, d / "runs", allow_dirty=True, run_id="q4",
        prior_run=q3,
    )  # fmt: skip
    report_run(q4)
    return q4


def test_no_personal_data_in_run_folder(pack: Path) -> None:
    archived = pl.read_parquet(pack / "inputs" / "loan_tape.parquet")
    assert "customer_name" not in archived.columns
    assert read_manifest(pack / "manifest.json").pii_columns_dropped == ["customer_name"]
    for p in pack.rglob("*"):
        if p.is_file():
            assert b"Asha Example" not in p.read_bytes(), p


def test_verify_reproduces_everything(pack: Path) -> None:
    rep = verify_run(pack)
    assert rep.ok, (rep.changed_files, rep.differing_outputs, rep.differing_report_files)
    assert json.loads((pack / "verification.json").read_text())["ok"] is True


def test_verify_detects_tampering(pack: Path, tmp_path: Path) -> None:
    copy = tmp_path / "q4"
    shutil.copytree(pack, copy)
    f = copy / "outputs" / "summary_by_stage.csv"
    f.write_text(f.read_text() + "\n")
    assert check_integrity(copy) == ["outputs/summary_by_stage.csv (changed)"]
    with pytest.raises(ReproducibilityError, match="sign-off refused"):
        sign_off(copy, "A Reviewer")


def test_sign_off_rules(pack: Path, tmp_path: Path) -> None:
    copy = tmp_path / "q4"
    shutil.copytree(pack, copy)
    m = read_manifest(copy / "manifest.json")
    with pytest.raises(ReproducibilityError, match="different person"):
        sign_off(copy, m.operator.upper())
    sign_off(copy, "A Reviewer")
    signed = read_manifest(copy / "report" / "manifest.json")
    assert signed.reviewer == "A Reviewer"
    assert check_integrity(copy) == []
    with pytest.raises(ReproducibilityError, match="already signed off"):
        sign_off(copy, "Someone Else")
    with pytest.raises(ReproducibilityError, match="signed off"):
        report_run(copy)


def test_workbook_sheets_and_documents(pack: Path) -> None:
    wb = load_workbook(pack / "report" / "ecl_workings.xlsx", read_only=True)
    assert {
        "Summary", "Trace", "Staging", "Transfers", "PD curves", "LGD", "EAD", "Scenarios",
        "Floors and IRACP", "Overlays", "Movement", "Sensitivity", "Exceptions", "Validation",
        "Loans",
    } <= set(wb.sheetnames)  # fmt: skip
    for name in ("board_note.docx", "methodology.docx"):
        text = "\n".join(p.text for p in Document(str(pack / "report" / name)).paragraphs)
        assert "UNVERIFIED REGULATORY INPUTS" in text
        assert "{{" not in text
    assert (pack / "report" / "ecl_summary.pdf").read_bytes().startswith(b"%PDF")


def test_explain_adds_waterfall_later(pack: Path, tmp_path: Path) -> None:
    runs = pack.parent
    q3, d = runs / "q3", runs.parent
    late, _ = execute_run(d / "q4.yaml", d / "in", tmp_path, allow_dirty=True, run_id="late")
    explain_run(late, q3)
    same = "waterfall.csv"
    assert (late / "explain" / same).read_bytes() == (pack / "outputs" / same).read_bytes()
    report_run(late)
    assert verify_run(late).ok
    with pytest.raises(ReproducibilityError, match="already has a waterfall"):
        explain_run(late, q3)


def test_cli_commands(pack: Path, tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    shutil.copytree(pack, runs / "q4")
    cli = CliRunner()

    def call(*args: str) -> Any:
        return cli.invoke(app, ["--log-level", "ERROR", *args, "--runs-dir", str(runs)])

    assert call("report", "--run", "q4").exit_code == 0
    ok = call("verify", "--run", "q4")
    assert ok.exit_code == 0 and "VERIFIED" in ok.output
    assert call("signoff", "--run", "q4", "--reviewer", "A Reviewer").exit_code == 0
    (runs / "q4" / "outputs" / "sensitivity.csv").write_text("x")
    bad = call("verify", "--run", "q4")
    assert bad.exit_code == 1 and "VERIFICATION FAILED" in bad.output
    assert call("report", "--run", "nope").exit_code == 2


def test_challenger_leaves_the_run_unchanged(pack: Path, tmp_path: Path) -> None:
    pytest.importorskip("shap")
    from ecl.challenger.run import challenger_run

    copies = [tmp_path / "a", tmp_path / "b"]
    for c in copies:
        shutil.copytree(pack, c)
        table = challenger_run(c)
        assert check_integrity(c) == []
        assert table["model"].to_list()[0].startswith("roll rate")
        assert table["auc"].is_between(0.5, 1.0).all()
    before, after = ((c / "challenger" / "summary.json").read_bytes() for c in copies)
    assert before == after


def test_review_screen(pack: Path, tmp_path: Path) -> None:
    testing = pytest.importorskip("streamlit.testing.v1")
    runs = tmp_path / "runs"
    shutil.copytree(pack, runs / "q4")
    script = f"from pathlib import Path\nfrom ecl.ui.app import main\nmain(Path({str(runs)!r}))\n"
    at = testing.AppTest.from_string(script, default_timeout=60).run()
    assert not at.exception
    assert any("UNVERIFIED" in e.value for e in at.error)
    at.text_input(key="reviewer").set_value("A Reviewer")
    at.button[0].click().run()
    assert read_manifest(runs / "q4" / "manifest.json").reviewer is None  # box not ticked
    at.checkbox(key="agreed").check()
    at.button[0].click().run()
    assert not at.exception
    assert read_manifest(runs / "q4" / "manifest.json").reviewer == "A Reviewer"
    assert any("Signed off by A Reviewer" in s.value for s in at.success)


def _trace(path: Path, loan_id: str, tmp: Path) -> tuple[float, float]:
    """Evaluate the Trace sheet for one loan with the `formulas` package (not our engine)."""
    import formulas

    wb = load_workbook(path)
    for name in wb.sheetnames:
        if name not in ("Trace", "Loans", "PD curves", "Parameters"):
            del wb[name]
    # keep 20 loans (the wanted one on row 11): the evaluator is slow on 100k+ cells
    lo = wb["Loans"]
    rows = [[c.value for c in r] for r in lo.iter_rows(min_row=2)]
    wanted = next(r for r in rows if r[0] == loan_id)
    keep = [r for r in rows if r[0] != loan_id][:19]
    keep.insert(9, wanted)
    lo.delete_rows(2, lo.max_row)
    for r in keep:
        lo.append(r)
    ws = wb["Trace"]
    ws["B1"] = loan_id
    small = tmp / "trace.xlsx"
    wb.save(small)
    sol = formulas.ExcelModel().loads(str(small)).finish().calculate()
    labels = {ws.cell(r, 1).value: r for r in range(1, ws.max_row + 1)}

    def value(label: str) -> float:
        key = f"'[trace.xlsx]TRACE'!B{labels[label]}"
        return float(sol[key].value[0, 0])

    return value("Recomputed ECL"), value("Difference from engine (should be 0.00)")


@pytest.mark.slow
def test_trace_sheet_recomputes_loans(pack: Path, tmp_path: Path) -> None:
    """Each stage and LGD method, evaluated from the workbook formulas alone."""
    loans = pl.read_parquet(pack / "outputs" / "loans.parquet")
    picks = (
        loans.filter(pl.col("model_ecl_paise") > 0)
        .sort("model_ecl_paise", "loan_id", descending=True)
        .group_by("stage", "lgd_code", maintain_order=True)
        .first()
    )
    assert picks.height >= 5
    for r in picks.iter_rows(named=True):
        ecl, diff = _trace(pack / "report" / "ecl_workings.xlsx", r["loan_id"], tmp_path)
        assert ecl == pytest.approx(r["model_ecl_paise"] / 100, abs=0.011), r["loan_id"]
        assert abs(diff) <= 0.011, r["loan_id"]


def test_review_command_starts_local_and_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server must bind to this computer only, send no usage data and not wait on a prompt."""
    pytest.importorskip("streamlit")
    import subprocess

    seen: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_: seen.append(cmd))
    assert CliRunner().invoke(app, ["review", "--runs-dir", "x"]).exit_code == 0
    flags = dict(zip(seen[0][::1], seen[0][1:], strict=False))
    assert flags["--server.address"] == "127.0.0.1"
    assert flags["--browser.gatherUsageStats"] == "false"
    assert flags["--server.showEmailPrompt"] == "false"
