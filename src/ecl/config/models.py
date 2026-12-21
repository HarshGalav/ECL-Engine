"""Pydantic v2 models for the client configuration (one YAML file per client).

Everything that differs between clients lives here; the engine code is shared.
Regulatory rates are *not* defined here: they live in ``configs/regulatory/*.yaml``
(see :mod:`ecl.config.regulatory`) with a ``source`` and ``verified`` flag.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ecl.errors import EclError

Framework = Literal["ind_as_nbfc", "rbi_bank", "ifrs9"]
NbfcLayer = Literal["base", "middle", "upper"]
Comparison = Literal["gt", "ge"]
PdMethod = Literal["roll_rate", "vintage", "scorecard", "external"]
LgdMethod = Literal["workout", "collateral", "backstop"]
MacroModel = Literal["logit_regression", "vasicek_z", "none"]
LlmProvider = Literal["ollama", "anthropic", "openai"]

CANONICAL_FIELDS: frozenset[str] = frozenset(
    {
        "snapshot_date",
        "loan_id",
        "borrower_id",
        "product",
        "secured_flag",
        "collateral_type",
        "sanction_date",
        "maturity_date",
        "sanctioned_amount",
        "limit",
        "outstanding_principal",
        "accrued_interest",
        "interest_rate",
        "eir",
        "emi",
        "repayment_frequency",
        "dpd",
        "asset_classification",
        "restructured_flag",
        "restructure_date",
        "poci_flag",
        "write_off_flag",
        "write_off_amount",
        "collateral_value",
        "collateral_valuation_date",
        "bureau_score_origination",
        "bureau_score_current",
        "watchlist_flag",
        "state",
        "branch",
        "credit_adjusted_eir",
    }
)


class StrictModel(BaseModel):
    """Base model: unknown keys are errors, so typos in YAML never pass silently."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ClientSection(StrictModel):
    name: str = Field(min_length=1)
    framework: Framework
    nbfc_layer: NbfcLayer | None = None
    reporting_date: date
    currency: Literal["INR"] = "INR"

    @model_validator(mode="after")
    def _layer_only_for_nbfc(self) -> Self:
        if self.framework == "ind_as_nbfc" and self.nbfc_layer is None:
            raise ValueError("client.nbfc_layer is required when framework is 'ind_as_nbfc'")
        if self.framework != "ind_as_nbfc" and self.nbfc_layer is not None:
            raise ValueError("client.nbfc_layer must be null unless framework is 'ind_as_nbfc'")
        return self


