"""``ecl run``: one quarterly calculation with archived inputs, outputs and a manifest.

Layout of ``runs/<run_id>/``::

    inputs/      copies of every input file (so ``ecl verify`` can re-run)
    config/      the client YAML and the regulatory files it references
    outputs/     results (hashed into the manifest)
    manifest.json
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

import yaml

from ecl.audit.hashing import hash_tree, sha256_file, sha256_json
from ecl.audit.manifest import (
    Manifest,
    environment_info,
    git_info,
    new_run_id,
    now_pair,
    operator_name,
    outputs_digest,
    write_manifest,
)
from ecl.config import load_bank_floors_table, load_client_config, load_iracp_table, resolve_path
from ecl.config.models import ClientConfig
from ecl.config.regulatory import BankFloorsTable, IracpNbfcTable, unverified_items
from ecl.engine import EngineResult, run_engine
from ecl.intake.readers import load_inputs
from ecl.logging import get_logger
from ecl.outputs import write_outputs
from ecl.validate.checks import enforce, load_acceptances, run_checks

log = get_logger(__name__)
CODE_ROOT = Path(__file__).resolve().parents[2]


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


def _archive(
    run_dir: Path, config_path: Path, reg: Regulatory, input_files: dict[str, Path]
) -> None:
    """Copy inputs and config into the run folder so the run can be reproduced from it.

    ``config/original/<name>`` is a byte copy of the client YAML. ``config/client.yaml`` is
    the same config with regulatory file references pointing at the archived copies in
    ``config/regulatory/``; ``ecl verify`` uses it.
    """
    (run_dir / "inputs").mkdir(parents=True)
    for p in input_files.values():
        shutil.copy2(p, run_dir / "inputs" / p.name)
    cfg_dir = run_dir / "config"
    (cfg_dir / "original").mkdir(parents=True)
    (cfg_dir / "regulatory").mkdir()
    shutil.copy2(config_path, cfg_dir / "original" / config_path.name)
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
    _archive(run_dir, config_path, reg, inputs.files)
    unverified = reg.unverified()
    extra = {
        "unverified_regulatory_inputs": unverified,
        "pii_columns_dropped": [d.column for d in inputs.pii_dropped],
        "accepted_exceptions": [e.check_id for e in signed_off],
        "totals": result.regulatory.totals,
    }
    write_outputs(result, excs, run_dir / "outputs", extra)
    notes = [f"PII column dropped: {d.column} ({d.reason})" for d in inputs.pii_dropped]
    _write_explain(result, run_dir / "outputs", prior_run, notes)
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
        regulatory_files={k: sha256_file(p) for k, p in sorted(reg.files.items())},
        unverified_regulatory_inputs=unverified,
        seeds={"config_seed": cfg.seed},
        parameters_sha256=outputs.get("parameters.json"),
        row_counts=result.row_counts,
        exception_summary={f"{e.check_id}:{e.severity}": e.row_count for e in excs},
        accepted_exceptions_file=str(accept_file) if accept_file else None,
        output_files=outputs,
        outputs_digest=outputs_digest(outputs),
        notes=notes,
    )
    write_manifest(manifest, run_dir / "manifest.json")
    log.info("run.finished", run_id=rid, run_dir=str(run_dir), **result.regulatory.totals)
    return run_dir, result


def _write_explain(
    result: EngineResult, out: Path, prior_run: Path | None, notes: list[str]
) -> None:
    """Sensitivity table always; movement waterfall when a prior run is given."""
    from ecl.explain.sensitivity import sensitivity_table
    from ecl.explain.waterfall import load_prior_run, movement_waterfall

    sens = sensitivity_table(result, result.cfg.sensitivity.stage2_dpd_thresholds)
    sens.write_csv(out / "sensitivity.csv", float_precision=10)
    if prior_run is None:
        notes.append("No prior run given: movement waterfall not produced.")
        return
    prior = load_prior_run(prior_run)
    steps, per_loan, wf_notes = movement_waterfall(result, prior)
    steps.write_csv(out / "waterfall.csv")
    per_loan.write_parquet(out / "waterfall_loans.parquet", compression="zstd", statistics=False)
    prior_manifest = prior_run / "manifest.json"
    if prior_manifest.is_file():
        from ecl.audit.manifest import read_manifest

        pm = read_manifest(prior_manifest)
        notes.append(f"Prior run {pm.run_id} (outputs digest {pm.outputs_digest})")
    notes.extend(wf_notes)
