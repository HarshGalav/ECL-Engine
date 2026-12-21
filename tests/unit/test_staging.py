from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from ecl.config import load_client_config
from ecl.config.models import ClientConfig
from ecl.staging.default import add_bucket, add_default_flag, bucket_labels
from ecl.staging.stage import LifetimePdLookup, stage_as_of, transfer_matrix
from tests.helpers import loan_history, tape

END = date(2026, 12, 31)


@pytest.fixture(scope="module")
def cfg(template_config_path: Path) -> ClientConfig:
    return load_client_config(template_config_path)


def _stage(
    cfg: ClientConfig, rows: list[dict[str, object]], lookup: LifetimePdLookup | None = None
) -> dict[str, tuple[int, str]]:
    t = add_bucket(add_default_flag(tape(rows), cfg.default_definition), cfg.pd).with_columns(
        pl.lit("vehicle_secured").alias("segment")
    )
    out = stage_as_of(t, END, cfg, lookup)
    return {r["loan_id"]: (r["stage"], ";".join(r["triggers"])) for r in out.iter_rows(named=True)}


def test_basic_stages(cfg: ClientConfig) -> None:
    rows = (
        loan_history("S1", END, [0] * 13)
        + loan_history("S2dpd", END, [0] * 12 + [31])
        + loan_history("S3dpd", END, [0] * 12 + [91])
        + loan_history("B90", END, [0] * 12 + [90])  # 90 is not > 90: Stage 2, not 3
    )
    s = _stage(cfg, rows)
    assert s["S1"] == (1, "")
    assert s["S2dpd"][0] == 2 and "dpd_backstop" in s["S2dpd"][1]
    assert s["S3dpd"][0] == 3 and "dpd_default" in s["S3dpd"][1]
    assert s["B90"][0] == 2


def test_stage3_probation_and_cure_path(cfg: ClientConfig) -> None:
    # stage3_to_2 = 6, stage2_to_1 = 3 in the template
    recent = [0] * 6 + [95] + [0] * 6  # default 6 month-ends ago: probation (6) just served
    s = _stage(
        cfg,
        loan_history("L6", END, recent)
        + loan_history("L5", END, [0] * 7 + [95] + [0] * 5)
        + loan_history("L9", END, [0] * 3 + [95] + [0] * 9)
        + loan_history("L10", END, [0] * 2 + [95] + [0] * 10),
    )
    assert s["L5"][0] == 3 and "stage3_probation" in s["L5"][1]
    assert s["L6"][0] == 2 and "cured_from_stage3_probation" in s["L6"][1]
    assert s["L9"][0] == 2  # 9 months ago: within 6 + 3
    assert s["L10"][0] == 2 and "sma_history" in s["L10"][1]  # SMA in last 12 months


def test_stage2_probation(cfg: ClientConfig) -> None:
    s = _stage(
        cfg,
        loan_history("W", END, [0] * 13, watchlist_flag=[False] * 11 + [True, False])
        + loan_history("W4", END, [0] * 13, watchlist_flag=[False] * 8 + [True] + [False] * 4),
    )
    assert s["W"] == (2, "stage2_probation")
    assert s["W4"][0] == 1


def test_other_sicr_triggers(cfg: ClientConfig) -> None:
    rows = (
        loan_history("BUR", END, [0] * 3, bureau_score_current=680)
        + loan_history(
            "RES", END, [0] * 3, restructured_flag=True, restructure_date=date(2025, 1, 31)
        )
        + loan_history(
            "RESI", END, [0] * 3, restructured_flag=True, restructure_date=date(2026, 6, 30)
        )
        + loan_history("NPA", END, [0] * 3, asset_classification="Substandard")
        + loan_history("WO", END, [0] * 3, write_off_flag=[False, False, True])
    )
    s = _stage(cfg, rows)
    assert s["BUR"] == (2, "bureau_drop")
    assert s["RES"] == (2, "restructured")
    assert s["RESI"][0] == 3 and "restructured_impaired" in s["RESI"][1]
    assert s["NPA"][0] == 3 and "npa_class" in s["NPA"][1]
    assert s["WO"][0] == 3 and "written_off" in s["WO"][1]


def test_pd_increase_trigger(cfg: ClientConfig) -> None:
    # bucket 0 lifetime PD 2%, bucket 1 lifetime PD 10% for any horizon
    cum = np.zeros((1, 4, 361))
    cum[0, 0, 1:] = 0.02
    cum[0, 1, 1:] = 0.10
    lookup = LifetimePdLookup(("vehicle_secured",), cum)
    s = _stage(cfg, loan_history("P", END, [0, 0, 5]), lookup)
    assert s["P"][0] == 2 and "pd_increase" in s["P"][1]


def test_transfer_matrix() -> None:
    prior = pl.DataFrame({"loan_id": ["a", "b", "c"], "stage": [1, 1, 2]})
    cur = pl.DataFrame({"loan_id": ["a", "b", "d"], "stage": [1, 2, 1]})
    t = {(r[0], r[1]): r[2] for r in transfer_matrix(prior, cur).iter_rows()}
    assert t == {("1", "1"): 1, ("1", "2"): 1, ("2", "derecognised"): 1, ("new", "1"): 1}


def test_bucket_labels(cfg: ClientConfig) -> None:
    assert bucket_labels(cfg.pd) == ["0", "1-30", "31-60", "61-90", "default (91+)"]