class SegmentRule(StrictModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    filter: str = Field(min_length=1, description="Restricted boolean expression, see ecl.segment")
    parent: str | None = Field(
        default=None, description="Segment to merge into when this one is too thin"
    )


class Segmentation(StrictModel):
    segments: list[SegmentRule] = Field(min_length=1)
    fallback_segment: str | None = Field(
        default=None,
        description="Segment for loans matching no rule. Null means unmatched loans are an error.",
    )
    min_defaults_per_segment: int = Field(default=30, ge=0)

    @model_validator(mode="after")
    def _unique_names_and_parents(self) -> Self:
        names = [s.name for s in self.segments]
        if len(names) != len(set(names)):
            raise ValueError(f"segment names must be unique, got {names}")
        known = set(names) | ({self.fallback_segment} if self.fallback_segment else set())
        for s in self.segments:
            if s.parent is not None and s.parent not in known:
                raise ValueError(f"segment '{s.name}' has unknown parent '{s.parent}'")
            if s.parent == s.name:
                raise ValueError(f"segment '{s.name}' cannot be its own parent")
        return self


class DefaultDefinition(StrictModel):
    """Default (= Stage 3) definition. Template: DPD > 90, matching RBI's NPA wording."""

    dpd_threshold: int = Field(default=90, ge=1)
    comparison: Comparison = "gt"
    npa_classes: list[str] = Field(
        default_factory=lambda: ["Substandard", "Doubtful-1", "Doubtful-2", "Doubtful-3", "Loss"]
    )
    include_restructured_impaired: bool = True
    restructured_impaired_months: int = Field(
        default=12,
        ge=0,
        description=(
            "A restructured loan counts as credit-impaired for this many months after "
            "restructure_date. TODO(verify) against the RBI resolution framework's "
            "'specified period'; 12 months is the conservative placeholder."
        ),
    )
    include_written_off: bool = True
    borrower_level_default: bool = False

    @property
    def first_default_dpd(self) -> int:
        """Smallest DPD that counts as default."""
        return self.dpd_threshold + 1 if self.comparison == "gt" else self.dpd_threshold


class SicrConfig(StrictModel):
    lifetime_pd_relative_increase: float | None = Field(default=2.0, gt=1.0)
    lifetime_pd_absolute_increase: float | None = Field(default=0.005, ge=0.0, lt=1.0)
    sma_history_months: int | None = Field(default=12, ge=1)
    restructured_non_impaired: bool = True
    watchlist: bool = True
    bureau_score_drop: int | None = Field(default=50, ge=1)


class CureProbation(StrictModel):
    stage2_to_1: int = Field(default=3, ge=0)
    stage3_to_2: int = Field(default=6, ge=0)


class StagingConfig(StrictModel):
    stage2_dpd_threshold: int = Field(default=30, ge=0)
    stage2_comparison: Comparison = "gt"
    sicr: SicrConfig = SicrConfig()
    cure_probation_months: CureProbation = CureProbation()

    @property
    def first_stage2_dpd(self) -> int:
        return (
            self.stage2_dpd_threshold + 1
            if self.stage2_comparison == "gt"
            else self.stage2_dpd_threshold
        )


class PdConfig(StrictModel):
    method: PdMethod = "roll_rate"
    dpd_buckets: list[int] = Field(
        default_factory=lambda: [0, 1, 31, 61, 91],
        description="Lower bounds of DPD buckets; the last bucket is default (absorbing).",
    )
    history_months: int = Field(default=36, ge=6)
    horizon_months_max: int = Field(default=360, ge=12, le=600)
    min_observations_per_row: int = Field(
        default=50, ge=1, description="Below this, a matrix row is pooled with the portfolio row"
    )
    external_pd_table: dict[str, float] | None = None

    @model_validator(mode="after")
    def _only_roll_rate_is_booked(self) -> Self:
        if self.method != "roll_rate" or self.external_pd_table is not None:
            raise ValueError(
                "only pd.method 'roll_rate' can produce the booked ECL. Vintage and scorecard PDs "
                "are benchmarks: run `ecl challenger --run <run id>` to compare them (ADR 0023). "
                "External PD tables are not supported."
            )
        return self

    @field_validator("dpd_buckets")
    @classmethod
    def _buckets_increasing(cls, v: list[int]) -> list[int]:
        if len(v) < 2 or v[0] != 0 or any(b >= a for a, b in zip(v[1:], v, strict=False)):
            raise ValueError("pd.dpd_buckets must start at 0 and be strictly increasing")
        return v


class LgdConfig(StrictModel):
    method_by_segment: dict[str, LgdMethod] = Field(default_factory=dict)
    default_method: LgdMethod = "workout"
    collateral_haircuts: dict[str, float] = Field(default_factory=dict)
    recovery_cost_pct: dict[str, float] = Field(default_factory=dict)
    time_to_recovery_months: dict[str, int] = Field(default_factory=dict)
    collateral_value_decline_annual: dict[str, float] = Field(
        default_factory=dict,
        description="Expected annual fall in collateral value by type (e.g. vehicle depreciation)",
    )
    discount_rate: Literal["eir"] | float = "eir"
    min_defaults_for_workout: int = Field(default=30, ge=1)
    workout_window_months: int = Field(
        default=24, ge=1, description="Recoveries counted within this window after default"
    )
    cures_as_zero_loss: bool = False
    lgd_floor: float = Field(default=0.0, ge=0.0, le=1.0)
    backstop_file: str | None = Field(
        default="configs/regulatory/rbi_bank_floors.yaml",
        description="Regulatory file holding the backstop_lgd table",
    )
    backstop_exposure_type_by_segment: dict[str, str] = Field(
        default_factory=dict,
        description="Maps a segment to a backstop exposure type in the regulatory file",
    )

    @model_validator(mode="after")
    def _ttr_for_every_haircut(self) -> Self:
        missing = sorted(set(self.collateral_haircuts) - set(self.time_to_recovery_months))
        if missing:
            raise ValueError(f"lgd.time_to_recovery_months is missing collateral types {missing}")
        return self

    @field_validator("collateral_haircuts", "recovery_cost_pct", "collateral_value_decline_annual")
    @classmethod
    def _unit_interval(cls, v: dict[str, float]) -> dict[str, float]:
        bad = {k: x for k, x in v.items() if not 0.0 <= x <= 1.0}
        if bad:
            raise ValueError(f"values must be between 0 and 1, got {bad}")
        return v


class EadConfig(StrictModel):
    prepayment_rate_annual: float = Field(default=0.08, ge=0.0, lt=1.0)
    prepayment_rate_annual_by_segment: dict[str, float] = Field(default_factory=dict)
    ccf_by_product: dict[str, float] = Field(default_factory=dict)
    include_accrued_interest: bool = True


class ScenarioVasicek(StrictModel):
    z: float


class MacroConfig(StrictModel):
    drivers: list[str] = Field(
        default_factory=lambda: ["real_gdp_growth", "cpi_inflation", "repo_rate"],
        max_length=5,
    )
    model: MacroModel = "logit_regression"
    driver_lag_quarters: int = Field(default=0, ge=0, le=4)
    expected_signs: dict[str, Literal[-1, 1]] = Field(
        default_factory=lambda: dict[str, Literal[-1, 1]](
            real_gdp_growth=-1, cpi_inflation=1, repo_rate=1
        ),
        description=(
            "Economically expected sign of each driver's effect on default rates. Drivers "
            "fitted with the wrong sign are dropped one at a time and the model refitted."
        ),
    )
    scenarios_file: str = "macro_scenarios.csv"
    forecast_horizon_quarters: int = Field(default=12, ge=1)
    reversion_quarters: int = Field(default=8, ge=0)
    vasicek_rho: float = Field(default=0.12, gt=0.0, lt=1.0)
    vasicek_z_by_scenario: dict[str, float] = Field(default_factory=dict)


class Overlay(StrictModel):
    name: str
    segment: str
    amount_inr: Decimal
    rationale: str = Field(min_length=10)
    approved_by: str = Field(min_length=1)
    approved_on: date
    stage: Literal[1, 2, 3] | None = None


class RegulatoryRefs(StrictModel):
    iracp_file: str | None = None
    bank_floors_file: str | None = None
    pd_floor: float | None = Field(
        default=None,
        ge=0.0,
        lt=1.0,
        description="Client policy PD floor (annual). The regulatory floor, if any, also applies.",
    )

    iracp_apply_collateral_haircut: bool = Field(
        default=True,
        description=(
            "Reduce collateral value by the LGD haircut when splitting doubtful assets into "
            "secured and unsecured portions (conservative). TODO(verify) against the RBI text."
        ),
    )
    bank_floor_product_map: dict[str, str] = Field(
        default_factory=dict,
        description="Client product -> product category of the RBI bank floors table",
    )


class Reconciliation(StrictModel):
    trial_balance_outstanding_inr: Decimal | None = None
    npa_return_total_inr: Decimal | None = None
    tolerance_inr: Decimal = Decimal("1000")


class LlmConfig(StrictModel):
    enabled: bool = False
    provider: LlmProvider = "ollama"
    model: str | None = None
    allow_loan_level_data: bool = False


class PiiConfig(StrictModel):
    allow_columns: list[str] = Field(
        default_factory=list, description="Columns kept even though they look like PII"
    )


class SensitivityConfig(StrictModel):
    stage2_dpd_thresholds: list[int] = Field(
        default_factory=lambda: [0, 60],
        description="Alternative Stage 2 DPD thresholds to test (loans re-staged)",
    )


class ClientConfig(StrictModel):
    client: ClientSection
    column_mapping: dict[str, str] = Field(default_factory=dict)
    mapping_file: str | None = Field(
        default=None, description="Approved file from `ecl map-suggest`; replaces column_mapping"
    )
    pii: PiiConfig = PiiConfig()
    segmentation: Segmentation
    default_definition: DefaultDefinition = DefaultDefinition()
    staging: StagingConfig = StagingConfig()
    pd: PdConfig = PdConfig()
    lgd: LgdConfig = LgdConfig()
    ead: EadConfig = EadConfig()
    macro: MacroConfig = MacroConfig()
    overlays: list[Overlay] = Field(default_factory=list)
    regulatory: RegulatoryRefs = RegulatoryRefs()
    reconciliation: Reconciliation = Reconciliation()
    sensitivity: SensitivityConfig = SensitivityConfig()
    llm: LlmConfig = LlmConfig()
    seed: int = 20261231

    @field_validator("column_mapping")
    @classmethod
    def _mapping_targets_are_canonical(cls, v: dict[str, str]) -> dict[str, str]:
        unknown = sorted(set(v.values()) - CANONICAL_FIELDS)
        if unknown:
            raise ValueError(f"column_mapping targets unknown canonical fields: {unknown}")
        targets = list(v.values())
        dupes = sorted({t for t in targets if targets.count(t) > 1})
        if dupes:
            raise ValueError(f"several client columns map to the same field: {dupes}")
        return v

    @model_validator(mode="after")
    def _one_mapping_source(self) -> Self:
        if self.mapping_file and self.column_mapping:
            raise ValueError("use either column_mapping or mapping_file, not both")
        return self

    @model_validator(mode="after")
    def _cross_checks(self) -> Self:
        dd, st, pd = self.default_definition, self.staging, self.pd
        if st.first_stage2_dpd >= dd.first_default_dpd:
            raise ValueError("staging threshold must be below the default threshold")
        if pd.dpd_buckets[-1] != dd.first_default_dpd:
            raise ValueError(
                f"the last pd.dpd_buckets edge ({pd.dpd_buckets[-1]}) must equal the first "
                f"default DPD ({dd.first_default_dpd}) so the absorbing bucket is default"
            )
        from ecl.segment.filters import parse_filter

        for rule in self.segmentation.segments:
            try:
                parse_filter(rule.filter, CANONICAL_FIELDS)
            except EclError as exc:
                raise ValueError(f"segment '{rule.name}': {exc}") from exc
        segs = {s.name for s in self.segmentation.segments}
        if self.segmentation.fallback_segment:
            segs.add(self.segmentation.fallback_segment)
        for where, keys in (
            ("lgd.method_by_segment", self.lgd.method_by_segment),
            ("ead.prepayment_rate_annual_by_segment", self.ead.prepayment_rate_annual_by_segment),
            ("lgd.backstop_exposure_type_by_segment", self.lgd.backstop_exposure_type_by_segment),
        ):
            unknown = sorted(set(keys) - segs)
            if unknown:
                raise ValueError(f"{where} names unknown segments: {unknown}")
        bad_overlays = sorted({o.segment for o in self.overlays} - segs - {"portfolio"})
        if bad_overlays:
            raise ValueError(f"overlays name unknown segments: {bad_overlays}")
        bad_t = [t for t in self.sensitivity.stage2_dpd_thresholds if t >= dd.first_default_dpd - 1]
        if bad_t:
            raise ValueError(f"sensitivity.stage2_dpd_thresholds must be below default: {bad_t}")
        fw = self.client.framework
        if fw == "ind_as_nbfc" and not self.regulatory.iracp_file:
            raise ValueError("regulatory.iracp_file is required for framework 'ind_as_nbfc'")
        if fw == "rbi_bank" and not self.regulatory.bank_floors_file:
            raise ValueError("regulatory.bank_floors_file is required for framework 'rbi_bank'")
        if self.macro.model == "vasicek_z" and not self.macro.vasicek_z_by_scenario:
            raise ValueError("macro.vasicek_z_by_scenario is required when model is 'vasicek_z'")
        return self
