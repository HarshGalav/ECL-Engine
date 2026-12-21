"""Out-of-time backtest: prior-year 12-month ECL vs realised losses (build prompt §17).

The whole engine is re-run at O = reporting date − 12 months on data up to O only, so
nothing after O influences the estimate. Macro adjustment is switched off because the
scenarios that would have been used at O are not available; the test is of
through-the-cycle PD, EAD and LGD.

For loans performing at O whose first default month-end is O + t (t = 1..12):

    EAD_actual   = principal + accrued interest at the first default month-end
    EAD_schedule = the engine's EAD(t) for that month, projected at O
    loss (model LGD) = EAD_actual × LGD × DF(t), where collateral LGD is recomputed on
                       EAD_actual with the collateral parameters used at O
    loss (no further recovery) = (EAD_actual − net recoveries received to date) × DF(t)

Losses are discounted to O at the EIR, as the ECL is, so the two are comparable. The last
measure is an upper bound: recoveries are still coming in for recent defaults. No
prepayment adjustment is needed because prepaid loans simply do not default.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import polars as pl

from ecl.compute.ecl import LGD_COLLATERAL, discount_factors
from ecl.config.models import ClientConfig
from ecl.config.regulatory import BankFloorsTable, IracpNbfcTable
from ecl.dates import month_end_from_index, month_index
from ecl.ead.amortisation import ead_schedule
from ecl.engine import EngineResult, loan_arrays, run_engine
from ecl.errors import EclError
from ecl.intake.readers import Inputs
from ecl.lgd.collateral import collateral_lgd, net_realisable_value
from ecl.logging import get_logger
from ecl.pd.term_structure import annual_to_monthly_rate

log = get_logger(__name__)
MIN_HISTORY_MONTHS = 12
WINDOW = 12
SCHEMA = {
    "segment": pl.String,
    "observation_date": pl.String,
    "loans": pl.Int64,
    "defaults": pl.Int64,
    "predicted_defaults": pl.Float64,
    "ecl_12m_paise": pl.Int64,
    "ead_schedule_paise": pl.Int64,
    "ead_actual_paise": pl.Int64,
    "realised_loss_model_lgd_paise": pl.Int64,
    "realised_loss_no_further_recovery_paise": pl.Int64,
}


def at_observation(cfg: ClientConfig, obs: date) -> ClientConfig:
    return cfg.model_copy(
        update={
            "client": cfg.client.model_copy(update={"reporting_date": obs}),
            "macro": cfg.macro.model_copy(update={"model": "none"}),
            "overlays": [],
        }
    )


def _first_defaults(tape: pl.DataFrame, obs: date) -> pl.DataFrame:
    """loan_id, default_date, ead_actual at the first default month-end after ``obs``."""
    return (
        tape.filter((pl.col("snapshot_date") > obs) & pl.col("is_default"))
        .sort("loan_id", "snapshot_date")
        .group_by("loan_id", maintain_order=True)
        .agg(
            pl.col("snapshot_date").first().alias("default_date"),
            (pl.col("outstanding_principal") + pl.col("accrued_interest"))
            .first()
            .alias("ead_actual"),
        )
    )


def _losses(old: EngineResult, defaults: pl.DataFrame, obs: date) -> pl.DataFrame:
    """Per defaulted loan: scheduled EAD, discount factor and discounted model loss."""
    a = loan_arrays(old.cfg, old.frame, old.curves.segments)
    d = (
        old.frame.select("loan_id")
        .with_row_index("i")
        .join(defaults, on="loan_id", how="inner")
        .sort("loan_id")
    )
    i = d["i"].to_numpy().astype(np.int64)
    a = a.take(i)
    n = np.arange(i.size)
    t = np.array([month_index(x) - month_index(obs) for x in d["default_date"]], np.int64) - 1
    ead = d["ead_actual"].to_numpy()
    schedule = ead_schedule(
        a.outstanding, a.rate_m_contract, a.emi, a.remaining, a.accrued, WINDOW, a.revolving_ead
    )[n, t]
    nrv = net_realisable_value(
        a.cv_now,
        a.cv_decline_annual,
        a.haircut,
        a.recovery_cost_pct,
        a.ttr_months,
        np.asarray(annual_to_monthly_rate(a.lgd_discount_annual)),
        WINDOW,
    )[n, t]
    lgd = np.where(
        a.lgd_method == LGD_COLLATERAL,
        collateral_lgd(ead, nrv, old.cfg.lgd.lgd_floor),
        a.lgd_scalar,
    )
    df = discount_factors(a.eir_annual, WINDOW)[n, t]
    return d.with_columns(
        pl.Series("ead_schedule", schedule),
        pl.Series("df", df),
        pl.Series("loss_model", ead * lgd * df),
    )


def backtest_12m(
    res: EngineResult,
    inputs: Inputs,
    floors: BankFloorsTable | None,
    iracp: IracpNbfcTable | None,
) -> pl.DataFrame:
    """One row per segment; empty (with the schema) when history is too short."""
    empty = pl.DataFrame(schema=SCHEMA)
    rd = res.cfg.client.reporting_date
    obs = month_end_from_index(month_index(rd) - WINDOW)
    first = res.tape["snapshot_date"].min()
    if not isinstance(first, date) or month_index(obs) - month_index(first) < MIN_HISTORY_MONTHS:
        return empty
    try:
        old = run_engine(at_observation(res.cfg, obs), inputs, floors, iracp)
    except EclError as exc:
        log.warning("backtest.skipped", reason=str(exc))
        return empty
    losses = _losses(old, _first_defaults(res.tape, obs), obs)
    recovered = (
        inputs.recoveries.filter(pl.col("cashflow_date") <= rd)
        .select("loan_id", "cashflow_date", "amount", "collection_cost")
        .join(losses.select("loan_id", "default_date"), on="loan_id")
        .filter(pl.col("cashflow_date") > pl.col("default_date"))
        .sort("loan_id", "cashflow_date", "amount", "collection_cost")
        .group_by("loan_id", maintain_order=True)
        .agg((pl.col("amount") - pl.col("collection_cost")).sum().alias("recovered"))
    )
    j = (
        old.loans.filter(pl.col("stage") < 3)
        .join(losses.drop("i"), on="loan_id", how="left")
        .join(recovered, on="loan_id", how="left")
        .with_columns(
            (
                (pl.col("ead_actual") - pl.col("recovered").fill_null(0.0)).clip(0.0) * pl.col("df")
            ).alias("loss_open")
        )
        .with_columns(
            (pl.col(c).fill_null(0.0) * 100.0).round(0).cast(pl.Int64)
            for c in ("ead_schedule", "ead_actual", "loss_model", "loss_open")
        )
    )
    return (
        j.group_by(pl.col("segment_rule").alias("segment"))
        .agg(
            pl.lit(str(obs)).first().alias("observation_date"),
            pl.len().cast(pl.Int64).alias("loans"),
            pl.col("default_date").is_not_null().sum().cast(pl.Int64).alias("defaults"),
            pl.col("pd_12m").sort_by("loan_id").sum().alias("predicted_defaults"),
            pl.col("ecl_12m_paise").sum(),
            pl.col("ead_schedule").sum().alias("ead_schedule_paise"),
            pl.col("ead_actual").sum().alias("ead_actual_paise"),
            pl.col("loss_model").sum().alias("realised_loss_model_lgd_paise"),
            pl.col("loss_open").sum().alias("realised_loss_no_further_recovery_paise"),
        )
        .sort("segment")
    )
