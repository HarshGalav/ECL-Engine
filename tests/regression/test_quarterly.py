"""Phase 2 end to end: two quarters with a reconciling waterfall, frameworks, macro models."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl
import pytest
import yaml

from ecl.run import execute_run
from ecl.synthetic import SynthParams, generate

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def synth(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("synth_q")
    generate(SynthParams(n_loans=5000, months=36, seed=5), d)
    return d


def _config(tmp: Path, name: str, **changes: Any) -> Path:
    data = yaml.safe_load((REPO / "configs/client_template.yaml").read_text())
    reg = str(REPO / "configs/regulatory")
    data["regulatory"]["iracp_file"] = f"{reg}/iracp_nbfc.yaml"
    data["lgd"]["backstop_file"] = f"{reg}/rbi_bank_floors.yaml"
    for path, value in changes.items():
        node = data
        keys = path.split(".")
        for k in keys[:-1]:
            node = node[k]
        node[keys[-1]] = value
    p = tmp / f"{name}.yaml"
    p.write_text(yaml.safe_dump(data))
    return p


def test_two_quarters_waterfall_reconciles(synth: Path, tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    q3, _ = execute_run(
        _config(tmp_path, "q3", **{"client.reporting_date": "2026-09-30"}),
        synth,
        runs,
        allow_dirty=True,
        run_id="q3",
    )
    q4, res = execute_run(
        _config(tmp_path, "q4"), synth, runs, allow_dirty=True, run_id="q4", prior_run=q3
    )
    wf = pl.read_csv(q4 / "outputs" / "waterfall.csv")
    amounts = wf["amount_paise"].to_list()
    assert sum(amounts[:-1]) == amounts[-1]
    assert amounts[-1] == res.regulatory.totals["final_ecl_paise"]
    per_loan = pl.read_parquet(q4 / "outputs" / "waterfall_loans.parquet")
    assert per_loan["loan_id"].is_unique().all()
    assert {"new", "continuing", "derecognised"} <= set(per_loan["category"].unique().to_list())
    sens = pl.read_csv(q4 / "outputs" / "sensitivity.csv")
    case = dict(zip(sens["case"], sens["change_paise"], strict=True))
    assert case["pd_x1.1"] > 0 > case["pd_x0.9"]
    assert case["lgd_x1.1"] > 0 > case["lgd_x0.9"]
    assert case["scenario_downside_100pct"] > case["scenario_upside_100pct"]


def test_prior_run_must_be_earlier(synth: Path, tmp_path: Path) -> None:
    from ecl.errors import ReproducibilityError

    runs = tmp_path / "runs"
    q4, _ = execute_run(_config(tmp_path, "q4"), synth, runs, allow_dirty=True, run_id="a")
    with pytest.raises(ReproducibilityError, match="not before"):
        execute_run(
            _config(tmp_path, "q4b"), synth, runs, allow_dirty=True, run_id="b", prior_run=q4
        )


def test_rbi_bank_floors_applied(synth: Path, tmp_path: Path) -> None:
    reg = str(REPO / "configs/regulatory")
    cfg = _config(
        tmp_path,
        "bank",
        **{
            "client.framework": "rbi_bank",
            "client.nbfc_layer": None,
            "regulatory.iracp_file": None,
            "regulatory.bank_floors_file": f"{reg}/rbi_bank_floors.yaml",
        },
    )
    run, res = execute_run(cfg, synth, tmp_path / "runs", allow_dirty=True, run_id="bank")
    floors = pl.read_csv(run / "outputs" / "regulatory_floors.csv")
    assert (floors["final_ecl_paise"] >= floors["floor_paise"]).all()
    t = res.regulatory.totals
    assert (
        t["final_ecl_paise"] == t["model_ecl_paise"] + t["floor_topup_paise"] + t["overlays_paise"]
    )
    assert "impairment_reserve_paise" not in t
    # gold loans have ~0 model ECL; the 0.40% Stage 1 floor must bind somewhere
    assert t["floor_topup_paise"] > 0


@pytest.mark.parametrize("model", ["vasicek_z", "none"])
def test_alternative_macro_models(synth: Path, tmp_path: Path, model: str) -> None:
    cfg = _config(tmp_path, model, **{"macro.model": model})
    _, res = execute_run(cfg, synth, tmp_path / "runs", allow_dirty=True, run_id=model)
    names = res.curves.names
    assert names == (("ttc",) if model == "none" else ("base", "downside", "upside"))
    if model == "vasicek_z":
        w = dict(zip(names, range(3), strict=True))
        cum = res.curves.cum
        assert (cum[w["downside"]][..., 12] >= cum[w["base"]][..., 12]).all()
