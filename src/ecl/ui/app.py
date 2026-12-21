"""Streamlit review screen: ``ecl review``. Reads run folders; only sign-off writes.

Served on this computer only (127.0.0.1), with Streamlit usage statistics switched off.
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl
import streamlit as st

from ecl.audit.manifest import Manifest, read_manifest
from ecl.audit.verify import check_integrity, sign_off
from ecl.errors import EclError
from ecl.report.data import ReportData
from ecl.report.money import crore, pct, ratio, rupees


def _show(df: pl.DataFrame | None, empty: str) -> None:
    """Table with paise columns shown as rupees."""
    if df is None or not df.height:
        st.info(empty)
        return
    money = [c for c in df.columns if c.endswith("_paise")]
    out = df.with_columns(
        pl.col(c).map_elements(lambda v: float(rupees(v)), return_dtype=pl.Float64) for c in money
    ).rename({c: c.removesuffix("_paise") + "_inr" for c in money})
    config = {
        c.removesuffix("_paise") + "_inr": st.column_config.NumberColumn(format="localized")
        for c in money
    }
    st.dataframe(out.to_dicts(), column_config=config, width="stretch")


def _runs(runs_dir: Path) -> dict[str, Path]:
    """Label -> run folder, newest first."""
    found = []
    for p in runs_dir.glob("*/manifest.json"):
        try:
            m = read_manifest(p)
        except (EclError, ValueError):
            continue
        state = "signed off" if m.signed_off_at_utc else "not signed off"
        label = f"{m.client_name}, {m.reporting_date}, {m.run_id[:8]} ({state})"
        found.append((m.started_at_utc, label, p.parent))
    return {label: d for _, label, d in sorted(found, reverse=True)}


def _summary(d: ReportData) -> None:
    t = d.totals
    cols = st.columns(4)
    cols[0].metric("Final ECL", crore(t["final_ecl_paise"]))
    cols[1].metric("Coverage", pct(ratio(t["final_ecl_paise"], t["gross_carrying_amount_paise"])))
    cols[2].metric("Overlays", crore(t["overlays_paise"]))
    if "impairment_reserve_paise" in t:
        cols[3].metric("Impairment reserve", crore(t["impairment_reserve_paise"]))
    _show(d.csv("summary_by_stage.csv"), "No loans")
    st.subheader("By segment and stage")
    _show(d.csv("summary_by_segment_stage.csv"), "No loans")
    st.subheader("Sensitivity")
    _show(d.csv("sensitivity.csv"), "Not available")


def _loan(d: ReportData) -> None:
    st.subheader("Find a loan")
    wanted = st.text_input("Loan ID", key="loan_id").strip()
    if not wanted:
        return
    row = d.loans.filter(pl.col("loan_id") == wanted)
    if not row.height:
        st.warning(f"Loan '{wanted}' is not in this run")
        return
    r = row.to_dicts()[0]
    items = [
        {
            "item": k.removesuffix("_paise"),
            "value": str(rupees(v)) if k.endswith("_paise") else str(v),
        }
        for k, v in r.items()
        if v is not None
    ]
    st.dataframe(items, width="stretch")


def _sign_off_tab(d: ReportData, m: Manifest) -> None:
    if m.signed_off_at_utc:
        st.success(f"Signed off by {m.reviewer} at {m.signed_off_at_utc} (UTC)")
        return
    st.write(f"Run by **{m.operator}**. The reviewer must be a different person.")
    if changed := check_integrity(d.run_dir):
        st.error("Files changed since the run: " + ", ".join(changed))
        return
    if not m.report_files:
        st.warning("Generate the report pack first: ecl report")
        return
    with st.form("sign_off"):
        name = st.text_input("Reviewer's full name", key="reviewer")
        agreed = st.checkbox("I have reviewed the results, overlays and exceptions", key="agreed")
        pressed = st.form_submit_button("Sign off")
    if pressed:
        if not agreed:
            st.error("Tick the box to confirm your review")
            return
        try:
            sign_off(d.run_dir, name)
        except EclError as exc:
            st.error(str(exc))
            return
        st.rerun()


def main(runs_dir: Path) -> None:
    st.set_page_config(page_title="ECL review", layout="wide")
    st.title("ECL review")
    runs = _runs(runs_dir)
    if not runs:
        st.info(f"No runs in {runs_dir.resolve()}")
        return
    run_dir = runs[st.sidebar.selectbox("Run", list(runs))]
    d = ReportData.load(run_dir)
    m = d.manifest
    if d.unverified:
        st.error(
            f"UNVERIFIED REGULATORY INPUTS: {len(d.unverified)} values have not been checked "
            "against the RBI text."
        )
    if m.git.dirty:
        st.error("This run used uncommitted code and is not suitable for reporting.")
    tabs = st.tabs(["Summary", "Staging", "Movement", "Exceptions", "Sign-off"])
    with tabs[0]:
        _summary(d)
    with tabs[1]:
        st.subheader("Stage three months earlier and now")
        _show(d.csv("stage_transfers.csv"), "Not available")
        _loan(d)
    with tabs[2]:
        _show(d.waterfall, "No prior run was given. Use `ecl explain` to add the movement.")
    with tabs[3]:
        _show(d.csv("exceptions.csv"), "No data-quality exceptions")
    with tabs[4]:
        _sign_off_tab(d, m)


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "runs"))
