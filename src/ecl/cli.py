"""Command-line entry points (``ecl ...``)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from ecl.errors import EclError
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


if __name__ == "__main__":  # pragma: no cover
    app()
