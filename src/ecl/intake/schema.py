"""Canonical input contracts (build prompt §7) and casting into them.

Each contract lists field -> (Polars dtype, required, default for optional fields).
``conform`` adds missing optional columns with their defaults, casts types and raises a
:class:`DataContractError` naming every missing required field and failed cast.
Row-level rules (ranges, enums) are checked by Pandera in :mod:`ecl.intake.pandera_schemas`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import polars as pl

from ecl.errors import DataContractError


@dataclass(frozen=True)
class Field:
    dtype: pl.DataType
    required: bool
    default: Any = None


LOAN_TAPE: dict[str, Field] = {
    "snapshot_date": Field(pl.Date(), True),
    "loan_id": Field(pl.String(), True),
    "borrower_id": Field(pl.String(), True),
    "product": Field(pl.String(), True),
    "secured_flag": Field(pl.Boolean(), True),
    "collateral_type": Field(pl.String(), False, "none"),
    "sanction_date": Field(pl.Date(), True),
    "maturity_date": Field(pl.Date(), True),
    "sanctioned_amount": Field(pl.Float64(), True),
    "limit": Field(pl.Float64(), False),
    "outstanding_principal": Field(pl.Float64(), True),
    "accrued_interest": Field(pl.Float64(), False, 0.0),
    "interest_rate": Field(pl.Float64(), True),
    "eir": Field(pl.Float64(), False),
    "credit_adjusted_eir": Field(pl.Float64(), False),
    "emi": Field(pl.Float64(), False),
    "repayment_frequency": Field(pl.String(), False, "monthly"),
    "dpd": Field(pl.Int64(), True),
    "asset_classification": Field(pl.String(), True),
    "restructured_flag": Field(pl.Boolean(), False, False),
    "restructure_date": Field(pl.Date(), False),
    "poci_flag": Field(pl.Boolean(), False, False),
    "write_off_flag": Field(pl.Boolean(), False, False),
    "write_off_amount": Field(pl.Float64(), False, 0.0),
    "collateral_value": Field(pl.Float64(), False),
    "collateral_valuation_date": Field(pl.Date(), False),
    "bureau_score_origination": Field(pl.Int64(), False),
    "bureau_score_current": Field(pl.Int64(), False),
    "watchlist_flag": Field(pl.Boolean(), False, False),
    "state": Field(pl.String(), False),
    "branch": Field(pl.String(), False),
}

RECOVERIES: dict[str, Field] = {
    "loan_id": Field(pl.String(), True),
    "default_date": Field(pl.Date(), True),
    "cashflow_date": Field(pl.Date(), True),
    "amount": Field(pl.Float64(), True),
    "source": Field(pl.String(), True),
    "collection_cost": Field(pl.Float64(), False, 0.0),
}

MACRO_HISTORY: dict[str, Field] = {"quarter": Field(pl.String(), True)}
MACRO_SCENARIOS: dict[str, Field] = {
    "scenario": Field(pl.String(), True),
    "quarter": Field(pl.String(), True),
    "weight": Field(pl.Float64(), True),
}


def _cast_expr(name: str, f: Field, src: pl.DataType) -> pl.Expr:
    col = pl.col(name)
    if f.dtype == pl.Boolean() and src in (pl.String(), pl.Utf8()):
        low = col.str.strip_chars().str.to_lowercase()
        return (
            pl.when(low.is_in(["true", "t", "yes", "y", "1"]))
            .then(True)
            .when(low.is_in(["false", "f", "no", "n", "0", ""]))
            .then(False)
            .otherwise(None)
            .alias(name)
        )
    if f.dtype == pl.Date() and src in (pl.String(), pl.Utf8()):
        return col.str.strip_chars().str.to_date(strict=False).alias(name)
    if f.dtype == pl.Date() and isinstance(src, pl.Datetime):
        return col.dt.date().alias(name)
    return col.cast(f.dtype, strict=False).alias(name)


def conform(df: pl.DataFrame, contract: dict[str, Field], name: str) -> pl.DataFrame:
    """Cast ``df`` to ``contract``; add optional columns; keep extra columns at the end."""
    missing = [c for c, f in contract.items() if f.required and c not in df.columns]
    if missing:
        raise DataContractError(
            f"{name}: required column(s) missing: {missing}. Add them to the file or map "
            "client column names to them in column_mapping."
        )
    exprs: list[pl.Expr] = []
    failures: list[str] = []
    for c, f in contract.items():
        if c not in df.columns:
            exprs.append(pl.lit(f.default, dtype=f.dtype).alias(c))
            continue
        e = _cast_expr(c, f, df.schema[c])
        new = df.select(e)
        bad = df.filter(new[c].is_null() & df[c].is_not_null()).height
        if bad:
            sample = df.filter(new[c].is_null() & df[c].is_not_null())[c].head(3).to_list()
            failures.append(f"{c}: {bad} value(s) not convertible to {f.dtype} e.g. {sample}")
        exprs.append(e)
    if failures:
        raise DataContractError(f"{name}: type conversion failed:\n  " + "\n  ".join(failures))
    casted = df.with_columns(exprs).with_columns(
        pl.col(c).fill_null(f.default) for c, f in contract.items() if f.default is not None
    )
    extras = [c for c in casted.columns if c not in contract]
    return casted.select([*contract.keys(), *extras])
