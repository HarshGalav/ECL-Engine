"""The ECL calculation as one pure function of (config, inputs, regulatory tables).

No file I/O happens here (see :mod:`ecl.run` for that), so the same function serves
quarterly runs, ``ecl verify`` and the counterfactual re-runs behind the movement
waterfall.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.compute.ecl import (
    LGD_COLLATERAL,
    LGD_SCALAR,
    EclResult,
    LoanArrays,
    compute_ecl,
    final_ecl,
    to_paise,
    weighted,
)
from ecl.compute.regulatory import bank_floors, impairment_reserve, iracp_provision, overlays_frame
from ecl.config.models import ClientConfig
from ecl.config.regulatory import BankFloorsTable, IracpNbfcTable
from ecl.dates import month_end_from_index, month_index
from ecl.ead.amortisation import revolving_ead
from ecl.errors import ConfigError
from ecl.intake.readers import Inputs
from ecl.lgd.workout import WorkoutResult, eir_expr, workout_lgd
from ecl.logging import get_logger
from ecl.macro.adjust import ScenarioCurves, scenario_curves
from ecl.macro.regression import fit_macro_with_signs, quarterly_default_rates
from ecl.pd.roll_rate import RollRateModel, cumulative_pd, estimate_roll_rates
from ecl.segment.assign import SegmentMerge, assign_segments, merge_thin_segments
from ecl.staging.default import add_bucket, add_default_flag, bucket_labels
from ecl.staging.stage import LifetimePdLookup, stage_as_of, transfer_matrix

log = get_logger(__name__)
F64 = NDArray[np.float64]


@dataclass(frozen=True)
class RegulatoryLayer:
    """Floors, IRACP comparison and overlays (all paise)."""

    floors: pl.DataFrame | None
    iracp_by_class: pl.DataFrame | None
    impairment_reserve_paise: int | None
    overlays: pl.DataFrame
    totals: dict[str, int]


@dataclass(frozen=True)
class EngineResult:
    cfg: ClientConfig
    tape: pl.DataFrame
    frame: pl.DataFrame  # loan inputs at the reporting date (one row per loan)
    loans: pl.DataFrame  # loan-level results
    stages: pl.DataFrame
    prior_stages: pl.DataFrame
    transfers: pl.DataFrame
    roll_rates: RollRateModel
    curves: ScenarioCurves
    workout: WorkoutResult
    lgd_segments: pl.DataFrame
    segment_merges: list[SegmentMerge]
    regulatory: RegulatoryLayer
    row_counts: dict[str, int]


def prepare_tape(cfg: ClientConfig, tape: pl.DataFrame) -> pl.DataFrame:
    """History up to the reporting date with default flag and DPD bucket."""
    t = tape.filter(pl.col("snapshot_date") <= cfg.client.reporting_date)
    return add_bucket(add_default_flag(t, cfg.default_definition), cfg.pd)


def segment_tape(cfg: ClientConfig, tape: pl.DataFrame) -> tuple[pl.DataFrame, list[SegmentMerge]]:
    """Add ``segment_rule`` (configured rule) and ``segment`` (modelling segment after merges)."""
    latest = tape.group_by("loan_id").agg(pl.all().sort_by("snapshot_date").last())
    rules = assign_segments(latest.drop("segment", strict=False), cfg.segmentation).select(
        "loan_id", pl.col("segment").alias("segment_rule")
    )
    t = tape.join(rules, on="loan_id", how="left")
    window_start = month_end_from_index(
        month_index(cfg.client.reporting_date) - cfg.pd.history_months
    )
    defaults = (
        t.filter(pl.col("snapshot_date") > window_start)
        .filter(pl.col("is_default"))
        .group_by("segment_rule")
        .agg(pl.col("loan_id").n_unique().alias("n"))
    )
    target, merges = merge_thin_segments(dict(defaults.iter_rows()), cfg.segmentation)
    t = t.with_columns(pl.col("segment_rule").replace_strict(target, default=None).alias("segment"))
    return t, merges


def ttc_curves(model: RollRateModel, horizon: int) -> tuple[tuple[str, ...], F64]:
    segs = tuple(s for s in sorted(model.segments) if s != "__portfolio__")
    return segs, np.stack([cumulative_pd(model.segments[s].matrix, horizon) for s in segs])


def build_curves(
    cfg: ClientConfig,
    inputs: Inputs,
    model: RollRateModel,
    floors: BankFloorsTable | None,
    tape: pl.DataFrame,
) -> ScenarioCurves:
    """TTC curves, forward-looking scenario adjustment and PD floor."""
    segs, ttc = ttc_curves(model, cfg.pd.horizon_months_max)
    fit = None
    if cfg.macro.model == "logit_regression":
        window_start = model.window_start
        dr = quarterly_default_rates(tape.filter(pl.col("snapshot_date") >= window_start))
        m = cfg.macro
        fit = fit_macro_with_signs(
            dr, inputs.macro_history, m.drivers, m.driver_lag_quarters, dict(m.expected_signs)
        )
    return scenario_curves(cfg, inputs, segs, ttc, floors, fit)


def _lookup(curves: ScenarioCurves) -> LifetimePdLookup:
    return LifetimePdLookup(curves.segments, curves.weighted_cum())


def lgd_parameters(
    cfg: ClientConfig, workout: WorkoutResult, floors: BankFloorsTable | None, segments: list[str]
) -> pl.DataFrame:
    """Per rule segment: method, scalar LGD (workout or backstop) and its source."""
    rows = []
    for seg in segments:
        method = cfg.lgd.method_by_segment.get(seg, cfg.lgd.default_method)
        backstop = _backstop(cfg, floors, seg)
        if method == "workout":
            # workout LGD is estimated on modelling segments; the caller passes rule names,
            # and merged rule segments share their parent's estimate (see engine).
            est = workout.segment_lgd.get(seg)
            if est is not None and est[1] >= cfg.lgd.min_defaults_for_workout:
                rows.append((seg, "workout", max(est[0], cfg.lgd.lgd_floor), est[1], "workout"))
                continue
            n = est[1] if est else 0
            log.warning(
                "lgd.backstop_used",
                segment=seg,
                complete_workouts=n,
                required=cfg.lgd.min_defaults_for_workout,
            )
            rows.append((seg, "workout", backstop, n, "backstop (insufficient workouts)"))
        elif method == "backstop":
            rows.append((seg, "backstop", backstop, 0, "backstop (configured)"))
        else:
            rows.append((seg, "collateral", backstop, 0, "collateral (backstop if no collateral)"))
    return pl.DataFrame(
        rows,
        schema=["segment", "method", "lgd_scalar", "complete_workouts", "source"],
        orient="row",
    )


def _backstop(cfg: ClientConfig, floors: BankFloorsTable | None, seg: str) -> float:
    if floors is None:
        raise ConfigError("lgd.backstop_file must be set: backstop LGDs are needed")
    table = floors.backstop_lgd
    etype = cfg.lgd.backstop_exposure_type_by_segment.get(seg)
    if etype is None:
        worst = max(v.value for v in table.values())
        log.warning("lgd.backstop_unmapped", segment=seg, using=worst)
        return worst
    if etype not in table:
        raise ConfigError(f"backstop exposure type '{etype}' not in {sorted(table)}")
    return table[etype].value


def _col(df: pl.DataFrame, name: str) -> F64:
    """Column as float64 numpy array; nulls become NaN."""
    return df[name].cast(pl.Float64).fill_null(np.nan).to_numpy()


def loan_inputs_frame(cfg: ClientConfig, cur: pl.DataFrame, lgd: pl.DataFrame) -> pl.DataFrame:
    """Reporting-date rows with every parameter the ECL maths needs, as named columns.

    This frame is written to the workings so each loan's inputs can be traced.
    """
    lc = cfg.lgd
    lgd_cols = lgd.select(
        pl.col("segment").alias("segment_rule"),
        pl.col("method").alias("lgd_method"),
        "lgd_scalar",
        pl.col("source").alias("lgd_source"),
    )
    df = cur.join(lgd_cols, on="segment_rule", how="left")
    eir = eir_expr()
    discount = pl.when(pl.col("poci_flag")).then(pl.coalesce("credit_adjusted_eir", eir))
    has_coll = (
        (pl.col("lgd_method") == "collateral")
        & pl.col("collateral_value").is_not_null()
        & pl.col("collateral_type").is_in(list(lc.collateral_haircuts))
    )
    ct = pl.col("collateral_type")
    lgd_rate = eir if lc.discount_rate == "eir" else pl.lit(float(lc.discount_rate))
    return df.with_columns(
        discount.otherwise(eir).alias("eir_discount"),
        lgd_rate.alias("lgd_discount_rate"),
        pl.when(has_coll).then(LGD_COLLATERAL).otherwise(LGD_SCALAR).alias("lgd_code"),
        pl.when((pl.col("lgd_method") == "collateral") & ~has_coll)
        .then(pl.lit("backstop (collateral missing)"))
        .otherwise(pl.col("lgd_source"))
        .alias("lgd_source"),
        pl.col("segment_rule")
        .replace_strict(
            cfg.ead.prepayment_rate_annual_by_segment,
            default=cfg.ead.prepayment_rate_annual,
            return_dtype=pl.Float64,
        )
        .alias("prepay_annual"),
        pl.col("product")
        .replace_strict(cfg.ead.ccf_by_product, default=None, return_dtype=pl.Float64)
        .alias("ccf"),
        ct.replace_strict(lc.collateral_haircuts, default=1.0, return_dtype=pl.Float64).alias(
            "haircut"
        ),
        ct.replace_strict(lc.recovery_cost_pct, default=0.0, return_dtype=pl.Float64).alias(
            "recovery_cost_pct"
        ),
        ct.replace_strict(lc.time_to_recovery_months, default=0, return_dtype=pl.Float64).alias(
            "time_to_recovery_months"
        ),
        ct.replace_strict(
            lc.collateral_value_decline_annual, default=0.0, return_dtype=pl.Float64
        ).alias("collateral_decline_annual"),
    )


def loan_arrays(cfg: ClientConfig, df: pl.DataFrame, segments: tuple[str, ...]) -> LoanArrays:
    """Numeric arrays for ``compute_ecl`` from :func:`loan_inputs_frame` output."""
    seg_pos = {s: i for i, s in enumerate(segments)}
    accrued = _col(df, "accrued_interest")
    written_off = df["write_off_flag"].to_numpy().astype(bool)
    return LoanArrays(
        segment_idx=np.array([seg_pos[s] for s in df["segment"].to_list()], np.int64),
        bucket=df["bucket"].to_numpy().astype(np.int64),
        stage=df["stage"].to_numpy().astype(np.int64),
        poci=df["poci_flag"].to_numpy().astype(bool),
        remaining=df["remaining_months"].to_numpy().astype(np.int64),
        outstanding=_col(df, "outstanding_principal"),
        accrued=accrued if cfg.ead.include_accrued_interest else np.zeros_like(accrued),
        write_off_amount=np.where(written_off, _col(df, "write_off_amount"), 0.0),
        rate_m_contract=_col(df, "interest_rate") / 12.0,
        emi=_col(df, "emi"),
        eir_annual=_col(df, "eir_discount"),
        lgd_discount_annual=_col(df, "lgd_discount_rate"),
        prepay_annual=_col(df, "prepay_annual"),
        revolving_ead=revolving_ead(
            _col(df, "outstanding_principal"), _col(df, "limit"), _col(df, "ccf")
        ),
        lgd_method=df["lgd_code"].to_numpy().astype(np.int64),
        lgd_scalar=_col(df, "lgd_scalar"),
        cv_now=np.nan_to_num(_col(df, "collateral_value"), nan=0.0),
        cv_decline_annual=_col(df, "collateral_decline_annual"),
        haircut=_col(df, "haircut"),
        recovery_cost_pct=_col(df, "recovery_cost_pct"),
        ttr_months=_col(df, "time_to_recovery_months"),
    )


def model_ecl_paise(
    cfg: ClientConfig, frame: pl.DataFrame, curves: ScenarioCurves, *, lgd_mult: float = 1.0
) -> NDArray[np.int64]:
    """Model ECL per loan (paise) for ``frame`` under ``curves``: the recomputation entry
    point used by sensitivities and the movement waterfall."""
    a = loan_arrays(cfg, frame, curves.segments)
    res = compute_ecl(a, curves.cum, cfg.pd.horizon_months_max, cfg.lgd.lgd_floor, lgd_mult)
    return to_paise(final_ecl(res, a, curves.weights))


def regulatory_layer(
    cfg: ClientConfig,
    loans: pl.DataFrame,
    floors: BankFloorsTable | None,
    iracp: IracpNbfcTable | None,
) -> tuple[pl.DataFrame, RegulatoryLayer]:
    """Add floor top-ups, final ECL and IRACP columns to ``loans``; build summary tables."""
    floor_table = None
    topup = np.zeros(loans.height, np.int64)
    if cfg.client.framework == "rbi_bank":
        if floors is None:
            raise ConfigError("framework 'rbi_bank' needs regulatory.bank_floors_file")
        floor_table, topup = bank_floors(loans, floors, cfg)
    loans = loans.with_columns(
        pl.Series("floor_topup_paise", topup),
        (pl.col("model_ecl_paise") + pl.Series(topup)).alias("final_ecl_paise"),
    )
    ov = overlays_frame(cfg)
    ov_total = int(ov["amount_paise"].sum()) if ov.height else 0
    by_class, reserve = None, None
    if cfg.client.framework == "ind_as_nbfc":
        if iracp is None:
            raise ConfigError("framework 'ind_as_nbfc' needs regulatory.iracp_file")
        loans = loans.join(iracp_provision(loans, iracp, cfg), on="loan_id", how="left")
        by_class, reserve = impairment_reserve(loans, ov_total)
    model = int(loans["model_ecl_paise"].sum())
    totals = {
        "model_ecl_paise": model,
        "floor_topup_paise": int(topup.sum()),
        "overlays_paise": ov_total,
        "final_ecl_paise": model + int(topup.sum()) + ov_total,
        "gross_carrying_amount_paise": int(loans["gross_carrying_amount_paise"].sum()),
    }
    if reserve is not None:
        totals["iracp_paise"] = int(loans["iracp_paise"].sum())
        totals["impairment_reserve_paise"] = reserve
    return loans, RegulatoryLayer(floor_table, by_class, reserve, ov, totals)


def run_engine(
    cfg: ClientConfig,
    inputs: Inputs,
    floors: BankFloorsTable | None,
    iracp: IracpNbfcTable | None = None,
) -> EngineResult:
    rd = cfg.client.reporting_date
    tape = prepare_tape(cfg, inputs.loan_tape)
    tape, merges = segment_tape(cfg, tape)
    labels = bucket_labels(cfg.pd)
    model = estimate_roll_rates(
        tape, labels, rd, cfg.pd.history_months, cfg.pd.min_observations_per_row
    )
    curves = build_curves(cfg, inputs, model, floors, tape)
    lookup = _lookup(curves)
    stages = stage_as_of(tape, rd, cfg, lookup)
    prior_date = month_end_from_index(month_index(rd) - 3)
    has_prior = tape.filter(pl.col("snapshot_date") <= prior_date).height > 0
    prior = stage_as_of(tape, prior_date, cfg, lookup) if has_prior else stages.clear()
    wk = workout_lgd(tape, inputs.recoveries, rd, cfg.lgd)
    rule_to_model = dict(tape.select("segment_rule", "segment").unique().iter_rows())
    wk_by_rule = WorkoutResult(
        wk.loan_level,
        {r: wk.segment_lgd[m] for r, m in rule_to_model.items() if m in wk.segment_lgd},
    )
    lgd = lgd_parameters(cfg, wk_by_rule, floors, sorted(rule_to_model))
    cur = (
        tape.filter(pl.col("snapshot_date") == rd)
        .join(stages.select("loan_id", "stage", "triggers", "remaining_months"), on="loan_id")
        .sort("loan_id")
    )
    frame = loan_inputs_frame(cfg, cur, lgd)
    arrays = loan_arrays(cfg, frame, curves.segments)
    res = compute_ecl(arrays, curves.cum, cfg.pd.horizon_months_max, cfg.lgd.lgd_floor)
    loans, reg = regulatory_layer(cfg, _loan_frame(frame, arrays, res, curves), floors, iracp)
    counts = {
        "tape_rows": inputs.loan_tape.height,
        "tape_rows_to_reporting_date": tape.height,
        "loans_at_reporting_date": loans.height,
        "recovery_rows": inputs.recoveries.height,
        "complete_workouts": wk.loan_level.height,
    }
    return EngineResult(
        cfg,
        tape,
        frame,
        loans,
        stages,
        prior,
        transfer_matrix(prior, stages),
        model,
        curves,
        wk,
        lgd,
        merges,
        reg,
        counts,
    )


def _loan_frame(
    df: pl.DataFrame, a: LoanArrays, res: EclResult, curves: ScenarioCurves
) -> pl.DataFrame:
    w = curves.weights
    final = final_ecl(res, a, w)
    cols: dict[str, NDArray[np.generic]] = {
        "pd_12m": weighted(res.pd_12m_by_scenario, w),
        "pd_lifetime": weighted(res.pd_lifetime_by_scenario, w),
        "lgd_t1": res.lgd_t1,
        "ead_t1": res.ead_t1,
        "ead_now": res.ead_now,
        "horizon_months": res.horizon_months,
        "ecl_12m_paise": to_paise(weighted(res.ecl_12m_by_scenario, w)),
        "ecl_lifetime_paise": to_paise(weighted(res.ecl_lifetime_by_scenario, w)),
        "ecl_stage3_paise": to_paise(res.ecl_stage3),
        "model_ecl_paise": to_paise(final),
    }
    for i, name in enumerate(curves.names):
        lifetime = (a.stage == 2) | a.poci
        sc = np.where(
            a.stage == 3,
            res.ecl_stage3,
            np.where(lifetime, res.ecl_lifetime_by_scenario[i], res.ecl_12m_by_scenario[i]),
        )
        cols[f"ecl_{name}_paise"] = to_paise(sc)
    gca = to_paise(
        np.maximum(a.outstanding + df["accrued_interest"].to_numpy() - a.write_off_amount, 0.0)
    )
    base = df.select(
        "loan_id",
        "borrower_id",
        "product",
        "segment_rule",
        "segment",
        "stage",
        "poci_flag",
        pl.col("triggers").list.join(";").alias("triggers"),
        "bucket",
        "dpd",
        "asset_classification",
        "secured_flag",
        "collateral_type",
        "remaining_months",
        "outstanding_principal",
        "accrued_interest",
        "write_off_flag",
        "eir_discount",
        "prepay_annual",
        "lgd_method",
        "lgd_source",
        "collateral_value",
        # inputs needed to recompute the loan's ECL by hand (Excel trace sheet)
        "interest_rate",
        "emi",
        "limit",
        "ccf",
        "write_off_amount",
        "lgd_code",
        "lgd_scalar",
        "lgd_discount_rate",
        "haircut",
        "recovery_cost_pct",
        "time_to_recovery_months",
        "collateral_decline_annual",
    )
    return base.with_columns(
        pl.Series("gross_carrying_amount_paise", gca), *[pl.Series(k, v) for k, v in cols.items()]
    ).sort("loan_id")
