"""End-to-end: determinism, regression snapshot and run-folder contents.

The snapshot in ``snapshot.json`` pins portfolio totals for a small synthetic book.
Changing it requires ``UPDATE_SNAPSHOT=1 pytest tests/regression`` and an explanation in
the commit message (build prompt §13).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import polars as pl
import pytest

from ecl.audit.manifest import read_manifest
from ecl.run import execute_run
from ecl.synthetic import SynthParams, generate

SNAPSHOT = Path(__file__).with_name("snapshot.json")


@pytest.fixture(scope="module")
def synth_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("synth")
    generate(SynthParams(n_loans=6000, months=36, seed=11), d)
    return d


@pytest.fixture(scope="module")
def two_runs(
    synth_dir: Path, template_config_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> list[Path]:
    runs = tmp_path_factory.mktemp("runs")
    return [
        execute_run(template_config_path, synth_dir, runs, allow_dirty=True, run_id=f"r{i}")[0]
        for i in (1, 2)
    ]


def test_determinism(two_runs: list[Path]) -> None:
    m1, m2 = (read_manifest(r / "manifest.json") for r in two_runs)
    assert m1.outputs_digest == m2.outputs_digest
    assert m1.output_files == m2.output_files
    assert m1.run_id != m2.run_id


def test_run_folder_contents(two_runs: list[Path]) -> None:
    r = two_runs[0]
    m = read_manifest(r / "manifest.json")
    assert set(m.input_files) == {"loan_tape", "recoveries", "macro_history", "macro_scenarios"}
    assert (r / "inputs" / "loan_tape.parquet").is_file()
    assert (r / "config" / "regulatory" / "iracp_nbfc.yaml").is_file()
    assert (r / "config" / "client.yaml").is_file()
    assert (r / "config" / "original" / "client_template.yaml").is_file()
    assert m.unverified_regulatory_inputs, "unverified regulatory values must be listed"
    assert m.git.allow_dirty is True
    loans = pl.read_parquet(r / "outputs" / "loans.parquet")
    assert loans["loan_id"].is_unique().all()
    assert (loans["model_ecl_paise"] >= 0).all()
    assert set(loans["stage"].unique().to_list()) == {1, 2, 3}
    assert loans["segment"].null_count() == 0


def test_regression_snapshot(two_runs: list[Path]) -> None:
    params = json.loads((two_runs[0] / "outputs" / "parameters.json").read_text())
    by_stage = pl.read_csv(two_runs[0] / "outputs" / "summary_by_stage.csv")
    current = {
        "totals": params["totals"],
        "by_stage": {
            str(r["stage"]): [r["loans"], r["model_ecl_paise"]]
            for r in by_stage.iter_rows(named=True)
        },
    }
    if os.environ.get("UPDATE_SNAPSHOT") or not SNAPSHOT.exists():
        SNAPSHOT.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
        pytest.skip("snapshot written; review and commit it")
    assert current == json.loads(SNAPSHOT.read_text())
