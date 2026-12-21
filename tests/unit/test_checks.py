from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
import yaml

from ecl.config import load_client_config
from ecl.config.models import ClientConfig
from ecl.errors import ConfigError, DataQualityError
from ecl.validate import checks as c
from tests.helpers import loan_history, tape

END = date(2026, 12, 31)


@pytest.fixture(scope="module")
def cfg(template_config_path: Path) -> ClientConfig:
    return load_client_config(template_config_path)


def _ids(excs: list[c.DQException]) -> set[str]:
    return {e.check_id for e in excs}


def test_clean_tape_has_no_errors(cfg: ClientConfig) -> None:
    t = tape(loan_history("A", END, [0, 5, 20]))
    assert not [
        e
        for e in c.check_dpd_jumps(t)
        + c.check_duplicates(t)
        + c.check_amounts(t)
        + c.check_dpd_vs_class(t, cfg)
        + c.check_dates(t, END)
        if e.severity == "error"
    ]


def test_each_check_fires(cfg: ClientConfig) -> None:
    rows = loan_history("A", END, [0, 0, 0]) + loan_history("A", END, [0])  # duplicate
    assert "DQ001" in _ids(c.check_duplicates(tape(rows)))
    gap = tape(loan_history("G", END, [0] * 4)).filter(
        pl.col("snapshot_date") != date(2026, 11, 30)
    )
    assert "DQ002" in _ids(c.check_gaps(gap))
    bad_cls = tape(
        loan_history("X", END, [100], asset_classification="Standard")
        + loan_history("Y", END, [45], asset_classification="SMA-0")
        + loan_history("Z", END, [0], asset_classification="Weird")
    )
    assert {"DQ003", "DQ004", "DQ005"} <= _ids(c.check_dpd_vs_class(bad_cls, cfg))
    amts = tape(
        loan_history("O", END, [0], outstanding_principal=600_000.0)
        + loan_history("M", END, [0], maturity_date=date(2022, 1, 31))
        + loan_history("N", END, [0], interest_rate=-0.1)
    )
    assert {"DQ006", "DQ007", "DQ008"} <= _ids(c.check_amounts(amts))
    jump = tape(loan_history("J", END, [0, 45]))
    assert "DQ010" in _ids(c.check_dpd_jumps(jump))
    assert {"DQ011", "DQ012"} <= _ids(
        c.check_dates(
            tape(loan_history("D", date(2026, 11, 30), [0], snapshot_date=date(2026, 11, 15))), END
        )
    )


def test_rate_outlier() -> None:
    rows = [r for i in range(20) for r in loan_history(f"L{i}", END, [0], interest_rate=0.12)]
    rows += loan_history("OUT", END, [0], interest_rate=0.95)
    assert "DQ009" in _ids(c.check_amounts(tape(rows)))


def test_scenarios_and_reconciliation(cfg: ClientConfig) -> None:
    scen = pl.DataFrame(
        {"scenario": ["a", "a", "b"], "quarter": ["q1", "q2", "q1"], "weight": [0.5, 0.6, 0.4]}
    )
    assert {"DQ018", "DQ019"} <= _ids(c.check_scenarios(scen))
    cur = tape(
        loan_history("A", END, [0])
        + loan_history("B", END, [95], asset_classification="Substandard")
    )
    rec_cfg = cfg.model_copy(
        update={
            "reconciliation": cfg.reconciliation.model_copy(
                update={
                    "trial_balance_outstanding_inr": Decimal("600000"),
                    "npa_return_total_inr": Decimal("1"),
                    "tolerance_inr": Decimal("1"),
                }
            )
        }
    )
    ids = _ids(c.check_reconciliation(cur, rec_cfg))
    assert ids == {"REC002"}


def test_enforce_and_acceptance(tmp_path: Path) -> None:
    e = c.DQException("DQ007", "error", "x", 1, ("L1",))
    w = c.DQException("DQ006", "warning", "y", 1, ())
    with pytest.raises(DataQualityError, match="DQ007"):
        c.enforce([e, w], None)
    p = tmp_path / "acc.yaml"
    p.write_text(
        yaml.safe_dump(
            {
                "accepted": [
                    {
                        "check_id": "DQ007",
                        "reason": "Known data fix pending",
                        "signed_off_by": "CRO",
                        "signed_off_on": "2026-12-20",
                    }
                ]
            }
        )
    )
    assert c.enforce([e, w], c.load_acceptances(p)) == [e]
    p.write_text("accepted: [{check_id: DQ007}]")
    with pytest.raises(ConfigError):
        c.load_acceptances(p)
    assert c.exceptions_frame([e, w]).height == 2
