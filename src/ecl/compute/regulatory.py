"""Regulatory layer on top of model ECL (build prompt §4, §9.8).

* **IRACP provisioning and impairment reserve** (``ind_as_nbfc``): the RBI
  asset-classification provision is computed per loan; where the Ind AS allowance is
  lower than IRACP, the shortfall is appropriated from profit after tax to an impairment
  reserve. Shown at portfolio level and by asset class.
* **Prudential floors** (``rbi_bank``): Stage 1 / Stage 2 floors by product category.
  ``final = max(model, floor)`` per product × stage; the top-up is allocated to loans
  pro rata to gross carrying amount so every loan stays traceable.
* **Overlays**: separate, labelled lines; never allocated into model ECL.

Every rate comes from a regulatory YAML table with a ``verified`` flag (ADR 0009).
All amounts are integer paise (ADR 0013).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.config.models import ClientConfig
from ecl.config.regulatory import BankFloorsTable, IracpNbfcTable

I64 = NDArray[np.int64]
IRACP_CLASS = {
    "Standard": "Standard",
    "SMA-0": "Standard",
    "SMA-1": "Standard",
    "SMA-2": "Standard",
    "Substandard": "Substandard",
    "Doubtful-1": "Doubtful",
    "Doubtful-2": "Doubtful",
    "Doubtful-3": "Doubtful",
    "Loss": "Loss",
}


def _paise(x: pl.Expr) -> pl.Expr:
    """Rupee float expression -> integer paise (half away from zero)."""
    return (x * 100.0).round(0).cast(pl.Int64)


def iracp_provision(loans: pl.DataFrame, table: IracpNbfcTable, cfg: ClientConfig) -> pl.DataFrame:
    """Per-loan IRACP provision in paise on outstanding principal net of write-offs.

    Doubtful: unsecured portion at ``doubtful_unsecured_rate``; secured portion (up to the
    realisable value of security) at the age-band rate. Realisable value is the tape
    collateral value, reduced by the LGD haircut when ``iracp_apply_collateral_haircut``
    is set (conservative default; TODO(verify) against the Master Direction).
    """
    layer = cfg.client.nbfc_layer or "middle"
    std = table.standard_asset_rate[layer].value
    d = table.doubtful_secured_rate_by_age
    haircut = pl.col("collateral_type").replace_strict(
        cfg.lgd.collateral_haircuts, default=1.0, return_dtype=pl.Float64
    )
    realisable = pl.col("collateral_value").fill_null(0.0) * (
        (1.0 - haircut) if cfg.regulatory.iracp_apply_collateral_haircut else 1.0
    )
    base = pl.when(pl.col("write_off_flag")).then(0.0).otherwise(pl.col("outstanding_principal"))
    secured = pl.min_horizontal(base, realisable)
    unsecured = base - secured
    cls = pl.col("asset_classification")
    sec_rate = (
        pl.when(cls == "Doubtful-1")
        .then(d.up_to_1y.value)
        .when(cls == "Doubtful-2")
        .then(d.over_1y_to_3y.value)
        .otherwise(d.over_3y.value)
    )
    prov = (
        pl.when(cls.is_in(["Standard", "SMA-0", "SMA-1", "SMA-2"]))
        .then(base * std)
        .when(cls == "Substandard")
        .then(base * table.substandard_rate.value)
        .when(cls.str.starts_with("Doubtful"))
        .then(unsecured * table.doubtful_unsecured_rate.value + secured * sec_rate)
        .when(cls == "Loss")
        .then(base * table.loss_rate.value)
        .otherwise(base)  # unknown class: provide in full (conservative; DQ005 flags it)
    )
    return loans.select(
        "loan_id",
        cls.replace_strict(IRACP_CLASS, default="Unknown").alias("iracp_class"),
        _paise(prov).alias("iracp_paise"),
    )


def impairment_reserve(loans: pl.DataFrame, overlays_paise: int) -> tuple[pl.DataFrame, int]:
    """By asset class: Ind AS allowance vs IRACP, and the portfolio reserve.

    ``loans`` needs iracp_class, iracp_paise and final_ecl_paise. Overlays are part of the
    Ind AS allowance, shown on their own row. Reserve = max(0, IRACP − Ind AS) in total.
    """
    by = (
        loans.group_by("iracp_class")
        .agg(pl.col("final_ecl_paise").sum().alias("ind_as_paise"), pl.col("iracp_paise").sum())
        .sort("iracp_class")
    )
    if overlays_paise:
        by = pl.concat(
            [
                by,
                pl.DataFrame(
                    {
                        "iracp_class": ["Overlays (Ind AS only)"],
                        "ind_as_paise": [overlays_paise],
                        "iracp_paise": [0],
                    },
                    schema=by.schema,
                ),
            ]
        )
    by = by.with_columns((pl.col("iracp_paise") - pl.col("ind_as_paise")).alias("shortfall_paise"))
    total = int(by["iracp_paise"].sum()) - int(by["ind_as_paise"].sum())
    return by, max(total, 0)


def allocate_pro_rata(total: int, weights: I64) -> I64:
    """Split integer ``total`` across rows in proportion to ``weights`` (largest remainder).

    The parts sum exactly to ``total``; ties go to the earliest row (deterministic).
    """
    out = np.zeros(weights.size, np.int64)
    wsum = int(weights.sum())
    if total == 0 or weights.size == 0:
        return out
    if wsum <= 0:
        out[0] = total
        return out
    exact = [Decimal(int(w)) * total / wsum for w in weights]
    floors = [int(e.to_integral_value(rounding="ROUND_FLOOR")) for e in exact]
    rem = total - sum(floors)
    order = sorted(range(weights.size), key=lambda i: (-(exact[i] - floors[i]), i))
    for i in order[:rem]:
        floors[i] += 1
    return np.array(floors, np.int64)


def bank_floors(
    loans: pl.DataFrame, table: BankFloorsTable, cfg: ClientConfig
) -> tuple[pl.DataFrame, I64]:
    """Product × stage floor table and per-loan top-up (paise), Stage 1 and 2 only."""
    cat = pl.col("product").replace_strict(cfg.regulatory.bank_floor_product_map, default="other")
    df = loans.select(
        "loan_id",
        "stage",
        "gross_carrying_amount_paise",
        "model_ecl_paise",
        cat.alias("floor_category"),
    ).with_row_index("row")
    topup = np.zeros(loans.height, np.int64)
    rows = []
    for (category, stage), g in sorted(
        df.filter(pl.col("stage") < 3).group_by(["floor_category", "stage"]),
        key=lambda kv: (str(kv[0][0]), int(kv[0][1])),
    ):
        rates = table.stage1_floor_by_product if stage == 1 else table.stage2_floor_by_product
        rate_v = rates.get(str(category), rates.get("other"))
        if rate_v is None:
            raise ValueError(f"bank floors table has no rate for '{category}' or 'other'")
        gca = int(g["gross_carrying_amount_paise"].sum())
        model = int(g["model_ecl_paise"].sum())
        floor = int((Decimal(gca) * Decimal(str(rate_v.value))).quantize(Decimal(1), ROUND_HALF_UP))
        top = max(floor - model, 0)
        idx = g["row"].to_numpy()
        topup[idx] = allocate_pro_rata(top, g["gross_carrying_amount_paise"].to_numpy())
        rows.append((category, stage, g.height, gca, rate_v.value, model, floor, top, model + top))
    table_df = pl.DataFrame(
        rows,
        orient="row",
        schema={
            "floor_category": pl.String,
            "stage": pl.Int8,
            "loans": pl.Int64,
            "gross_carrying_amount_paise": pl.Int64,
            "floor_rate": pl.Float64,
            "model_ecl_paise": pl.Int64,
            "floor_paise": pl.Int64,
            "topup_paise": pl.Int64,
            "final_ecl_paise": pl.Int64,
        },
    )
    return table_df, topup


def overlays_frame(cfg: ClientConfig) -> pl.DataFrame:
    rows = [
        (
            o.name,
            o.segment,
            o.stage,
            int((o.amount_inr * 100).to_integral_value(ROUND_HALF_UP)),
            o.rationale,
            o.approved_by,
            str(o.approved_on),
        )
        for o in cfg.overlays
    ]
    return pl.DataFrame(
        rows,
        orient="row",
        schema={
            "name": pl.String,
            "segment": pl.String,
            "stage": pl.Int8,
            "amount_paise": pl.Int64,
            "rationale": pl.String,
            "approved_by": pl.String,
            "approved_on": pl.String,
        },
    )
