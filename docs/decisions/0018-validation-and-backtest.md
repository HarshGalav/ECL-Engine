# 0018 — Validation tests and the out-of-time backtest

- Status: accepted
- Date: 2026-12-22

## Decision
- In-sample checks at reporting date minus 12 months: calibration by segment and DPD bucket
  (one-sided Jeffreys test), AUC/Gini, default rate by stage, PSI. They use through-the-cycle
  PDs capped at each loan's remaining term, because today's scenarios describe future quarters.
- Out-of-time backtest: the engine is re-run at that date on earlier data only, with the macro
  adjustment off (the scenarios of that date are not available). ECL is compared with losses
  discounted to the same date.
- The backtest compares actual exposure at default with the amortisation schedule.

## Finding on synthetic data
Default counts are close (531 predicted, 520 actual), but exposure at default is about 112% of
schedule for vehicle loans and 127% for personal loans. A loan at 91 DPD has missed three to
four instalments, while the schedule assumes it kept paying. This is assumption A-013 and it
pushes ECL down. Changing the EAD formula changes the reported number, so it is raised with
the product owner and not changed here.

## Property test: "higher PD never lowers ECL"
The build prompt asks for this as a property test. Hypothesis found a counterexample: when
collateral value falls faster than the loan amortises, loss severity rises over time, and a
higher PD can move default into earlier months that are still fully covered. ECL then falls,
which is correct arithmetic. The property is tested with constant collateral, where it always
holds, and a hand-worked test records the exception. PD sensitivities of a falling-collateral
book should be read with this in mind.

## Consequences
Each run costs one extra engine pass (about one second for 50,000 loans).
