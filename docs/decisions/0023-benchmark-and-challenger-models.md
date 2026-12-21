# 0023 — Benchmark and challenger models stay outside the booked path

- Status: accepted
- Date: 2026-12-22

## Context
Phase 5 asks for vintage PD, scorecard PD, a CCF module and a machine-learning challenger. The
config accepted `pd.method: vintage`, `scorecard` and `external`, but the engine ignored the
setting: it booked roll-rate PDs while the methodology document named the other method.

## Decision
- Only `pd.method: roll_rate` is accepted for the booked ECL; the other values are now errors.
- `ecl challenger --run <id>` writes to `runs/<id>/challenger` and leaves the run's outputs,
  digest and sign-off alone. A test checks that the booked path never imports the package.
- **Vintage**: default hazard by months on book with at-risk counting, by segment and by
  origination quarter. Curves stop where fewer than 50 loans are at risk.
- **Scorecard**: weight-of-evidence logistic regression. **Challenger**: scikit-learn gradient
  boosting with SHAP values (new optional dependencies `scikit-learn`, `shap`).
- All PDs are tested at reporting date minus 12 months. Development outcomes end by that date,
  and the booked method is re-estimated at that date, so the comparison is out of time.
- **CCF**: mean realised drawdown of the undrawn limit over the 12 months before default. It is a
  proposal: a person must copy it into `ead.ccf_by_product`.

## Consequences
Using a scorecard or vintage PD for the booked ECL needs a lifetime term structure and the product
owner's approval. Development rows repeat loans across quarter-ends, so scorecard p-values are
optimistic. Results on synthetic data say nothing about a real portfolio: the generator links
default to the bureau score by construction. The synthetic tape has no revolving lines, so the CCF
module is tested on hand-made cases only.
