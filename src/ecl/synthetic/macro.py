"""Synthetic macro history and scenario projections (percent units, quarterly).

The history contains a growth shock part-way through the observation window so that
default rates have a macro signal for the forward-looking model to estimate.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import polars as pl
from numpy.typing import NDArray

from ecl.dates import quarter_label_from_index

GDP_MEAN = 6.5
SCENARIO_WEIGHTS = {"base": 0.60, "upside": 0.15, "downside": 0.25}  # synthetic only


@dataclass(frozen=True)
class MacroPath:
    """Quarterly macro path aligned to simulation months ``t = 0..t_total-1``."""

    t0_abs: int
    quarters: tuple[str, ...]
    gdp: NDArray[np.float64]
    cpi: NDArray[np.float64]
    repo: NDArray[np.float64]

    def quarter_pos(self, t: int) -> int:
        return self.quarters.index(quarter_label_from_index(self.t0_abs + t))

    def miss_multiplier(self, t: int, beta: float) -> float:
        """Scale on the monthly probability of missing an instalment."""
        return float(np.exp(-beta * (self.gdp[self.quarter_pos(t)] - GDP_MEAN)))

    def history_frame(self) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "quarter": list(self.quarters),
                "real_gdp_growth": np.round(self.gdp, 4),
                "cpi_inflation": np.round(self.cpi, 4),
                "repo_rate": np.round(self.repo, 4),
            }
        )


def build_macro_history(t0_abs: int, t_total: int, rng: np.random.Generator) -> MacroPath:
    quarters: list[str] = []
    for t in range(t_total):
        q = quarter_label_from_index(t0_abs + t)
        if not quarters or quarters[-1] != q:
            quarters.append(q)
    nq = len(quarters)
    shock = np.zeros(nq)
    centre = int(nq * 0.6)  # inside the observed window
    shock[max(centre - 1, 0) : centre + 2] = [-2.5, -4.5, -2.0][
        : len(shock[max(centre - 1, 0) : centre + 2])
    ]
    noise = np.zeros(nq)
    for i in range(nq):
        noise[i] = (0.5 * noise[i - 1] if i else 0.0) + rng.normal(0, 0.6)
    gdp = GDP_MEAN + noise + shock
    cpi = 5.0 + 0.4 * rng.standard_normal(nq).cumsum() * 0.3 - 0.3 * shock
    repo = 6.25 + 0.25 * np.round((cpi - 5.0) / 0.5)
    return MacroPath(t0_abs, tuple(quarters), gdp, cpi, repo)


def build_scenarios(
    first_proj_month_abs: int, hist: MacroPath, n_quarters: int = 12
) -> pl.DataFrame:
    """Base / upside / downside projections for ``n_quarters`` from the reporting date."""
    quarters = [quarter_label_from_index(first_proj_month_abs + 3 * i) for i in range(n_quarters)]
    k = np.arange(n_quarters)
    last_gdp = float(hist.gdp[-1])
    fade = np.exp(-k / 3.0)
    paths = {
        "base": GDP_MEAN + (last_gdp - GDP_MEAN) * fade,
        "upside": GDP_MEAN + 1.0 + (last_gdp - GDP_MEAN - 1.0) * fade,
        "downside": GDP_MEAN - 1.0 - 3.0 * np.exp(-((k - 2) ** 2) / 6.0),
    }
    rows: list[pl.DataFrame] = []
    for name, gdp in paths.items():
        cpi = 4.8 + 0.15 * (GDP_MEAN - gdp)
        repo = 6.25 + 0.25 * np.round((cpi - 5.0) / 0.5)
        rows.append(
            pl.DataFrame(
                {
                    "scenario": [name] * n_quarters,
                    "quarter": quarters,
                    "real_gdp_growth": np.round(gdp, 4),
                    "cpi_inflation": np.round(cpi, 4),
                    "repo_rate": np.round(repo, 4),
                    "weight": [SCENARIO_WEIGHTS[name]] * n_quarters,
                }
            )
        )
    return pl.concat(rows)
