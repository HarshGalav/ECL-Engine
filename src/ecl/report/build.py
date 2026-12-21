"""``ecl report``: write the whole pack into ``runs/<run_id>/report``."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import polars as pl

from ecl.audit.hashing import hash_tree
from ecl.audit.manifest import read_manifest, write_manifest
from ecl.config.models import Comparison
from ecl.errors import ReproducibilityError
from ecl.logging import get_logger
from ecl.outputs import stage_summary
from ecl.report.data import ReportData
from ecl.report.disclosures import write_disclosures
from ecl.report.markup import render, write_docx, write_pdf
from ecl.report.money import ratio
from ecl.report.workings import write_workings

log = get_logger(__name__)
MANIFEST_COPIES = ("manifest.json", "manifest.pdf")  # change at sign-off, so never hashed
COMMENTARY = "commentary.json"  # optional LLM draft, kept in the run folder root
STAGE_TEXT = {
    1: "performing; 12-month ECL",
    2: "credit risk has risen significantly; lifetime ECL",
    3: "in default; lifetime ECL",
}


def _dpd_text(comparison: Comparison, threshold: int) -> str:
    return f"more than {threshold} days" if comparison == "gt" else f"{threshold} days or more"


def _rows(df: pl.DataFrame | None) -> list[dict[str, Any]]:
    return [] if df is None else df.to_dicts()


def _md_table(text: str) -> list[list[str]]:
    """Body rows of the first Markdown table in ``text``; links are reduced to their text."""
    rows = [ln for ln in text.splitlines() if ln.startswith("|")][2:]
    return [
        [re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", c.strip()) for c in ln.strip("|").split("|")]
        for ln in rows
    ]


def context(d: ReportData) -> dict[str, Any]:
    """Everything the templates may use; all figures come from the run's outputs."""
    t = d.totals
    wf = _rows(d.waterfall)
    exceptions = _rows(d.csv("exceptions.csv"))
    backtest = _rows(d.csv("validation/backtest_12m.csv"))
    fit = d.params.get("macro_fit")
    commentary_file = d.run_dir / COMMENTARY
    dd, st = d.cfg.default_definition, d.cfg.staging
    return {
        "cfg": d.cfg,
        "manifest": d.manifest,
        "params": d.params,
        "framework": d.framework_label,
        "unverified": d.unverified,
        "t": t,
        "coverage": ratio(t["final_ecl_paise"], t["gross_carrying_amount_paise"]),
        "by_stage": _rows(d.csv("summary_by_stage.csv")),
        "by_product": stage_summary(d.loans, ["product"]).to_dicts(),
        "stage_text": STAGE_TEXT,
        "waterfall": wf,
        "opening": wf[0]["amount_paise"] if wf else None,
        "default_text": _dpd_text(dd.comparison, dd.dpd_threshold),
        "stage2_text": _dpd_text(st.stage2_comparison, st.stage2_dpd_threshold),
        "scenarios": d.scenarios,
        "lgd": d.params["lgd"],
        "merges": d.params["segment_merges"],
        "overlays": _rows(d.csv("overlays.csv")),
        "sensitivity": _rows(d.csv("sensitivity.csv")),
        "validation": d.validation,
        "calibration": [
            ("Segment", _rows(d.csv("validation/calibration_segment.csv")), "segment"),
            ("DPD bucket", _rows(d.csv("validation/calibration_bucket.csv")), "bucket"),
        ],
        "staging_quality": _rows(d.csv("validation/staging_quality.csv")),
        "psi": _rows(d.csv("validation/psi.csv")),
        "backtest": backtest,
        "backtest_total": {
            "date": backtest[0]["observation_date"],
            "ecl": sum(r["ecl_12m_paise"] for r in backtest),
            "ead_ratio": ratio(
                sum(r["ead_actual_paise"] for r in backtest),
                sum(r["ead_schedule_paise"] for r in backtest),
            ),
            "loss": sum(r["realised_loss_model_lgd_paise"] for r in backtest),
        }
        if backtest
        else None,
        "macro_warnings": fit["warnings"] if fit else [],
        "exceptions": exceptions,
        "blocking": sum(e["severity"] == "error" for e in exceptions),
        "assumptions": _md_table(d.doc("assumptions.md")),
        "decisions": _md_table(d.doc("decisions.md")),
        "changelog": [ln for ln in d.doc("changelog.txt").splitlines() if ln],
        "commentary": json.loads(commentary_file.read_text(encoding="utf-8"))["paragraphs"]
        if commentary_file.is_file()
        else [],
    }


def build_report(run_dir: Path, out: Path) -> dict[str, str]:
    """Write every report file to ``out``; returns the hashes of the reproducible ones."""
    d = ReportData.load(run_dir)
    out.mkdir(parents=True, exist_ok=True)
    as_of = d.cfg.client.reporting_date
    ctx = context(d)
    write_workings(d, out / "ecl_workings.xlsx")
    write_disclosures(d, out / "disclosures.xlsx")
    title = f"{d.cfg.client.name} {as_of}"
    write_docx(
        render("board_note.j2", ctx), out / "board_note.docx", f"ECL board note {title}", as_of
    )
    write_docx(
        render("methodology.j2", ctx), out / "methodology.docx", f"ECL methodology {title}", as_of
    )
    write_pdf(render("summary.j2", ctx), out / "ecl_summary.pdf", f"ECL summary {title}")
    write_manifest_copies(run_dir, out)
    return hash_report(out)


def hash_report(report_dir: Path) -> dict[str, str]:
    return hash_tree(report_dir, exclude_dirs=MANIFEST_COPIES)


def write_manifest_copies(run_dir: Path, out: Path) -> None:
    """``manifest.json`` and its printable PDF (rewritten when the run is signed off)."""
    m = read_manifest(run_dir / "manifest.json")
    tables = [
        ("Input files (SHA-256)", m.input_files),
        ("Regulatory files (SHA-256)", m.regulatory_files),
        ("Output files (SHA-256)", m.output_files),
        ("Waterfall files (SHA-256)", m.explain_files),
        ("Report files (SHA-256)", m.report_files),
        ("Row counts", m.row_counts),
        ("Data-quality exceptions (rows)", m.exception_summary),
        ("Random seeds", m.seeds),
        ("Packages", m.environment.packages),
    ]
    blocks = render(
        "manifest.j2",
        {"manifest": m, "tables": tables, "unverified": m.unverified_regulatory_inputs},
    )
    write_pdf(blocks, out / "manifest.pdf", f"Audit manifest {m.run_id}")
    shutil.copyfile(run_dir / "manifest.json", out / "manifest.json")


def report_run(run_dir: Path) -> Path:
    """Build the pack, record its hashes in the manifest and return the report folder.

    The pack is built in a temporary folder first, so a failure never leaves half a pack.
    """
    path = run_dir / "manifest.json"
    m = read_manifest(path)
    if m.signed_off_at_utc:
        raise ReproducibilityError(
            f"Run {m.run_id} is signed off; its report pack can no longer be replaced"
        )
    dest = run_dir / "report"
    with tempfile.TemporaryDirectory(prefix="ecl-report-") as tmp:
        m.report_files = build_report(run_dir, Path(tmp))
        dest.mkdir(exist_ok=True)
        for f in sorted(Path(tmp).iterdir()):
            shutil.copyfile(f, dest / f.name)
    write_manifest(m, path)
    write_manifest_copies(run_dir, dest)
    log.info("report.finished", run_id=m.run_id, files=len(m.report_files))
    return dest
