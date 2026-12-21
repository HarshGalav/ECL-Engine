"""Synthetic loan-tape generator (``ecl synth``).

Simulates a book of vehicle, personal and gold loans month by month:

* Arrears follow a Markov chain over the number of overdue instalments ``m`` (0..3) with
  product-specific probabilities; the probability of missing an instalment is scaled by a
  macro multiplier ``exp(-beta * (gdp_growth - gdp_mean))`` and by the borrower's bureau
  score, so the forward-looking and scorecard models have a real signal to find.
* DPD is computed in actual days from the oldest unpaid due date, so DPD and asset
  classification are consistent by construction. Default (DPD > 90) is absorbing.
* Defaulted loans are written off after a lag; recovery cash flows (collateral sale for
  secured loans, borrower/settlement payments for unsecured) are generated with lags and
  collection costs, and truncated at the reporting date as a real recovery file would be.

Same parameters and seed give byte-identical files (tested).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.dates import month_end_from_index, month_index, quarter_label_from_index
from ecl.synthetic.macro import MacroPath, build_macro_history, build_scenarios
from ecl.synthetic.products import PRODUCTS, STATES, ProductSpec

F64 = NDArray[np.float64]
I64 = NDArray[np.int64]
B = NDArray[np.bool_]

DEFAULT_DPD = 90  # synthetic book: default when DPD > 90


@dataclass(frozen=True)
class SynthParams:
    n_loans: int = 50_000
    months: int = 36
    seed: int = 42
    end_date: date = date(2026, 12, 31)
    pre_months: int = 24
    macro_beta: float = 0.18
    score_beta: float = 1.0 / 60.0


@dataclass
class _Book:
    """Static loan attributes (one entry per loan)."""

    product: I64
    orig: I64
    term: I64
    amount: F64
    rate_m: F64
    emi: F64
    bullet: B
    due_day: I64
    score0: F64
    watch_prone: B
    borrower: I64
    state: I64
    eir_missing: B


def _draw_book(p: SynthParams, rng: np.random.Generator, t_total: int) -> _Book:
    n = p.n_loans
    mix = np.array([s.mix for s in PRODUCTS])
    product = rng.choice(len(PRODUCTS), size=n, p=mix / mix.sum()).astype(np.int64)
    orig = rng.integers(0, t_total, size=n).astype(np.int64)
    term = np.empty(n, np.int64)
    amount = np.empty(n)
    rate_a = np.empty(n)
    for k, spec in enumerate(PRODUCTS):
        idx = product == k
        cnt = int(idx.sum())
        lo, hi = spec.term_months
        term[idx] = rng.integers(lo // 6, hi // 6 + 1, size=cnt) * 6
        amount[idx] = np.round(rng.uniform(*spec.amount_inr, size=cnt), -3)
        rate_a[idx] = np.round(rng.uniform(*spec.rate_annual, size=cnt), 4)
    rate_m = rate_a / 12.0  # contract rate: nominal annual, monthly compounding
    bullet = np.array([PRODUCTS[k].bullet for k in product])
    annuity = amount * rate_m / (1.0 - (1.0 + rate_m) ** (-term))
    emi = np.round(np.where(bullet, amount * rate_m, annuity), 2)
    return _Book(
        product=product,
        orig=orig,
        term=term,
        amount=amount,
        rate_m=rate_m,
        emi=emi,
        bullet=bullet,
        due_day=rng.integers(1, 26, size=n).astype(np.int64),
        score0=np.clip(np.round(rng.normal(735, 45, size=n)), 300, 900),
        watch_prone=rng.random(n) < 0.3,
        borrower=rng.integers(0, int(n * 0.9), size=n).astype(np.int64),
        state=rng.integers(0, len(STATES), size=n).astype(np.int64),
        eir_missing=rng.random(n) < 0.1,
    )


def scheduled_balance(amount: F64, rate_m: F64, emi: F64, k: I64, bullet: B, term: I64) -> F64:
    """Principal outstanding after ``k`` instalments paid.

    Annuity: ``B_k = P(1+r)^k - EMI((1+r)^k - 1)/r``. Bullet: ``P`` until all paid.
    """
    k = np.minimum(k, term)
    g = (1.0 + rate_m) ** k
    annuity = np.maximum(amount * g - emi * (g - 1.0) / rate_m, 0.0)
    return np.where(bullet, np.where(k >= term, 0.0, amount), annuity)


def dpd_from_arrears(m: I64, t_abs: int, due_day: I64) -> I64:
    """Days past due at month-end ``t_abs`` given ``m`` unpaid instalments.

    Instalment for month j falls due on ``due_day`` of month j; the oldest unpaid one is
    month ``t_abs - m + 1``.
    """
    snap = month_end_from_index(t_abs)
    out = np.zeros(m.shape, np.int64)
    for mm in np.unique(m[m > 0]):
        oldest = month_end_from_index(t_abs - int(mm) + 1)
        base = (snap - oldest.replace(day=1)).days + 1
        sel = m == mm
        out[sel] = base - due_day[sel]
    return out


def _transition(m: I64, mats: list[F64], prod: I64, miss_mult: F64, u: F64) -> I64:
    """Next arrears count for non-defaulted loans: cure / -1 / stay / +1."""
    probs = np.empty((m.size, 4))
    for k in range(len(mats)):
        sel = prod == k
        probs[sel] = mats[k][np.minimum(m[sel], 3)]
    # Macro and score shocks scale only the entry into arrears (m = 0); later roll
    # probabilities are behavioural. Scaling every row would compound the shock.
    miss = np.where(m == 0, np.minimum(probs[:, 3] * miss_mult, 0.95), probs[:, 3])
    rest = probs[:, :3]
    rest_sum = rest.sum(axis=1)
    scale = np.where(rest_sum > 0, (1.0 - miss) / np.where(rest_sum > 0, rest_sum, 1.0), 0.0)
    rest = rest * scale[:, None]
    cum = np.cumsum(np.column_stack([rest, miss]), axis=1)
    choice = (u[:, None] > cum).sum(axis=1)
    nxt = np.select([choice == 0, choice == 1, choice == 2], [0, np.maximum(m - 1, 0), m], m + 1)
    return nxt.astype(np.int64)


@dataclass
class _State:
    m: I64
    paid: I64
    defaulted: B
    default_t: I64
    gone: B
    restructured: B
    restr_t: I64
    ead_default: F64
    accrued_default: F64


def simulate(
    p: SynthParams,
) -> tuple[pl.DataFrame, pl.DataFrame, MacroPath]:
    """Return (loan tape, recovery cash flows, macro history)."""
    ss = np.random.SeedSequence(p.seed)
    rng_book, rng_path, rng_rec, rng_macro = (np.random.default_rng(s) for s in ss.spawn(4))
    t_total = p.pre_months + p.months
    t0_abs = month_index(p.end_date) - t_total + 1
    macro = build_macro_history(t0_abs, t_total, rng_macro)
    book = _draw_book(p, rng_book, t_total)
    n = p.n_loans
    mats = [s.arrears_matrix() for s in PRODUCTS]
    st = _State(
        m=np.zeros(n, np.int64),
        paid=np.zeros(n, np.int64),
        defaulted=np.zeros(n, bool),
        default_t=np.full(n, -1, np.int64),
        gone=np.zeros(n, bool),
        restructured=np.zeros(n, bool),
        restr_t=np.full(n, -1, np.int64),
        ead_default=np.zeros(n),
        accrued_default=np.zeros(n),
    )
    wo_lag = rng_book.integers(12, 25, size=n)
    prepay_m = np.array([1 - (1 - PRODUCTS[k].prepay_annual) ** (1 / 12) for k in book.product])
    score_mult = np.exp(-(book.score0 - 735.0) * p.score_beta)
    frames: list[pl.DataFrame] = []
    for t in range(t_total):
        active = (book.orig <= t) & ~st.gone
        seasoned = active & (book.orig < t)
        miss_mult = macro.miss_multiplier(t, p.macro_beta) * score_mult
        _step(t, t0_abs, book, st, mats, seasoned, miss_mult, prepay_m, rng_path)
        active = (book.orig <= t) & ~st.gone
        write_off = active & st.defaulted & (t - st.default_t >= wo_lag)
        if t >= p.pre_months:
            frames.append(_snapshot(book, st, active, write_off, t, t0_abs, rng_path))
        st.gone |= write_off
    tape = pl.concat(frames).sort(["snapshot_date", "loan_id"])
    recoveries = _recoveries(book, st, t0_abs, p, rng_rec)
    return tape, recoveries, macro


def _step(
    t: int,
    t0_abs: int,
    book: _Book,
    st: _State,
    mats: list[F64],
    seasoned: B,
    miss_mult: F64,
    prepay_m: F64,
    rng: np.random.Generator,
) -> None:
    u = rng.random(book.product.size)
    u2 = rng.random(book.product.size)
    live = seasoned & ~st.defaulted
    idx = np.flatnonzero(live)
    new_m = _transition(st.m[idx], mats, book.product[idx], miss_mult[idx], u[idx])
    pays = np.maximum(st.m[idx] + 1 - new_m, 0)
    st.paid[idx] = np.minimum(st.paid[idx] + pays, book.term[idx])
    st.m[idx] = new_m
    # Restructuring: a few loans in SMA-1/2 are restructured (arrears capitalised).
    restr = live & (st.m >= 2) & (u2 < 0.01) & ~st.restructured
    st.m[restr] = 0
    st.restructured |= restr
    st.restr_t[restr] = t
    st.m[seasoned & st.defaulted] += 1
    # Default when DPD > 90 (absorbing).
    dpd = dpd_from_arrears(st.m, t0_abs + t, book.due_day)
    newly = live & ~st.defaulted & (dpd > DEFAULT_DPD)
    bal = scheduled_balance(book.amount, book.rate_m, book.emi, st.paid, book.bullet, book.term)
    st.defaulted |= newly
    st.default_t[newly] = t
    st.ead_default[newly] = bal[newly]
    st.accrued_default[newly] = (bal * book.rate_m * st.m)[newly]
    # Closures: prepayment (current loans) and maturity with nothing overdue.
    elapsed = t - book.orig
    prepaid = live & (st.m == 0) & (u2 > 1 - prepay_m) & ~newly
    matured = live & (st.m == 0) & (elapsed >= book.term) & ~newly
    st.gone |= prepaid | matured


def _classification(dpd: I64, defaulted: B, months_npa: I64) -> NDArray[np.str_]:
    conds = [
        defaulted & (months_npa > 48),
        defaulted & (months_npa > 24),
        defaulted & (months_npa > 12),
        defaulted,
        dpd > 60,
        dpd > 30,
        dpd > 0,
    ]
    labels = ["Doubtful-3", "Doubtful-2", "Doubtful-1", "Substandard", "SMA-2", "SMA-1", "SMA-0"]
    return np.select(conds, labels, "Standard")


def _snapshot(
    book: _Book,
    st: _State,
    active: B,
    write_off: B,
    t: int,
    t0_abs: int,
    rng: np.random.Generator,
) -> pl.DataFrame:
    t_abs = t0_abs + t
    idx = np.flatnonzero(active)
    snap = month_end_from_index(t_abs)
    m = st.m[idx]
    dpd = dpd_from_arrears(m, t_abs, book.due_day[idx])
    prod = book.product[idx]
    bal = scheduled_balance(
        book.amount[idx],
        book.rate_m[idx],
        book.emi[idx],
        st.paid[idx],
        book.bullet[idx],
        book.term[idx],
    )
    defaulted = st.defaulted[idx]
    bal = np.where(defaulted, st.ead_default[idx], bal)
    accrued = np.where(defaulted, st.accrued_default[idx], bal * book.rate_m[idx] * m)
    months_npa = np.where(defaulted, t - st.default_t[idx], 0)
    secured = np.array([PRODUCTS[k].secured for k in prod])
    coll_val = _collateral_value(book, idx, t)
    score_cur = np.clip(
        book.score0[idx]
        - 30 * np.minimum(m, 6)
        - 40 * st.restructured[idx]
        + np.round(rng.normal(0, 8, size=idx.size)),
        300,
        900,
    )
    rate_a = book.rate_m[idx] * 12
    eir = np.round((1 + book.rate_m[idx]) ** 12 - 1 + 0.003, 6)
    restr_dates = [
        month_end_from_index(t0_abs + int(r)) if r >= 0 else None for r in st.restr_t[idx]
    ]
    return pl.DataFrame(
        {
            "snapshot_date": [snap] * idx.size,
            "loan_id": [f"L{i:07d}" for i in idx],
            "borrower_id": [f"B{b:07d}" for b in book.borrower[idx]],
            "product": [PRODUCTS[k].name for k in prod],
            "secured_flag": secured,
            "collateral_type": [PRODUCTS[k].collateral_type for k in prod],
            "sanction_date": [month_end_from_index(t0_abs + int(o)) for o in book.orig[idx]],
            "maturity_date": [
                month_end_from_index(t0_abs + int(o) + int(tm))
                for o, tm in zip(book.orig[idx], book.term[idx], strict=True)
            ],
            "sanctioned_amount": book.amount[idx],
            "outstanding_principal": np.round(bal, 2),
            "accrued_interest": np.round(accrued, 2),
            "interest_rate": np.round(rate_a, 4),
            "eir": np.where(book.eir_missing[idx], np.nan, eir),
            "emi": book.emi[idx],
            "repayment_frequency": ["monthly"] * idx.size,
            "dpd": dpd,
            "asset_classification": _classification(dpd, defaulted, months_npa),
            "restructured_flag": st.restructured[idx],
            "restructure_date": restr_dates,
            "poci_flag": np.zeros(idx.size, bool),
            "write_off_flag": write_off[idx],
            "write_off_amount": np.where(write_off[idx], np.round(bal, 2), 0.0),
            "collateral_value": np.where(secured, np.round(coll_val, 2), np.nan),
            "collateral_valuation_date": [snap if s else None for s in secured],
            "bureau_score_origination": book.score0[idx].astype(np.int64),
            "bureau_score_current": score_cur.astype(np.int64),
            "watchlist_flag": book.watch_prone[idx] & (m >= 2) & ~defaulted,
            "state": [STATES[s] for s in book.state[idx]],
            "branch": [
                f"BR{(s * 7 + b) % 40:03d}" for s, b in zip(book.state[idx], idx, strict=True)
            ],
        }
    ).with_columns(
        pl.col("eir").fill_nan(None),
        pl.col("collateral_value").fill_nan(None),
        pl.col("restructure_date").cast(pl.Date),
        pl.col("collateral_valuation_date").cast(pl.Date),
    )


def _collateral_value(book: _Book, idx: I64, t: int) -> F64:
    out = np.full(idx.size, np.nan)
    age_y = (t - book.orig[idx]) / 12.0
    for k, spec in enumerate(PRODUCTS):
        if not spec.secured:
            continue
        sel = book.product[idx] == k
        start = book.amount[idx][sel] / spec.ltv
        out[sel] = start * (1 - spec.collateral_depreciation_annual) ** age_y[sel]
    return out


def _recoveries(
    book: _Book, st: _State, t0_abs: int, p: SynthParams, rng: np.random.Generator
) -> pl.DataFrame:
    rows: dict[str, list[object]] = {
        "loan_id": [],
        "default_date": [],
        "cashflow_date": [],
        "amount": [],
        "source": [],
        "collection_cost": [],
    }
    t_end = p.pre_months + p.months - 1
    for i in np.flatnonzero(st.defaulted):
        spec: ProductSpec = PRODUCTS[book.product[i]]
        dt = int(st.default_t[i])
        ead = st.ead_default[i] + st.accrued_default[i]
        flows = _loan_recovery_flows(spec, book, int(i), dt, ead, rng)
        ddate = month_end_from_index(t0_abs + dt)
        for lag, amt, src in flows:
            if dt + lag > t_end or amt <= 0:
                continue  # not yet observed at the reporting date
            cost = amt * rng.uniform(*spec.collection_cost_pct)
            cf_date = month_end_from_index(t0_abs + dt + lag) - timedelta(
                days=int(rng.integers(0, 20))
            )
            rows["loan_id"].append(f"L{i:07d}")
            rows["default_date"].append(ddate)
            rows["cashflow_date"].append(cf_date)
            rows["amount"].append(round(float(amt), 2))
            rows["source"].append(src)
            rows["collection_cost"].append(round(float(cost), 2))
    df = pl.DataFrame(
        rows,
        schema={
            "loan_id": pl.String,
            "default_date": pl.Date,
            "cashflow_date": pl.Date,
            "amount": pl.Float64,
            "source": pl.String,
            "collection_cost": pl.Float64,
        },
    )
    return df.sort(["loan_id", "cashflow_date", "source"])


def _loan_recovery_flows(
    spec: ProductSpec, book: _Book, i: int, dt: int, ead: float, rng: np.random.Generator
) -> list[tuple[int, float, str]]:
    if spec.secured:
        lag = int(rng.integers(spec.recovery_lag_months[0], spec.recovery_lag_months[1] + 1))
        age_y = (dt + lag - book.orig[i]) / 12.0
        coll = book.amount[i] / spec.ltv * (1 - spec.collateral_depreciation_annual) ** age_y
        sale = coll * (1 - rng.uniform(*spec.collateral_sale_haircut))
        flows = [(lag, min(sale, ead), "collateral")]
        if rng.random() < 0.3:
            flows.append((max(1, lag - 2), ead * rng.uniform(0.01, 0.05), "borrower"))
        return flows
    frac = rng.beta(*spec.unsecured_recovery_beta)
    n_pay = int(rng.integers(1, 7))
    lags = np.sort(
        rng.integers(spec.recovery_lag_months[0], spec.recovery_lag_months[1] + 1, n_pay)
    )
    weights = rng.dirichlet(np.ones(n_pay))
    src = "settlement" if rng.random() < 0.25 else "borrower"
    return [(int(lg), ead * frac * w, src) for lg, w in zip(lags, weights, strict=True)]


def generate(p: SynthParams, out_dir: Path) -> dict[str, Path]:
    """Simulate and write the four synthetic input files to ``out_dir``."""
    t0_abs = month_index(p.end_date) - (p.pre_months + p.months) + 1
    tape, recoveries, macro = simulate(p)
    out_dir.mkdir(parents=True, exist_ok=True)
    window_start = t0_abs + p.pre_months
    hist = macro.history_frame().filter(pl.col("quarter") >= quarter_label_from_index(window_start))
    scen = build_scenarios(month_index(p.end_date) + 1, macro)
    paths = {
        "loan_tape": out_dir / "loan_tape.parquet",
        "recoveries": out_dir / "recoveries.csv",
        "macro_history": out_dir / "macro_history.csv",
        "macro_scenarios": out_dir / "macro_scenarios.csv",
    }
    tape.write_parquet(paths["loan_tape"], compression="zstd", statistics=False)
    recoveries.write_csv(paths["recoveries"])
    hist.write_csv(paths["macro_history"], float_precision=4)
    scen.write_csv(paths["macro_scenarios"], float_precision=4)
    return paths
