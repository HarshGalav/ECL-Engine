"""``ecl verify`` and ``ecl signoff``.

Verification has three parts, each reported separately:

1. **Integrity**: files in the run folder still have the hashes in the manifest.
2. **Reproduction**: the run is executed again from its own archive in a temporary folder;
   every output file must have the same SHA-256.
3. **Report pack** (if generated): rebuilt from the run folder; every file must match.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ecl.audit.hashing import hash_tree
from ecl.audit.manifest import git_info, now_pair, read_manifest, write_manifest
from ecl.errors import ReproducibilityError
from ecl.logging import get_logger
from ecl.run import (
    ARCHIVED_ACCEPTANCES,
    ARCHIVED_CONFIG,
    CODE_ROOT,
    NOT_ARCHIVE,
    execute_run,
    rebuild,
    write_waterfall,
)

log = get_logger(__name__)
VERIFICATION_FILE = "verification.json"


@dataclass
class VerifyReport:
    run_id: str
    verified_at_utc: str
    changed_files: list[str] = field(default_factory=list)  # integrity failures
    differing_outputs: list[str] = field(default_factory=list)  # reproduction failures
    differing_report_files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.changed_files or self.differing_outputs or self.differing_report_files)


def _diff(expected: dict[str, str], actual: dict[str, str], prefix: str = "") -> list[str]:
    out = []
    for k in sorted(set(expected) | set(actual)):
        if k not in actual:
            out.append(f"{prefix}{k} (missing)")
        elif k not in expected:
            out.append(f"{prefix}{k} (unexpected)")
        elif expected[k] != actual[k]:
            out.append(f"{prefix}{k} (changed)")
    return out


def check_integrity(run_dir: Path) -> list[str]:
    """Files whose current hash differs from the manifest (empty list = intact)."""
    m = read_manifest(run_dir / "manifest.json")
    out = _diff(m.archived_files, hash_tree(run_dir, exclude_dirs=NOT_ARCHIVE))
    out += _diff(m.output_files, hash_tree(run_dir / "outputs"), "outputs/")
    if m.explain_files:
        out += _diff(m.explain_files, hash_tree(run_dir / "explain"), "explain/")
    if m.report_files:
        from ecl.report.build import hash_report

        out += _diff(m.report_files, hash_report(run_dir / "report"), "report/")
    return out


def verify_run(run_dir: Path) -> VerifyReport:
    """Re-run from the archive, compare hashes and write ``verification.json``."""
    m = read_manifest(run_dir / "manifest.json")
    rep = VerifyReport(m.run_id, now_pair()[0], changed_files=check_integrity(run_dir))
    code = git_info(CODE_ROOT, allow_dirty=True)
    if code.commit != m.git.commit:
        rep.warnings.append(f"Code differs: run used {m.git.commit}, this is {code.commit}")
    if m.git.dirty or code.dirty:
        rep.warnings.append("Uncommitted code changes at the time of the run or of this check")
    accept = run_dir / "config" / ARCHIVED_ACCEPTANCES
    prior = run_dir / "prior"
    in_outputs = "waterfall.csv" in m.output_files
    with tempfile.TemporaryDirectory(prefix="ecl-verify-") as tmp:
        again, _ = execute_run(
            run_dir / "config" / ARCHIVED_CONFIG,
            run_dir / "inputs",
            Path(tmp),
            accept_file=accept if accept.is_file() else None,
            allow_dirty=True,
            run_id=m.run_id,
            command="verify",
            prior_run=prior if in_outputs else None,
        )
        rep.differing_outputs = _diff(m.output_files, hash_tree(again / "outputs"))
        if m.explain_files:
            ex = Path(tmp) / "explain"
            ex.mkdir()
            write_waterfall(rebuild(run_dir), prior, ex)
            rep.differing_outputs += _diff(m.explain_files, hash_tree(ex), "explain/")
        if m.report_files:
            from ecl.report.build import build_report, hash_report

            build_report(run_dir, Path(tmp) / "report")
            rep.differing_report_files = _diff(
                m.report_files, hash_report(Path(tmp) / "report"), "report/"
            )
    body = {**asdict(rep), "ok": rep.ok, "code_commit": code.commit}
    (run_dir / VERIFICATION_FILE).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    log.info("verify.finished", run_id=m.run_id, ok=rep.ok)
    return rep


def sign_off(run_dir: Path, reviewer: str) -> str:
    """Record the reviewer in the manifest after an integrity check; returns the UTC time.

    The reviewer must differ from the operator (four-eyes principle, ADR 0017).
    """
    path = run_dir / "manifest.json"
    m = read_manifest(path)
    name = reviewer.strip()
    if not name:
        raise ReproducibilityError("Reviewer name is empty")
    if m.signed_off_at_utc:
        raise ReproducibilityError(
            f"Run {m.run_id} was already signed off by {m.reviewer} at {m.signed_off_at_utc}"
        )
    if name.casefold() == m.operator.casefold():
        raise ReproducibilityError(
            f"The reviewer must be a different person from the operator ('{m.operator}')"
        )
    if not m.report_files:
        raise ReproducibilityError("Generate the report pack first: ecl report --run <run_id>")
    if changed := check_integrity(run_dir):
        raise ReproducibilityError(
            "Files changed since the run; sign-off refused:\n  " + "\n  ".join(changed)
        )
    m.reviewer, m.signed_off_at_utc = name, now_pair()[0]
    write_manifest(m, path)
    from ecl.report.build import write_manifest_copies

    write_manifest_copies(run_dir, run_dir / "report")
    log.info("signoff.recorded", run_id=m.run_id)
    return m.signed_off_at_utc
