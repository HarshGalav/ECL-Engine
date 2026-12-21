# 0011 — Forward-looking macro model

- Status: accepted
- Date: 2026-12-22

## Context
The prompt specified `logit(DR) = a + Σ b_k x_k` per segment with statsmodels, and
applying scenario multipliers to the PD term structure. Three gaps: (1) OLS on logit(DR)
fails when a quarter has zero defaults; (2) with 12 quarterly points, per-segment fits with
three drivers overfit and produced wrong-sign coefficients on the synthetic book (higher
repo rate → lower defaults), which would make the downside scenario *reduce* ECL;
(3) applying a multiplier over a 30-year curve is unrealistic.

## Decision
- **Binomial GLM** (logit link) on quarterly portfolio counts: defaults / loans performing
  at the start of the quarter. Handles zero-default quarters and weights by exposure count.
- **Portfolio-level fit** (segments pooled); the same multiplier applies to every segment.
  Per-segment fits can be added when history allows.
- **Expected signs** per driver in config (`macro.expected_signs`). A driver with the wrong
  sign is dropped (highest p-value first) and the model refitted; every drop is logged,
  stored in `parameters.json` and shown in the methodology document.
- **Multiplier** for scenario s, quarter q: `DR_hat(s,q) / mean(DR_hat over the history
  window)`. The transition matrices are estimated over the same window, so they represent
  its average conditions.
- **Glide path**: multipliers apply over `forecast_horizon_quarters` (12), then revert
  linearly to 1 over `reversion_quarters` (8), then 1 (through-the-cycle).
- Multipliers scale monthly **hazards**, not cumulative PDs, so curves stay valid.
- Diagnostics stored: coefficients, p-values, deviance pseudo-R², Durbin–Watson, number of
  quarters, warnings (short history, insignificant drivers).
- Alternative `vasicek_z`: hazards transformed by `Φ((Φ⁻¹(h) − √ρ·Z)/√(1−ρ))` over the
  forecast window, blended back to TTC in the reversion window.

## Consequences
On the synthetic book the model keeps GDP growth only (p < 1e-11). With short histories
the fit is fragile; the methodology document shows the warnings and the sensitivity of
ECL to 100% weight on each scenario.

## References
BCBS (2015) Guidance on credit risk and accounting for ECL, principle 6 (forward-looking
information); EBA/GL/2017/16 (use of judgement, margin of conservatism).
