# Expected Credit Loss explained (no finance background needed)

This guide explains the ideas behind the engine: what problem it solves, what each number
means and why it is calculated the way it is. It assumes no knowledge of banking or
accounting. Each idea is followed by a small worked example. For how the code implements
these ideas, see [HOW_IT_WORKS.md](HOW_IT_WORKS.md).

> **About the numbers in this guide.** Worked examples use round, made-up figures. Where a
> result from the engine is quoted, it comes from **synthetic (made-up) data**, not a real
> lender. Regulatory rates mentioned in the engine are placeholders that have not yet been
> checked against the RBI text.

---

## Part 1. The problem

### 1.1 Lenders lose some money on loans, and they know it in advance

A lender (a bank or a non-bank finance company, NBFC) gives out thousands of loans. Most
borrowers repay in full. Some will not: they lose a job, a business fails, a vehicle is
crashed. No one knows *which* borrowers will fail, but from experience the lender knows that
*some* will.

Suppose a lender has 10,000 personal loans of ₹1 lakh each (₹100 crore in total). If history
says about 2 in 100 borrowers stop paying each year, and the lender recovers about 60% of
what those borrowers owed, then the lender should expect to lose about

```
10,000 loans × 2% fail × ₹1,00,000 owed × 40% not recovered = ₹80 lakh in the next year
```

That ₹80 lakh is not a loss that has happened yet. It is a loss the lender **expects**.

### 1.2 Why accounting rules make lenders book it now

A company's accounts must show a fair picture of what it owns. A loan book of ₹100 crore,
of which ₹80 lakh is expected to be lost, is not really worth ₹100 crore. So accounting
standards require the lender to set aside an amount, called a **loss allowance** (or
*provision*), and report the loans net of it:

```
Gross loans                ₹100.00 crore
Less: loss allowance        ₹0.80 crore
Net loans                   ₹99.20 crore
```

When the allowance goes up, the increase is an expense in the profit and loss account
(it reduces profit); when it goes down, profit increases. This is why the number matters so
much: it directly changes reported profit and capital.

### 1.3 "Incurred" versus "expected" loss

Older rules only allowed a provision once there was evidence of a loss, for example a
borrower who had already stopped paying (an **incurred loss** model). The 2008 financial
crisis showed this was too little, too late: banks kept losses off the books until they
were large.

The newer standards, **IFRS 9** internationally and its Indian equivalent **Ind AS 109**,
switched to an **expected credit loss (ECL)** model: provide for losses you expect, using
history, current conditions *and forecasts of the economy*, before a borrower defaults.

### 1.4 Who must follow which rules in India

| Lender | Rule the engine supports |
| --- | --- |
| NBFCs, housing finance companies (HFCs), asset reconstruction companies (ARCs) | **Ind AS 109** (already in force), plus RBI's older provisioning norms (**IRACP**) as a comparison |
| Scheduled commercial banks | RBI's **ECL directions for banks**, which start on 1 April 2027 and add minimum provision floors |
| Anyone reporting internationally | **IFRS 9** |

The maths is the same; the differences (floors, comparisons, disclosure formats) are switched
on by the `framework` setting in the client configuration.

---

## Part 2. The core formula

### 2.1 ECL = PD × LGD × EAD

For one loan, over one period:

| Term | Question it answers | Example |
| --- | --- | --- |
| **PD**, probability of default | How likely is the borrower to stop paying? | 2% |
| **LGD**, loss given default | If they stop paying, what share of the money owed is lost after recoveries? | 40% |
| **EAD**, exposure at default | How much will they owe at the moment they stop paying? | ₹1,00,000 |

```
ECL = 2% × 40% × ₹1,00,000 = ₹800
```

Do this for every loan and add up: that is the loss allowance.

### 2.2 Adding time: months, shrinking balances and discounting

Real loans last years, and each of the three numbers changes over time:

