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
    with_report: Annotated[
        bool, typer.Option("--report", help="Also write the report pack")
    ] = False,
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
    if with_report:
        report(str(run_dir))


RunOpt = Annotated[str, typer.Option("--run", help="Run id (or path of the run folder)")]
RunsDirOpt = Annotated[Path, typer.Option(help="Where run folders are kept")]


@app.command()
def report(run: RunOpt, runs_dir: RunsDirOpt = Path("runs")) -> None:
    """Write the report pack (Excel, Word, PDF) for a finished run."""
    from ecl.report.build import report_run

    try:
        dest = report_run(_run_path(runs_dir, run))
    except EclError as exc:
        _fail(exc)
    typer.echo(f"Report pack written to {dest}")
    for f in sorted(dest.iterdir()):
        typer.echo(f"  {f.name}")


@app.command()
def explain(
    run: RunOpt,
    prior_run: Annotated[str, typer.Option(help="Prior run id (or folder)")],
    runs_dir: RunsDirOpt = Path("runs"),
) -> None:
    """Add the movement waterfall against a prior run to a finished run."""
    import polars as pl

    from ecl.run import explain_run

    try:
        out = explain_run(_run_path(runs_dir, run), _run_path(runs_dir, prior_run))
    except EclError as exc:
        _fail(exc)
    for step, paise, _ in pl.read_csv(out / "waterfall.csv").iter_rows():
        typer.echo(f"  {step:<44} INR {paise / 100:>18,.2f}")


