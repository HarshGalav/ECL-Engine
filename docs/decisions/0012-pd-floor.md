# 0012 — How the PD floor is applied

- Status: accepted
- Date: 2026-12-22

## Context
The prompt sets a PD floor (client policy; 0.03% regulatory for banks) without saying
which PD it applies to.

## Decision
- The floor applies to the **12-month PD** of each segment × DPD bucket curve, per scenario,
  after the macro adjustment.
- A floored row's monthly hazards are multiplied by a single constant `c`, found by
  bisection, so the 12-month PD equals the floor exactly; the lifetime curve scales
  consistently. A row with no hazard in year 1 gets a flat hazard
  `1 − (1 − floor)^(1/12)`. Rows already above the floor stay bit-identical.
- Effective floor = max(client `regulatory.pd_floor`, regulatory table floor if the
  framework is `rbi_bank`). Floored rows are listed in `parameters.json`.
- Floors below 1e-12 are treated as no floor (beneath float64 resolution).
- Hazard ↔ cumulative conversions use `log1p`/`expm1` to keep relative precision for small
  PDs (found by a Hypothesis property test).

## References
RBI ECL directions (regulatory PD floor; value TODO(verify)); EBA/GL/2017/16 §5.
