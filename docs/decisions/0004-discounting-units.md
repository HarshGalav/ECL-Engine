# 0004 — Discount-rate units and one discounting path per LGD method

- Status: accepted
- Date: 2026-12-21

## Context
The prompt's ECL formula uses `EIR_monthly` without defining it, and says Stage 3 is
"discounted per recovery timing" although workout LGD is already discounted to the
default date. Double discounting would understate Stage 3 ECL.

## Decision
- `rate_monthly = (1 + eir_annual)^(1/12) − 1` (EIR is an effective annual rate).
- When `eir` is missing, it is derived from the contract rate, assumed nominal annual with
  monthly compounding: `eir_annual = (1 + rate/12)^12 − 1`. Each derivation is logged and
  counted in the manifest. (Fees are not on the tape; EIR excluding fees is a known
  simplification, assumption A-004.)
- Stages 1–2: losses at month t are discounted from the reporting date by `(1+r_m)^(-t)`.
  LGD (workout or collateral) is itself measured at the default date.
- Stage 3: ECL = EAD_now × LGD, where LGD is discounted to the default date; for loans
  already in default the "default date" is the reporting date for the remaining
  recovery period. No second discount factor is applied.

## References
Ind AS 109 B5.5.44 (discount at EIR); IFRS 9 B5.5.29.
