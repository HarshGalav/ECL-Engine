"""``ecl run``: one quarterly calculation with archived inputs, outputs and a manifest.

Layout of ``runs/<run_id>/``::

    inputs/      input files without personal data (so ``ecl verify`` can re-run)
    config/      client YAML, regulatory files, exception sign-off, assumptions and ADR index
    prior/       the parts of the prior run that the movement waterfall reads (if given)
    outputs/     results (hashed into the manifest)
    explain/     waterfall added later by ``ecl explain`` (if used)
    report/      the report pack from ``ecl report``
    manifest.json
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

import yaml

from ecl.audit.hashing import hash_tree, sha256_file, sha256_json
from ecl.audit.manifest import (
    Manifest,
    code_root,
    environment_info,
    git_changelog,
    git_info,
    new_run_id,
    now_pair,
    operator_name,
    outputs_digest,
    read_manifest,
    write_manifest,
)
from ecl.config import load_bank_floors_table, load_client_config, load_iracp_table, resolve_path
from ecl.config.models import ClientConfig
from ecl.config.regulatory import BankFloorsTable, IracpNbfcTable, unverified_items
from ecl.engine import EngineResult, run_engine
from ecl.errors import ReproducibilityError
from ecl.explain.sensitivity import sensitivity_table
from ecl.explain.waterfall import load_prior_run, movement_waterfall
from ecl.intake.readers import archive_input, load_inputs
from ecl.logging import get_logger
from ecl.outputs import write_outputs
from ecl.validate.backtest import backtest_12m
from ecl.validate.checks import enforce, load_acceptances, run_checks

log = get_logger(__name__)
CODE_ROOT = code_root()


@dataclass(frozen=True)
class Regulatory:
    iracp: IracpNbfcTable | None
    floors: BankFloorsTable | None
    files: dict[str, Path]  # config reference -> resolved path

    def unverified(self) -> list[str]:
        out: list[str] = []
        for t in (self.iracp, self.floors):
            if t is not None:
                out += [
                    f"{p} = {v.value} ({v.confidence} confidence)" for p, v in unverified_items(t)
                ]
        return out


def load_regulatory(cfg: ClientConfig, config_path: Path) -> Regulatory:
    files: dict[str, Path] = {}
    iracp = floors = None
    if cfg.regulatory.iracp_file:
        files[cfg.regulatory.iracp_file] = resolve_path(cfg.regulatory.iracp_file, config_path)
        iracp = load_iracp_table(files[cfg.regulatory.iracp_file])
    floors_ref = cfg.regulatory.bank_floors_file or cfg.lgd.backstop_file
    if floors_ref:
        files[floors_ref] = resolve_path(floors_ref, config_path)
        floors = load_bank_floors_table(files[floors_ref])
    return Regulatory(iracp, floors, files)


ARCHIVED_CONFIG = "client.yaml"
NOT_ARCHIVE = (
    "challenger",
    "outputs",
    "explain",
    "report",
    "manifest.json",
    "verification.json",
    "commentary.json",
)


ARCHIVED_ACCEPTANCES = "accepted_exceptions.yaml"
PRIOR_FILES = (
    "manifest.json",
    "config/client.yaml",
    "outputs/loans.parquet",
    "outputs/lgd_segments.csv",
    "outputs/parameters.json",
    "outputs/model_state/pd_curves_full.parquet",
    "outputs/model_state/macro_multipliers.csv",
)


def _archive_docs(cfg_dir: Path) -> None:
    """Snapshot the assumptions register, ADR index and code history for the methodology."""
    docs = cfg_dir / "docs"
    docs.mkdir()
    for src, name in (
        (CODE_ROOT / "docs" / "assumptions.md", "assumptions.md"),
        (CODE_ROOT / "docs" / "decisions" / "README.md", "decisions.md"),
    ):
        if src.is_file():
            shutil.copy2(src, docs / name)
    (docs / "changelog.txt").write_text(git_changelog(CODE_ROOT), encoding="utf-8")


def archive_prior(prior_run: Path, run_dir: Path) -> Path:
    """Copy what the waterfall needs from ``prior_run`` into ``run_dir/prior``."""
    dest = run_dir / "prior"
    for rel in PRIOR_FILES:
        src = prior_run / rel
        if not src.is_file():
            raise ReproducibilityError(f"{prior_run} is not a completed run folder (no {rel})")
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest / rel)
    return dest


def _archive(
    run_dir: Path,
    config_path: Path,
    cfg: ClientConfig,
    reg: Regulatory,
    input_files: dict[str, Path],
    accept_file: Path | None,
) -> None:
    """Copy inputs and config into the run folder so the run can be reproduced from it.

    ``config/original/<name>`` is a byte copy of the client YAML. ``config/client.yaml`` is
    the same config with regulatory file references pointing at the archived copies in
    ``config/regulatory/``; ``ecl verify`` uses it.
    """
    (run_dir / "inputs").mkdir(parents=True)
    for p in input_files.values():
        archive_input(p, cfg, run_dir / "inputs")
    cfg_dir = run_dir / "config"
    (cfg_dir / "original").mkdir(parents=True)
    (cfg_dir / "regulatory").mkdir()
    shutil.copy2(config_path, cfg_dir / "original" / config_path.name)
    if accept_file is not None:
        shutil.copy2(accept_file, cfg_dir / ARCHIVED_ACCEPTANCES)
    _archive_docs(cfg_dir)
    archived: dict[str, str] = {}
    for ref, p in reg.files.items():
        shutil.copy2(p, cfg_dir / "regulatory" / p.name)
        archived[ref] = f"regulatory/{p.name}"
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    for section, key in (
        ("regulatory", "iracp_file"),
        ("regulatory", "bank_floors_file"),
        ("lgd", "backstop_file"),
    ):
        value = (data.get(section) or {}).get(key)
        if isinstance(value, str) and value in archived:
            data[section][key] = archived[value]
    if data.pop("mapping_file", None):
        data["column_mapping"] = dict(cfg.column_mapping)
    (cfg_dir / ARCHIVED_CONFIG).write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )


def execute_run(
    config_path: Path,
    inputs_dir: Path,
    runs_root: Path,
    *,
    accept_file: Path | None = None,
    allow_dirty: bool = False,
    run_id: str | None = None,
    command: str = "run",
    prior_run: Path | None = None,
) -> tuple[Path, EngineResult]:
    """Run the engine end to end and return (run folder, result)."""
    started_utc, started_ist = now_pair()
    git = git_info(CODE_ROOT, allow_dirty)
    cfg = load_client_config(config_path)
    reg = load_regulatory(cfg, config_path)
    inputs = load_inputs(inputs_dir, cfg)
    excs = run_checks(inputs, cfg)
    accepted = load_acceptances(accept_file) if accept_file else None
    signed_off = enforce(excs, accepted)
    result = run_engine(cfg, inputs, reg.floors, reg.iracp)
    rid = run_id or new_run_id()
    run_dir = runs_root / rid
    _archive(run_dir, config_path, cfg, reg, inputs.files, accept_file)
    if prior_run is not None:
        prior_run = archive_prior(prior_run, run_dir)
    unverified = reg.unverified()
    extra = {
        "unverified_regulatory_inputs": unverified,
        "accepted_exceptions": [e.check_id for e in signed_off],
        "totals": result.regulatory.totals,
    }
    write_outputs(result, excs, run_dir / "outputs", extra)
    notes = [f"PII column dropped: {d.column} ({d.reason})" for d in inputs.pii_dropped]
    prior_manifest = _write_explain(result, run_dir / "outputs", prior_run, notes)
    bt = backtest_12m(result, inputs, reg.floors, reg.iracp)
    if bt.height:
        bt.write_csv(run_dir / "outputs" / "validation" / "backtest_12m.csv", float_precision=10)
    outputs = hash_tree(run_dir / "outputs")
    finished_utc, finished_ist = now_pair()
    manifest = Manifest(
        run_id=rid,
        command=command,
        client_name=cfg.client.name,
        framework=cfg.client.framework,
        reporting_date=str(cfg.client.reporting_date),
        operator=operator_name(),
        started_at_utc=started_utc,
        started_at_ist=started_ist,
        finished_at_utc=finished_utc,
        finished_at_ist=finished_ist,
        git=git,
        environment=environment_info(CODE_ROOT),
        config_sha256=sha256_json(cfg.model_dump(mode="json")),
        input_files={k: sha256_file(p) for k, p in sorted(inputs.files.items())},
        archived_files=hash_tree(run_dir, exclude_dirs=NOT_ARCHIVE),
        pii_columns_dropped=[d.column for d in inputs.pii_dropped],
        regulatory_files={k: sha256_file(p) for k, p in sorted(reg.files.items())},
        unverified_regulatory_inputs=unverified,
        seeds={"config_seed": cfg.seed},
        parameters_sha256=outputs.get("parameters.json"),
        row_counts=result.row_counts,
        exception_summary={f"{e.check_id}:{e.severity}": e.row_count for e in excs},
        accepted_exceptions_file=str(accept_file) if accept_file else None,
        output_files=outputs,
        outputs_digest=outputs_digest(outputs),
        prior_run_id=prior_manifest.run_id if prior_manifest else None,
        prior_outputs_digest=prior_manifest.outputs_digest if prior_manifest else None,
        notes=notes,
    )
    write_manifest(manifest, run_dir / "manifest.json")
    log.info("run.finished", run_id=rid, run_dir=str(run_dir), **result.regulatory.totals)
    return run_dir, result


def _write_explain(
    result: EngineResult, out: Path, prior_run: Path | None, notes: list[str]
) -> Manifest | None:
    """Sensitivity table always; movement waterfall when a prior run is given."""
    sens = sensitivity_table(result, result.cfg.sensitivity.stage2_dpd_thresholds)
    sens.write_csv(out / "sensitivity.csv", float_precision=10)
    if prior_run is None:
        notes.append("No prior run given: movement waterfall not produced.")
        return None
    notes.extend(write_waterfall(result, prior_run, out))
    pm = read_manifest(prior_run / "manifest.json")
    notes.append(f"Prior run {pm.run_id} (outputs digest {pm.outputs_digest})")
    return pm


def write_waterfall(result: EngineResult, prior_run: Path, out: Path) -> list[str]:
    """Write waterfall.csv and waterfall_loans.parquet to ``out``; return notes."""
    steps, per_loan, notes = movement_waterfall(result, load_prior_run(prior_run))
    steps.write_csv(out / "waterfall.csv")
    per_loan.write_parquet(out / "waterfall_loans.parquet", compression="zstd", statistics=False)
    return notes


def rebuild(run_dir: Path) -> EngineResult:
    """Recompute a run's :class:`EngineResult` from its own archive (nothing is written)."""
    config = run_dir / "config" / ARCHIVED_CONFIG
    cfg = load_client_config(config)
    reg = load_regulatory(cfg, config)
    return run_engine(cfg, load_inputs(run_dir / "inputs", cfg), reg.floors, reg.iracp)


