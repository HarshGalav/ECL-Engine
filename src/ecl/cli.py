"""Command-line entry points (``ecl ...``)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from ecl.errors import EclError, ReproducibilityError
from ecl.logging import configure_logging, get_logger

app = typer.Typer(
    name="ecl",
    help="Audit-grade Expected Credit Loss engine (Ind AS 109 / RBI ECL / IFRS 9).",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
log = get_logger(__name__)


def _fail(exc: EclError) -> None:
    typer.secho(f"ERROR: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=2) from exc


@app.callback()
def _main(
    log_level: Annotated[str, typer.Option(help="DEBUG, INFO, WARNING or ERROR")] = "INFO",
) -> None:
    configure_logging(log_level)


@app.command()
def synth(
    loans: Annotated[int, typer.Option(min=10, help="Number of loans to simulate")] = 50_000,
    months: Annotated[int, typer.Option(min=6, help="Month-end snapshots in the tape")] = 36,
    seed: Annotated[int, typer.Option(help="Random seed (logged)")] = 42,
    end_date: Annotated[str, typer.Option(help="Last snapshot (month-end, YYYY-MM-DD)")] = (
        "2026-12-31"
    ),
    out: Annotated[Path, typer.Option(help="Output folder")] = Path("data/synthetic"),
) -> None:
    """Generate a synthetic loan tape, recovery file, macro history and scenarios."""
    from ecl.audit.hashing import sha256_file
    from ecl.synthetic import SynthParams, generate

    params = SynthParams(
        n_loans=loans, months=months, seed=seed, end_date=date.fromisoformat(end_date)
    )
    log.info("synth.start", loans=loans, months=months, seed=seed, out=str(out))
    paths = generate(params, out)
    for name, p in paths.items():
        log.info("synth.file", name=name, path=str(p), sha256=sha256_file(p))
    typer.echo(f"Wrote {len(paths)} files to {out}")


@app.command("check-config")
def check_config(
    config: Annotated[Path, typer.Option(help="Client YAML file")],
) -> None:
    """Validate a client config and the regulatory files it references."""
    from ecl.config import load_client_config, load_iracp_table, resolve_path

    try:
        cfg = load_client_config(config)
        if cfg.regulatory.iracp_file:
            load_iracp_table(resolve_path(cfg.regulatory.iracp_file, config))
    except EclError as exc:
        _fail(exc)
    typer.echo(f"{config}: OK")


@app.command()
def validate(
    config: Annotated[Path, typer.Option(help="Client YAML file")],
    inputs: Annotated[Path, typer.Option(help="Folder with the input files")],
) -> None:
    """Load inputs and run data-quality checks without computing ECL."""
    from ecl.config import load_client_config
    from ecl.intake.readers import load_inputs
    from ecl.validate.checks import run_checks

    try:
        cfg = load_client_config(config)
        excs = run_checks(load_inputs(inputs, cfg), cfg)
    except EclError as exc:
        _fail(exc)
    for e in excs:
        typer.echo(f"{e.severity.upper():8} {e.check_id} {e.description} ({e.row_count} rows)")
    errors = sum(e.severity == "error" for e in excs)
    typer.echo(f"{len(excs)} exception(s), {errors} blocking error(s)")
    if errors:
        raise typer.Exit(code=1)


@app.command()
def run(
    config: Annotated[Path, typer.Option(help="Client YAML file")],
    inputs: Annotated[Path, typer.Option(help="Folder with the input files")],
    runs_dir: Annotated[Path, typer.Option(help="Where run folders are written")] = Path("runs"),
    accept_exceptions: Annotated[
        Path | None, typer.Option(help="YAML sign-off for blocking data-quality errors")
    ] = None,
    allow_dirty: Annotated[
        bool, typer.Option(help="Run on uncommitted code (recorded in the manifest)")
    ] = False,
    prior_run: Annotated[
        str | None, typer.Option(help="Prior run id (or folder) for the movement waterfall")
    ] = None,
) -> None:
    """Compute ECL for the reporting date and write a run folder with a manifest."""
    from ecl.run import execute_run

    try:
        prior = _run_path(runs_dir, prior_run) if prior_run else None
        run_dir, result = execute_run(
            config,
            inputs,
            runs_dir,
            accept_file=accept_exceptions,
            allow_dirty=allow_dirty,
            prior_run=prior,
        )
    except EclError as exc:
        _fail(exc)
    t = result.regulatory.totals
    typer.echo(f"Run written to {run_dir}")
    typer.echo(f"Loans: {result.loans.height:,}")
    for key in (
        "model_ecl_paise",
        "floor_topup_paise",
        "overlays_paise",
        "final_ecl_paise",
        "iracp_paise",
        "impairment_reserve_paise",
    ):
        if key in t:
            label = key.removesuffix("_paise").replace("_", " ").capitalize()
            typer.echo(f"  {label:<22} INR {t[key] / 100:>18,.2f}")


def _run_path(runs_dir: Path, run: str) -> Path:
    p = Path(run)
    if p.is_dir():
        return p
    cand = runs_dir / run
    if not cand.is_dir():
        raise ReproducibilityError(f"Run '{run}' not found under {runs_dir}")
    return cand


if __name__ == "__main__":  # pragma: no cover
    app()
