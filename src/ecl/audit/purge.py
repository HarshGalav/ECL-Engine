"""``ecl purge``: delete one client's inputs and runs and write a deletion certificate.

Safety rules (ADR 0021):

* The default is a dry run that lists what would go; deleting needs the client name typed again.
* Inputs are deleted only below ``data/clients/``; runs only where the manifest names the client.
* Signed-off runs are kept unless asked for explicitly: they may be under a retention duty.
* The certificate lists every file with its SHA-256 *before* deletion and is written first with
  status ``started``, so an interrupted purge still leaves a record.
* Links are removed, never followed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ecl.audit.hashing import sha256_file
from ecl.audit.manifest import now_pair, operator_name, read_manifest
from ecl.errors import EclError
from ecl.logging import get_logger

log = get_logger(__name__)


@dataclass
class PurgePlan:
    client: str
    folders: list[Path] = field(default_factory=list)
    kept_signed_off: list[Path] = field(default_factory=list)
    unreadable: list[Path] = field(default_factory=list)

    def files(self) -> list[Path]:
        return [p for d in self.folders for p in sorted(d.rglob("*")) if p.is_symlink()
                or p.is_file()]  # fmt: skip


def plan_purge(
    client: str, runs_dir: Path, clients_dir: Path, inputs: Path | None, include_signed_off: bool
) -> PurgePlan:
    """Find the client's run folders (by manifest) and, if given, its input folder."""
    plan = PurgePlan(client)
    if inputs is not None:
        root, target = clients_dir.resolve(), inputs.resolve()
        if root not in target.parents or not target.is_dir() or inputs.is_symlink():
            raise EclError(f"Inputs to purge must be an existing folder below {clients_dir}")
        plan.folders.append(target)
    for d in sorted(runs_dir.iterdir()) if runs_dir.is_dir() else []:
        if d.is_symlink() or not d.is_dir():
            continue
        try:
            m = read_manifest(d / "manifest.json")
        except (EclError, ValueError, OSError):
            plan.unreadable.append(d)
            continue
        if m.client_name != client:
            continue
        if m.signed_off_at_utc and not include_signed_off:
            plan.kept_signed_off.append(d)
        else:
            plan.folders.append(d.resolve())
    return plan


def execute_purge(plan: PurgePlan, cert_dir: Path) -> Path:
    """Delete everything in ``plan`` and return the certificate path."""
    if not plan.folders:
        raise EclError(f"Nothing to delete for client '{plan.client}'")
    cert = cert_dir.resolve()
    if any(cert == d or d in cert.parents for d in plan.folders):
        raise EclError("The certificate folder is inside a folder to be deleted")
    cert.mkdir(parents=True, exist_ok=True)
    started_utc, started_ist = now_pair()
    files = plan.files()
    body = {
        "certificate": "deletion",
        "status": "started",
        "client": plan.client,
        "operator": operator_name(),
        "started_at_utc": started_utc,
        "started_at_ist": started_ist,
        "folders": [str(d) for d in plan.folders],
        "kept_signed_off_runs": [d.name for d in plan.kept_signed_off],
        "files": [
            {
                "path": str(p),
                "bytes": p.lstat().st_size,
                "sha256": None if p.is_symlink() else sha256_file(p),
            }
            for p in files
        ],
        "not_deleted": [],
        "note": (
            "Covers the folders listed here on this machine. Backups, copies and exported "
            "reports elsewhere are not covered, and deleted blocks may be recoverable from disk."
        ),
    }
    path = cert / f"deletion-{started_utc.replace(':', '').replace('+0000', 'Z')}.json"
    _write(path, body)
    failed = []
    for p in files:
        try:
            p.unlink()
        except OSError as exc:
            failed.append({"path": str(p), "error": type(exc).__name__})
    for d in plan.folders:
        for sub in sorted((x for x in d.rglob("*") if x.is_dir()), reverse=True):
            _rmdir(sub)
        _rmdir(d)
    body |= {
        "status": "incomplete" if failed else "complete",
        "not_deleted": failed,
        "finished_at_utc": now_pair()[0],
    }
    _write(path, body)
    log.info("purge.finished", files=len(files), failed=len(failed))
    if failed:
        raise EclError(f"{len(failed)} file(s) could not be deleted; see {path}")
    return path


def _rmdir(d: Path) -> None:
    """Remove an empty folder; one that still holds an undeleted file stays."""
    try:
        d.rmdir()
    except OSError:
        log.warning("purge.folder_not_empty", folder=str(d))


def _write(path: Path, body: object) -> None:
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
