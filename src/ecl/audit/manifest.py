"""Run manifest: everything an auditor needs to reproduce and trust a run.

Written to ``runs/<run_id>/manifest.json``. The manifest itself is *not* one of the
hashed outputs (it holds timestamps and the run id); it records the hashes of the
outputs, so ``ecl verify`` can re-run and compare.
"""

from __future__ import annotations

import getpass
import importlib.metadata
import json
import platform
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ecl.audit.hashing import sha256_file, sha256_json
from ecl.errors import ReproducibilityError

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
KEY_PACKAGES = (
    "ecl-engine",
    "polars",
    "numpy",
    "scipy",
    "statsmodels",
    "pydantic",
    "pandera",
    "openpyxl",
    "python-docx",
    "reportlab",
    "structlog",
    "typer",
    "jinja2",
    "pyyaml",
)


class GitInfo(BaseModel):
    model_config = ConfigDict(frozen=True)
    commit: str | None
    dirty: bool
    allow_dirty: bool
    status_lines: list[str] = Field(default_factory=list)


class Environment(BaseModel):
    model_config = ConfigDict(frozen=True)
    python: str
    platform: str
    packages: dict[str, str]
    lockfile_sha256: str | None


class Manifest(BaseModel):
    """Serialised as JSON; field order is the order an auditor reads it."""

    manifest_version: str = "1"
    run_id: str
    command: str
    client_name: str
    framework: str
    reporting_date: str
    operator: str
    reviewer: str | None = None
    signed_off_at_utc: str | None = None
    started_at_utc: str
    started_at_ist: str
    finished_at_utc: str | None = None
    finished_at_ist: str | None = None
    git: GitInfo
    environment: Environment
    config_sha256: str
    input_files: dict[str, str] = Field(default_factory=dict)
    archived_files: dict[str, str] = Field(default_factory=dict)
    pii_columns_dropped: list[str] = Field(default_factory=list)
    regulatory_files: dict[str, str] = Field(default_factory=dict)
    unverified_regulatory_inputs: list[str] = Field(default_factory=list)
    seeds: dict[str, int] = Field(default_factory=dict)
    parameters_sha256: str | None = None
    row_counts: dict[str, int] = Field(default_factory=dict)
    exception_summary: dict[str, int] = Field(default_factory=dict)
    accepted_exceptions_file: str | None = None
    output_files: dict[str, str] = Field(default_factory=dict)
    outputs_digest: str | None = None
    prior_run_id: str | None = None
    prior_outputs_digest: str | None = None
    explain_files: dict[str, str] = Field(default_factory=dict)
    report_files: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


def now_pair() -> tuple[str, str]:
    """Current time as ISO strings in UTC and IST."""
    t = datetime.now(UTC)
    return t.isoformat(timespec="seconds"), t.astimezone(IST).isoformat(timespec="seconds")


def new_run_id() -> str:
    return str(uuid.uuid4())


def code_root() -> Path:
    """Repository root, or the bundle folder in the packaged (PyInstaller) build."""
    if getattr(sys, "frozen", False):
        return Path(str(getattr(sys, "_MEIPASS")))  # noqa: B009 - set by PyInstaller only
    return Path(__file__).resolve().parents[3]


BUILD_INFO = "build_info.json"  # written by packaging/ecl.spec


def _packaged_git_info(allow_dirty: bool) -> GitInfo:
    """Commit the packaged program was built from (never the folder it is unpacked in)."""
    p = code_root() / BUILD_INFO
    info = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    dirty = bool(info.get("dirty", True))
    if dirty and not allow_dirty:
        raise ReproducibilityError(
            "This program was built from uncommitted code, so its results cannot be traced to "
            "a commit. Use a release build, or pass --allow-dirty (recorded in the manifest)."
        )
    return GitInfo(commit=info.get("commit"), dirty=dirty, allow_dirty=allow_dirty)


def _run_git(args: list[str], cwd: Path) -> str | None:
    try:
        res = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip()


def git_info(repo: Path, allow_dirty: bool) -> GitInfo:
    """Commit hash and dirty flag. Refuses a dirty tree unless ``allow_dirty``.

    The packaged build reports the commit it was built from. Outside a git checkout commit is
    ``None``; the engine version in ``environment.packages`` then identifies the code.
    """
    if getattr(sys, "frozen", False):
        return _packaged_git_info(allow_dirty)
    commit = _run_git(["rev-parse", "HEAD"], repo)
    if commit is None:
        return GitInfo(commit=None, dirty=False, allow_dirty=allow_dirty)
    status = _run_git(["status", "--porcelain"], repo) or ""
    lines = [ln for ln in status.splitlines() if ln.strip()]
    dirty = bool(lines)
    if dirty and not allow_dirty:
        raise ReproducibilityError(
            "The git working tree has uncommitted changes, so this run could not be "
            "reproduced from a commit. Commit or stash the changes, or pass --allow-dirty "
            "(recorded in the manifest).\n  " + "\n  ".join(lines[:10])
        )
    return GitInfo(commit=commit, dirty=dirty, allow_dirty=allow_dirty, status_lines=lines[:50])


def git_changelog(repo: Path, n: int = 30) -> str:
    """Last ``n`` commits as 'hash date subject' lines ('' outside a git checkout)."""
    if getattr(sys, "frozen", False):
        return ""
    return _run_git(["log", f"-{n}", "--date=short", "--format=%h %ad %s"], repo) or ""


def find_lockfile(start: Path) -> Path | None:
    for d in (start, *start.parents):
        cand = d / "uv.lock"
        if cand.is_file():
            return cand
    return None


def environment_info(repo: Path) -> Environment:
    pkgs: dict[str, str] = {}
    for name in KEY_PACKAGES:
        try:
            pkgs[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            pkgs[name] = "not-installed"
    lock = find_lockfile(repo)
    return Environment(
        python=sys.version.split()[0],
        platform=platform.platform(),
        packages=pkgs,
        lockfile_sha256=sha256_file(lock) if lock else None,
    )


def operator_name() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return "unknown"


def outputs_digest(output_files: dict[str, str]) -> str:
    """One hash over all output hashes; equal digests mean identical outputs."""
    return sha256_json(dict(sorted(output_files.items())))


def write_manifest(manifest: Manifest, path: Path) -> None:
    path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")


def read_manifest(path: Path) -> Manifest:
    if not path.is_file():
        raise ReproducibilityError(f"No manifest at {path}. Is the run id correct?")
    return Manifest.model_validate_json(path.read_text(encoding="utf-8"))


def manifest_summary(m: Manifest) -> dict[str, Any]:
    """Short dict for logs."""
    return {
        "run_id": m.run_id,
        "client": m.client_name,
        "reporting_date": m.reporting_date,
        "outputs_digest": m.outputs_digest,
        "git_commit": m.git.commit,
        "git_dirty": m.git.dirty,
    }
