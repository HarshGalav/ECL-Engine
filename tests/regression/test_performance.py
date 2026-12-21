"""1M loan-month rows, end to end, in under five minutes (hard constraint 9)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from ecl.audit.verify import verify_run
from ecl.report.build import report_run
from ecl.run import execute_run
from ecl.synthetic import SynthParams, generate

LIMIT_S = 300


@pytest.mark.slow
def test_one_million_rows(template_config_path: Path, tmp_path: Path) -> None:
    generate(SynthParams(n_loans=70_000, months=36, seed=42), tmp_path / "in")
    start = time.perf_counter()
    run, res = execute_run(template_config_path, tmp_path / "in", tmp_path / "runs",
                           allow_dirty=True)  # fmt: skip
    ran = time.perf_counter() - start
    report_run(run)
    total = time.perf_counter() - start
    print(f"{res.row_counts['tape_rows']:,} rows: run {ran:.1f}s, run + report {total:.1f}s")
    assert res.row_counts["tape_rows"] >= 1_000_000
    assert total < LIMIT_S
    assert verify_run(run).ok


_RUN = """
import sys
from pathlib import Path
from ecl.run import execute_run
execute_run(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), allow_dirty=True)
"""


@pytest.mark.slow
def test_outputs_do_not_depend_on_thread_count(template_config_path: Path, tmp_path: Path) -> None:
    """Outputs must not change with the thread count (ADR 0006). A general guard: on this
    book the unsorted workout sum did not reach any output, see test_ead_lgd for that."""
    import json
    import os
    import subprocess
    import sys

    generate(SynthParams(n_loans=6000, months=36, seed=11), tmp_path / "in")
    hashes = []
    for threads in ("1", "8"):
        runs = tmp_path / f"runs{threads}"
        env = {**os.environ, "POLARS_MAX_THREADS": threads}
        args = [str(template_config_path), str(tmp_path / "in"), str(runs)]
        subprocess.run([sys.executable, "-c", _RUN, *args], env=env, check=True)
        (run,) = runs.iterdir()
        hashes.append(json.loads((run / "manifest.json").read_text())["output_files"])
    assert hashes[0] == hashes[1]
