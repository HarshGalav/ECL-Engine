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
