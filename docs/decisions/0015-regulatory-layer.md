# 0015 — IRACP comparison, prudential floors and overlays

- Status: accepted
- Date: 2026-12-22

## Decision
- **IRACP** (framework `ind_as_nbfc`): per-loan provision on outstanding principal net of
  write-offs, using the client's reported asset classification. Doubtful assets split into
  secured (up to realisable collateral value) and unsecured portions; realisable value =
  tape collateral value × (1 − LGD haircut) when `iracp_apply_collateral_haircut` is true
  (conservative default, TODO(verify)). Unknown classes are provided in full.
- **Impairment reserve** = max(0, IRACP total − Ind AS allowance total), where the Ind AS
  allowance includes overlays. The by-asset-class comparison is shown for disclosure; the
  appropriation is computed on the portfolio total (TODO(verify) against the RBI text).
- **Bank floors** (framework `rbi_bank`): floor = rate × gross carrying amount per
  product category × stage (Stage 1 and 2). `final = max(model, floor)` per group; the
  top-up is allocated to loans pro rata to gross carrying amount by the largest-remainder
  method, so loan amounts sum exactly to the group top-up. Stage 3 floors (NPA ageing)
  are not modelled yet: TODO(verify) whether the directions require them alongside ECL.
- **Overlays** are separate lines, never allocated into model ECL; each carries rationale,
  approver and approval date (validated in config).

## References
RBI SBR Master Direction (IRACP and impairment reserve; values TODO(verify));
RBI ECL directions for banks (floors; values TODO(verify)); BCBS (2015) principle 6
(overlays as documented judgement).