- **PD** differs month by month (we need the chance of defaulting *in* month 7, not just "at
  some point").
- **EAD** shrinks as the borrower repays instalments.
- A rupee lost in three years' time is worth less than a rupee lost today, because money
  today could earn interest meanwhile. So future losses are **discounted**: divided by
  (1 + interest rate) for each year away. The rate used is the loan's own **effective
  interest rate (EIR)**: its true yearly rate after compounding.

So the full formula sums over future months *t*:

```
ECL = Σ over months t of:  PD_marginal(t) × LGD(t) × EAD(t) × discount factor(t)
```

**Worked example.** A 3-year loan of ₹1,00,000, in yearly steps for simplicity, EIR 10%,
LGD 40%:

| Year | Chance of defaulting in that year | Balance owed then | Discount factor | Expected loss |
| --- | --- | --- | --- | --- |
| 1 | 3.0% | ₹1,00,000 | 1 / 1.10 = 0.909 | 3% × 40% × 1,00,000 × 0.909 = **₹1,091** |
| 2 | 2.5% | ₹67,000 | 1 / 1.21 = 0.826 | 2.5% × 40% × 67,000 × 0.826 = **₹554** |
| 3 | 2.0% | ₹34,000 | 1 / 1.331 = 0.751 | 2% × 40% × 34,000 × 0.751 = **₹204** |
| | | | **Lifetime ECL** | **₹1,849** |
| | | | **12-month ECL** (year 1 only) | **₹1,091** |

Which of these two numbers is booked depends on the loan's **stage** (Part 3).

The engine works in months, not years, and also allows for borrowers **prepaying** (paying
the loan off early): a loan that has been prepaid can no longer default, so each month's
loss is multiplied by the chance the loan is still alive.

### 2.3 Scenarios: the future is uncertain, so average over several

The economy affects defaults: in a recession more people lose jobs and fail to pay. The
standards require ECL to reflect **forward-looking information**, and to be an **unbiased,
probability-weighted** amount. So the engine calculates ECL under several economic
scenarios and takes a weighted average:

| Scenario | Weight | ECL |
| --- | --- | --- |
| Base (most likely) | 60% | ₹100 |
| Upside (better economy) | 15% | ₹70 |
| Downside (recession) | 25% | ₹180 |
| **Weighted ECL** | | 0.60×100 + 0.15×70 + 0.25×180 = **₹115.5** |

The weighted answer (₹115.5) is higher than the base case (₹100), because bad outcomes hurt
more than good outcomes help. That is why the standards insist on several scenarios rather
than just the most likely one.

---

## Part 3. Stages: how much of the future to count

### 3.1 The three stages

Ind AS 109 / IFRS 9 sort every loan into one of three stages:

| Stage | Meaning | ECL booked |
| --- | --- | --- |
| **Stage 1** | Performing; credit risk has *not* increased much since the loan was given | **12-month ECL**: losses from defaults in the next 12 months only |
| **Stage 2** | Credit risk has **increased significantly** since the loan was given, but the borrower has not defaulted | **Lifetime ECL**: losses from defaults at any time until maturity |
| **Stage 3** | **Credit-impaired**: the borrower has defaulted | Lifetime loss on a loan that has already defaulted: roughly **balance owed × LGD** |

In the example of 2.2: in Stage 1 the allowance is ₹1,091; if the loan moved to Stage 2 it
would jump to ₹1,849. This "cliff" is deliberate: it forces lenders to recognise deterioration
early.

Results from the engine on synthetic data show how different the stages are. **Coverage** is
the allowance as a percentage of the balance owed:

| Stage | Coverage (synthetic data) |
| --- | --- |
| Stage 1 | 0.47% |
| Stage 2 | 3.13% |
| Stage 3 | 49.98% |

### 3.2 What counts as "default"?

Banks measure lateness in **days past due (DPD)**: how many days a payment is overdue.
RBI treats a loan as a **non-performing asset (NPA)** when payment is overdue for **more
than 90 days**. The engine uses the same rule by default (`DPD > 90`, configurable), and also
treats as defaulted:

- loans classified as NPA (Substandard, Doubtful or Loss) in the lender's books,
- loans **restructured** because the borrower was in difficulty (terms eased so they could
  keep paying), for a period after the restructuring,
- loans **written off** (removed from the books as unrecoverable).

### 3.3 What counts as a "significant increase in credit risk" (SICR)?

A loan moves to Stage 2 if any configured trigger fires:

- **More than 30 days past due.** The standards presume risk has increased significantly by
  then (a "backstop": it can be argued against, but the engine uses it).
- **Lifetime PD test.** The loan's chance of defaulting over its remaining life is compared
  with what it was expected to be when the loan was given. If it has risen by more than a
  relative *and* an absolute threshold (e.g. doubled and up by at least 0.5 percentage
  points), it is Stage 2. Lenders rarely store the original PD, so the engine reconstructs
  it as "a performing loan of the same type and remaining term" (an assumption, recorded in
  the assumptions register).
- **Recent early lateness**: classified SMA-1 or SMA-2 (31–90 days late) at any month-end in
  the last 12 months.
- **Bureau score drop**: the borrower's credit score fell by 50 points or more since the loan
  was given.
- **Watchlist or restructuring flags**, if the lender marks loans that way.

### 3.4 Moving back: cure and probation

A loan that catches up on payments doesn't jump straight back to Stage 1. It must stay
current for a **probation period** (configurable; the template uses 6 months from Stage 3 to
Stage 2, then another 3 months from Stage 2 to Stage 1). This avoids loans bouncing between stages every month.

### 3.5 Special cases

- **POCI** (*purchased or originated credit-impaired*): loans bought or given out already in
  default, for example by an asset reconstruction company buying bad loans cheaply. They
  always use lifetime ECL and are discounted at a *credit-adjusted* EIR.
- **Credit lines** (credit cards, overdrafts): the borrower can draw more before defaulting.
  EAD includes part of the unused limit, given by a **credit conversion factor (CCF)**, e.g.
  a CCF of 50% on ₹20,000 unused adds ₹10,000.

---

## Part 4. Estimating each ingredient

### 4.1 PD: roll rates (how loans move between "lateness buckets")

The engine groups each loan, each month, into a **DPD bucket**:

| Bucket | Days past due |
| --- | --- |
| Current | 0 |
| 1–30 | 1 to 30 |
| 31–60 | 31 to 60 |
| 61–90 | 61 to 90 |
| Default | more than 90 (once here, the loan stays: an "absorbing" state) |

From 36 months of history it counts how loans moved from one bucket to another in a month.
Dividing by the number of loans in the starting bucket gives a **transition matrix**: the
chance of moving from each bucket to each other bucket next month. This is a **Markov chain**:
next month depends only on this month's bucket.

**Worked example** with three buckets (simplified):

| From \ To | Current | 30+ late | Default |
| --- | --- | --- | --- |
| Current | 97.0% | 2.5% | 0.5% |
| 30+ late | 40.0% | 35.0% | 25.0% |
| Default | 0% | 0% | 100% |

For a loan that is current today:

- Chance of default **by month 1** = 0.5%.
- Chance of default **by month 2** = already defaulted (0.5%) + still current then defaults
  (97% × 0.5%) + late then defaults (2.5% × 25%) = 0.5% + 0.485% + 0.625% = **1.61%**.

Repeating this (multiplying the matrix by itself) gives the **cumulative PD** for every month
up to 30 years. The difference between consecutive months is the **marginal PD**: the
chance of defaulting *in* that month, which is what goes into the formula in 2.2.

Why roll rates? They are transparent: every number can be traced to a count of loans in a
table. Regulators and auditors prefer such "glass-box" methods for the booked number.

Each **segment** (vehicle loans, personal loans, gold loans…) gets its own matrix, because
their behaviour differs. A segment with too few defaults to estimate reliably borrows the
numbers of a broader parent segment.

### 4.2 Forward-looking adjustment: linking defaults to the economy

The roll-rate matrix reflects the average of the past 36 months. To look forward:

1. The engine fits a simple statistical model (**logistic regression**) of past quarterly
   default rates against economic **drivers**: GDP growth, inflation, the RBI repo rate.
   Each driver must move defaults in the sensible direction (e.g. higher GDP growth → fewer
   defaults), or it is dropped.
2. Each scenario gives future values of the drivers. The model turns them into a
   **multiplier** on default rates (e.g. downside: defaults 1.4× normal).
3. The multiplier applies for a forecast period (default 3 years), then fades back to the
   long-run average over a further period. Nobody can forecast the economy 20 years ahead, so
   long-term PDs revert to the **through-the-cycle (TTC)** average.

With only 12 quarters of history the fit is imprecise, and the engine says so in its
warnings. An alternative single-factor model (**Vasicek**) is available.

A **PD floor** (a minimum PD, e.g. 0.03% a year) prevents a segment with no recent defaults
from getting zero ECL.

### 4.3 LGD: how much is lost once a borrower defaults

Two methods:

- **Workout LGD.** Look at past defaulted loans whose recovery period (24 months by default)
  is complete. Add up what was recovered, minus collection costs, discounted back to the
  default date. LGD = 1 − recovered ÷ amount owed at default.

  Example: owed ₹1,00,000 at default; recovered ₹50,000 after a year (worth ₹45,500 at the
  default date, after discounting), collection cost ₹5,000 → LGD = 1 − (45,500 − 5,000) ÷
  1,00,000 ≈ **59.5%**.

- **Collateral LGD.** For secured loans (vehicles, gold, property), estimate what the
  collateral would sell for: current value, falling at a yearly rate (e.g. vehicles lose
  ~15% a year), minus a **haircut** (forced-sale discount) and recovery costs, discounted for
  the time it takes to sell. The loss is whatever is owed beyond that.

If there aren't enough completed defaults (fewer than 30), a **regulatory backstop LGD**
from the configuration is used, and the report says so.

### 4.4 EAD: how much will be owed when default happens

For instalment loans, EAD follows the repayment schedule (an **amortisation schedule**:
each EMI pays interest first and the rest reduces the balance), plus interest accrued but
not yet paid. For credit lines, add the CCF share of the unused limit.

**A known simplification.** The schedule assumes the borrower keeps paying until the month
they default. In reality, by the time a loan is 91+ days late, the borrower has already
missed 3–4 instalments, so they owe more. On synthetic data the actual balance at default
was about 15% higher than the schedule. Whether to change this is an open decision for the
product owner, because it would raise the reported number.

---

## Part 5. The regulatory layer in India

### 5.1 IRACP: the older RBI rules

Before Ind AS, RBI's **Income Recognition, Asset Classification and Provisioning (IRACP)**
norms set fixed provision percentages by asset class: a small percentage on standard loans,
higher on Substandard, Doubtful and Loss assets. NBFCs on Ind AS must still compute the IRACP
amount and compare it with ECL.

### 5.2 Impairment reserve

If the IRACP amount is **higher** than the ECL allowance, RBI requires the difference to be
set aside from profit into an **impairment reserve**. It isn't an expense in the profit and
loss account, but it can't be paid out as dividends. The engine computes the comparison and
the reserve. (The exact rule is among the items marked for verification against the RBI
text.)

### 5.3 RBI bank floors (from April 2027)

For banks, the RBI directions set **minimum provision rates** by type of exposure and stage.
If the model ECL is below the floor, a **floor top-up** is added. The engine reports three
figures: model ECL, floor top-up and final ECL.

### 5.4 Management overlays

Models can miss things that just happened (a flood in one state, a new regulation). Lenders
add **overlays**: explicit adjustments with a written reason and an approver. The engine
never hides them inside the model; each is a separate labelled line.

### 5.5 Placeholders until verified

All rates and floors sit in `configs/regulatory/*.yaml` with the source paragraph and
`verified: false`. Until a person checks them against the RBI text, every report carries a
red **"UNVERIFIED REGULATORY INPUTS"** banner.

---

## Part 6. Explaining the number

### 6.1 Movement waterfall: why did ECL change since last quarter?

Boards and auditors want to know *why* the allowance moved. The engine re-computes ECL in a
fixed order, changing one thing at a time, so every rupee of change is attributed:

```
Opening ECL (last quarter)                     ₹24.33 crore
+ New loans given out
− Loans repaid or closed
± Loans moving between stages
− Write-offs
± Balances shrinking and loans ageing
± Changes in PD, LGD, EAD parameters
± Changes in economic scenarios
± Floor top-ups and overlays
= Closing ECL (this quarter)                   ₹23.04 crore
```

(Opening and closing are from a synthetic-data run.) The steps add up to the closing figure
exactly, to the paisa.

### 6.2 Sensitivity: how much does the answer depend on assumptions?

The engine re-runs with one input changed at a time: PD ±10%, LGD ±10%, 100% weight on each
scenario, and different Stage 2 thresholds. This shows which assumptions matter most.

---

## Part 7. Checking that the model works (validation)

| Check | Question | How to read it |
| --- | --- | --- |
| **Backtest** | A year ago the model predicted N defaults in the next 12 months; how many happened? | Synthetic data: 531 predicted, 520 actual |
| **AUC / Gini** | Does the model rank risky loans above safe ones? | AUC 0.5 = coin toss, 1.0 = perfect. Gini = 2 × AUC − 1. Credit models often score Gini 0.4–0.7 |
| **Calibration** | Within each group, is the predicted default rate close to the observed rate? | The **Jeffreys test** flags groups where the model clearly *under*-predicts |
| **PSI** (population stability index) | Has the mix of loans changed since the model was built? | Common rule of thumb: below 0.1 stable; 0.1–0.25 watch; above 0.25 investigate |
| **Staging quality** | Did loans that defaulted spend time in Stage 2 first? | Many defaults straight from Stage 1 means staging triggers are too slow |

### Challenger models

The engine can also fit more sophisticated models (a **scorecard** using bureau credit
scores, and **gradient boosting**, a machine-learning method) and compare how well they rank
risk. These are **challengers only**: they help question the main model but never set the
booked number, because they are harder to explain and audit. On synthetic data the challengers
ranked risk better (Gini about 0.59 vs 0.42), but that is because the synthetic data was
generated with a strong bureau-score effect. It says nothing about a real portfolio.

---

## Part 8. Why the engine is built the way it is

| Requirement | Why it matters in finance |
| --- | --- |
| **Reproducible to the rupee** | Auditors must be able to re-perform the calculation. The same inputs always give byte-identical outputs, and `ecl verify` proves it. |
| **Audit manifest** | Records exactly which data, settings and code version produced the number, and who signed off. |
| **Glass-box models** | Every number can be traced to a table; regulators expect explainable methods for the booked number. |
| **No personal data** | ECL needs balances and payment status, not names or ID numbers. |
| **No AI-generated numbers** | Language models may draft wording, but every number comes from tested code. |
| **Assumptions register and ADRs** | Every judgement call is written down with its reason, for the methodology document and the auditor. |

---

## Glossary

| Term | Meaning |
| --- | --- |
| **Allowance / provision** | Amount set aside for expected losses; reduces the reported value of loans |
| **Amortisation** | Paying a loan down over time through instalments |
| **ARC** | Asset reconstruction company: buys bad loans from banks to recover them |
| **Backstop** | A rule that applies regardless of the model (e.g. 30 DPD → Stage 2) |
| **Bureau score** | Credit score from a credit bureau (e.g. CIBIL), higher = safer |
| **CCF** | Credit conversion factor: share of an unused credit limit expected to be drawn before default |
| **Coverage ratio** | Allowance ÷ balance owed, as a percentage |
| **Cumulative PD** | Chance of defaulting at any time up to a given month |
| **Default** | Borrower has stopped paying (here: more than 90 days late, NPA, restructured-impaired or written off) |
| **Discounting** | Converting a future amount to today's value |
| **DPD** | Days past due: how late a payment is |
| **EAD** | Exposure at default: amount owed when default happens |
| **ECL** | Expected credit loss: probability-weighted loss the lender expects |
| **EIR** | Effective interest rate: true annual rate of a loan including compounding |
| **EMI** | Equated monthly instalment |
| **Haircut** | Discount applied to collateral value for a forced sale |
| **HFC** | Housing finance company |
| **IFRS 9 / Ind AS 109** | International / Indian accounting standards for financial instruments, including ECL |
| **Impairment reserve** | Amount set aside from profit when IRACP provision exceeds ECL (NBFCs) |
| **IRACP** | RBI's Income Recognition, Asset Classification and Provisioning norms |
| **LGD** | Loss given default: share of the amount owed that is lost after recoveries |
| **Lifetime ECL** | Expected loss from defaults at any time until maturity |
| **Marginal PD** | Chance of defaulting in one specific month |
| **Markov chain** | Model where next month's state depends only on this month's state |
| **NBFC** | Non-banking financial company: lends but is not a bank |
| **NPA** | Non-performing asset: loan overdue more than 90 days (RBI) |
| **Overlay** | Explicit management adjustment to the model result, with reason and approver |
| **PD** | Probability of default |
| **POCI** | Purchased or originated credit-impaired loan |
| **Prepayment** | Borrower repaying early |
| **Restructuring** | Changing loan terms because the borrower is in difficulty |
| **Roll rate** | Share of loans moving from one DPD bucket to another in a month |
| **Scenario** | A possible path of the economy (base, upside, downside) with a weight |
| **Segment** | Group of similar loans modelled together |
| **SICR** | Significant increase in credit risk: the Stage 2 test |
| **SMA** | Special mention account: RBI's early-warning classes for 1–90 DPD (SMA-0, -1, -2) |
| **Stage 1 / 2 / 3** | Performing / significantly deteriorated / credit-impaired |
| **TTC** | Through-the-cycle: average over good and bad economic times |
| **Write-off** | Removing a loan from the books as unrecoverable |