def explain_run(run_dir: Path, prior_run: Path) -> Path:
    """``ecl explain``: add a movement waterfall to a finished run, in ``explain/``.

    The run's ``outputs/`` and digest are untouched; hashes of the new files go into the
    manifest. A run that already has a waterfall, or is signed off, is refused.
    """
    path = run_dir / "manifest.json"
    m = read_manifest(path)
    if m.signed_off_at_utc:
        raise ReproducibilityError(f"Run {m.run_id} is signed off and can no longer be changed")
    if m.prior_run_id:
        raise ReproducibilityError(
            f"Run {m.run_id} already has a waterfall against run {m.prior_run_id}"
        )
    pm = read_manifest(prior_run / "manifest.json")
    result = rebuild(run_dir)
    if result.regulatory.totals != _recorded_totals(run_dir):
        raise ReproducibilityError(
            "Recomputed totals differ from this run's outputs (code changed since the run?). "
            "Run `ecl verify` first, or start a new run with --prior-run."
        )
    if pm.reporting_date >= m.reporting_date:
        raise ReproducibilityError(
            f"Prior run reporting date {pm.reporting_date} is not before {m.reporting_date}"
        )
    out = run_dir / "explain"
    out.mkdir(exist_ok=True)
    notes = write_waterfall(result, archive_prior(prior_run, run_dir), out)
    m.prior_run_id, m.prior_outputs_digest = pm.run_id, pm.outputs_digest
    m.explain_files = hash_tree(out)
    m.archived_files = hash_tree(run_dir, exclude_dirs=NOT_ARCHIVE)
    m.report_files = {}  # any earlier report pack no longer matches
    m.notes = [n for n in m.notes if not n.startswith("No prior run given")] + [
        f"Waterfall added by `ecl explain` against run {pm.run_id}",
        *notes,
    ]
    write_manifest(m, path)
    return out


def _recorded_totals(run_dir: Path) -> dict[str, int]:
    params = json.loads((run_dir / "outputs" / "parameters.json").read_text(encoding="utf-8"))
    return {k: int(v) for k, v in params["totals"].items()}
