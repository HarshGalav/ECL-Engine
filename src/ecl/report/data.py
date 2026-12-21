"""Load a finished run folder into one object that every report writer reads.

Reports never recompute ECL: they show, cross-foot and format what the run wrote.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

import polars as pl

from ecl.audit.manifest import Manifest, read_manifest
from ecl.config import load_client_config
from ecl.config.models import ClientConfig
from ecl.errors import ReproducibilityError

BANNER = "UNVERIFIED REGULATORY INPUTS"


@dataclass(frozen=True)
class ReportData:
    run_dir: Path
    manifest: Manifest
    cfg: ClientConfig
    params: dict[str, Any]
    loans: pl.DataFrame

    @classmethod
    def load(cls, run_dir: Path) -> ReportData:
        out = run_dir / "outputs"
        if not (out / "parameters.json").is_file():
            raise ReproducibilityError(f"{run_dir} is not a completed run folder")
        return cls(
            run_dir,
            read_manifest(run_dir / "manifest.json"),
            load_client_config(run_dir / "config" / "client.yaml"),
            json.loads((out / "parameters.json").read_text(encoding="utf-8")),
            pl.read_parquet(out / "loans.parquet"),
        )

    def csv(self, name: str) -> pl.DataFrame | None:
        """Output CSV by relative name, or None when this run did not produce it."""
        for folder in ("outputs", "explain"):
            p = self.run_dir / folder / name
            if p.is_file() and p.stat().st_size > 1:
                return pl.read_csv(p, infer_schema_length=None)
        return None

    @property
    def totals(self) -> dict[str, int]:
        return {k: int(v) for k, v in self.params["totals"].items()}

    @cached_property
    def scenarios(self) -> dict[str, float]:
        return {k: float(v) for k, v in sorted(self.params["scenarios"].items())}

    @cached_property
    def waterfall(self) -> pl.DataFrame | None:
        return self.csv("waterfall.csv")

    @cached_property
    def waterfall_loans(self) -> pl.DataFrame | None:
        for folder in ("outputs", "explain"):
            p = self.run_dir / folder / "waterfall_loans.parquet"
            if p.is_file():
                return pl.read_parquet(p)
        return None

    @cached_property
    def curves(self) -> pl.DataFrame:
        """Full-horizon cumulative PD (scenario, segment, bucket, month)."""
        return pl.read_parquet(self.run_dir / "outputs" / "model_state" / "pd_curves_full.parquet")

    @cached_property
    def validation(self) -> dict[str, Any]:
        p = self.run_dir / "outputs" / "validation" / "summary.json"
        out: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
        return out

    @property
    def unverified(self) -> list[str]:
        return list(self.manifest.unverified_regulatory_inputs)

    @property
    def framework_label(self) -> str:
        return {
            "ind_as_nbfc": "Ind AS 109 (NBFC) with RBI IRACP comparison",
            "rbi_bank": "RBI ECL directions for banks (effective 1 April 2027)",
            "ifrs9": "IFRS 9",
        }[self.cfg.client.framework]

    def doc(self, name: str) -> str:
        p = self.run_dir / "config" / "docs" / name
        return p.read_text(encoding="utf-8") if p.is_file() else ""