@app.command()
def verify(run: RunOpt, runs_dir: RunsDirOpt = Path("runs")) -> None:
    """Re-run from the archived inputs and check that every output hash is identical."""
    from ecl.audit.verify import verify_run

    try:
        rep = verify_run(_run_path(runs_dir, run))
    except EclError as exc:
        _fail(exc)
    for w in rep.warnings:
        typer.secho(f"WARNING: {w}", fg=typer.colors.YELLOW)
    for title, items in (
        ("Files changed since the run", rep.changed_files),
        ("Outputs that did not reproduce", rep.differing_outputs),
        ("Report files that did not reproduce", rep.differing_report_files),
    ):
        if items:
            typer.secho(f"{title}:", fg=typer.colors.RED)
            for i in items:
                typer.echo(f"  {i}")
    if not rep.ok:
        typer.secho("VERIFICATION FAILED", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    typer.secho("VERIFIED: all hashes are identical", fg=typer.colors.GREEN)


@app.command()
def signoff(
    run: RunOpt,
    reviewer: Annotated[str, typer.Option(help="Full name of the reviewer")],
    runs_dir: RunsDirOpt = Path("runs"),
) -> None:
    """Record the reviewer's sign-off in the manifest."""
    from ecl.audit.verify import sign_off

    try:
        when = sign_off(_run_path(runs_dir, run), reviewer)
    except EclError as exc:
        _fail(exc)
    typer.echo(f"Signed off by {reviewer} at {when} (UTC)")


@app.command("map-suggest")
def map_suggest(
    sample: Annotated[Path, typer.Option(help="Client loan file (CSV, XLSX or Parquet)")],
    out: Annotated[Path, typer.Option(help="Proposal to write")] = Path("column_mapping.yaml"),
    config: Annotated[
        Path | None, typer.Option(help="Client YAML; needed only to use the LLM module")
    ] = None,
) -> None:
    """Propose a column mapping for a person to check and approve."""
    from ecl.config import load_client_config
    from ecl.intake.mapping import suggest_mapping, write_mapping

    try:
        llm = None
        if config is not None and (llm_cfg := load_client_config(config).llm).enabled:
            from ecl.llm.client import make_client

            llm = make_client(llm_cfg)
        m = suggest_mapping(sample, llm)
        write_mapping(m, out)
    except EclError as exc:
        _fail(exc)
    for c in m.columns:
        target = c.field or ("(dropped: personal data)" if c.basis == "personal data" else "?")
        typer.echo(f"  {c.column:<32} {target:<28} {c.confidence:4.0%}  {c.basis}")
    if m.missing_required_fields:
        typer.secho(
            f"Required fields with no column: {', '.join(m.missing_required_fields)}",
            fg=typer.colors.YELLOW,
        )
    typer.echo(f"Proposal written to {out}. Check it, then set approved: true.")


@app.command("draft-commentary")
def draft_commentary_cmd(run: RunOpt, runs_dir: RunsDirOpt = Path("runs")) -> None:
    """Optional: draft board-note commentary with a language model (llm.enabled)."""
    from ecl.config import load_client_config
    from ecl.llm.client import make_client
    from ecl.llm.narrative import draft_commentary

    try:
        run_dir = _run_path(runs_dir, run)
        client = make_client(load_client_config(run_dir / "config" / "client.yaml").llm)
        out = draft_commentary(run_dir, client)
    except EclError as exc:
        _fail(exc)
    typer.echo(f"Draft written to {out}. Run `ecl report` again to include it, then review it.")


@app.command()
def challenger(run: RunOpt, runs_dir: RunsDirOpt = Path("runs")) -> None:
    """Compare benchmark PD models with the booked method (never changes the booked ECL)."""
    from ecl.challenger.run import LABEL, challenger_run

    try:
        run_dir = _run_path(runs_dir, run)
        table = challenger_run(run_dir)
    except EclError as exc:
        _fail(exc)
    typer.echo(f"{'Model':<28}{'AUC':>7}{'Gini':>7}{'Predicted':>11}{'Actual':>8}")
    for r in table.iter_rows(named=True):
        typer.echo(
            f"{r['model']:<28}{r['auc']:>7.3f}{r['gini']:>7.3f}"
            f"{r['predicted_defaults']:>11.0f}{r['defaults']:>8}"
        )
    typer.echo(f"{LABEL} Files: {run_dir / 'challenger'}")


@app.command()
def review(
    runs_dir: RunsDirOpt = Path("runs"),
    port: Annotated[int, typer.Option(help="Local port")] = 8501,
) -> None:
    """Open the review screen in a browser (this computer only; needs the 'ui' extra)."""
    import importlib.util
    import subprocess
    import sys

    if getattr(sys, "frozen", False) or importlib.util.find_spec("streamlit") is None:
        _fail(EclError("The review screen needs a Python install: uv sync --extra ui"))
    script = Path(__file__).parent / "ui" / "app.py"
    subprocess.run(
        [sys.executable, "-m", "streamlit", "run", str(script), "--server.address", "127.0.0.1",
         "--server.port", str(port), "--browser.gatherUsageStats", "false",
         "--server.showEmailPrompt", "false", "--", str(runs_dir)],
        check=False,
    )  # fmt: skip


@app.command()
def purge(
    client: Annotated[str, typer.Option(help="Client name exactly as in the config")],
    inputs: Annotated[
        Path | None, typer.Option(help="Also delete this input folder (below data/clients)")
    ] = None,
    confirm: Annotated[
        str | None, typer.Option(help="Type the client name again to really delete")
    ] = None,
    include_signed_off: Annotated[
        bool, typer.Option(help="Also delete signed-off runs (check retention rules first)")
    ] = False,
    runs_dir: RunsDirOpt = Path("runs"),
    clients_dir: Annotated[Path, typer.Option(help="Parent of client inputs")] = Path(
        "data/clients"
    ),
    certificates: Annotated[Path, typer.Option(help="Where the certificate goes")] = Path(
        "certificates"
    ),
) -> None:
    """Delete a client's inputs and runs. Lists them only, unless --confirm is given."""
    from ecl.audit.purge import execute_purge, plan_purge

    try:
        plan = plan_purge(client, runs_dir, clients_dir, inputs, include_signed_off)
        for d in plan.folders:
            typer.echo(f"  delete  {d}")
        for d in plan.kept_signed_off:
            typer.echo(f"  keep    {d} (signed off; use --include-signed-off to delete)")
        for d in plan.unreadable:
            typer.secho(f"  check   {d} (no readable manifest)", fg=typer.colors.YELLOW)
        if confirm is None:
            typer.echo(f"Dry run: {len(plan.files())} file(s) would be deleted, nothing was.")
            typer.echo(f'To delete them, add: --confirm "{client}"')
            return
        if confirm != client:
            raise EclError("--confirm does not match --client; nothing was deleted")
        cert = execute_purge(plan, certificates)
    except EclError as exc:
        _fail(exc)
    typer.echo(f"Deleted. Certificate: {cert}")


def _run_path(runs_dir: Path, run: str) -> Path:
    p = Path(run)
    if p.is_dir():
        return p
    cand = runs_dir / run
    if not cand.is_dir():
        raise ReproducibilityError(f"Run '{run}' not found under {runs_dir}")
    return cand


@app.command("init")
def init(
    folder: Annotated[Path, typer.Option(help="New folder for the client's settings")],
) -> None:
    """Create a settings folder: the client template and the regulatory tables."""
    import shutil

    from ecl.audit.manifest import code_root

    try:
        if folder.exists():
            raise EclError(f"{folder} already exists; choose a new folder")
        src = code_root() / "configs"
        shutil.copytree(src / "regulatory", folder / "regulatory")
        shutil.copyfile(src / "client_template.yaml", folder / "client.yaml")
    except EclError as exc:
        _fail(exc)
    typer.echo(f"Created {folder}. Edit {folder / 'client.yaml'} next.")


if __name__ == "__main__":  # pragma: no cover
    app()
