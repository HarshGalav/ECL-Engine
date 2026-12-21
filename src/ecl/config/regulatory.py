"""Regulatory tables: rates, floors and thresholds that come from RBI texts.

Hard constraint: no regulatory number lives in engine code. Each value is read
from a YAML file and carries a ``source`` and a ``verified`` flag. Until a human
checks a value against the RBI text, ``verified`` stays false and every report
prints an "UNVERIFIED REGULATORY INPUTS" banner (see :func:`unverified_items`).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Confidence = Literal["high", "medium", "low"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RegValue(_Strict):
    """One regulatory number with its provenance."""

    value: float
    source: str = Field(min_length=3)
    verified: bool = False
    confidence: Confidence = "low"
    note: str | None = None


class RegTableHeader(_Strict):
    table: str
    title: str
    source_document: str
    verified: bool = False
    verified_by: str | None = None
    verified_on: date | None = None

    @model_validator(mode="after")
    def _verified_needs_signoff(self) -> RegTableHeader:
        if self.verified and (self.verified_by is None or self.verified_on is None):
            raise ValueError("a verified table needs verified_by and verified_on")
        return self


class DoubtfulSecuredRates(_Strict):
    up_to_1y: RegValue
    over_1y_to_3y: RegValue
    over_3y: RegValue


class IracpNbfcTable(RegTableHeader):
    """IRACP provisioning for NBFCs (asset-classification based)."""

    standard_asset_rate: dict[str, RegValue] = Field(
        description="By NBFC layer: base, middle, upper"
    )
    substandard_rate: RegValue
    doubtful_unsecured_rate: RegValue
    doubtful_secured_rate_by_age: DoubtfulSecuredRates
    loss_rate: RegValue
    npa_dpd_threshold_by_layer: dict[str, RegValue]

    @model_validator(mode="after")
    def _layers(self) -> IracpNbfcTable:
        for name, d in (
            ("standard_asset_rate", self.standard_asset_rate),
            ("npa_dpd_threshold_by_layer", self.npa_dpd_threshold_by_layer),
        ):
            missing = {"base", "middle", "upper"} - set(d)
            if missing:
                raise ValueError(f"{name} is missing layers {sorted(missing)}")
        return self


class BankFloorsTable(RegTableHeader):
    """RBI ECL directions for commercial banks (effective 1 April 2027)."""

    pd_floor: RegValue
    stage1_floor_by_product: dict[str, RegValue]
    stage2_floor_by_product: dict[str, RegValue]
    backstop_lgd: dict[str, RegValue]


def _iter_values(obj: BaseModel, prefix: str) -> list[tuple[str, RegValue]]:
    out: list[tuple[str, RegValue]] = []
    for name in type(obj).model_fields:
        val = getattr(obj, name)
        path = f"{prefix}.{name}"
        if isinstance(val, RegValue):
            out.append((path, val))
        elif isinstance(val, dict):
            out.extend((f"{path}.{k}", v) for k, v in val.items() if isinstance(v, RegValue))
        elif isinstance(val, BaseModel):
            out.extend(_iter_values(val, path))
    return out


def unverified_items(table: RegTableHeader) -> list[tuple[str, RegValue]]:
    """All values in ``table`` that are not verified (all of them if the table is not)."""
    items = _iter_values(table, table.table)
    if not table.verified:
        return items
    return [(p, v) for p, v in items if not v.verified]
