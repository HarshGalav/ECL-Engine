from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ecl.audit.hashing import hash_tree, sha256_file, sha256_json
from ecl.audit.manifest import (
    Manifest,
    environment_info,
    git_info,
    now_pair,
    outputs_digest,
    read_manifest,
    write_manifest,
)
from ecl.errors import ReproducibilityError


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def test_hashing_is_order_independent(tmp_path: Path) -> None:
    (tmp_path / "b.txt").write_text("b")
    (tmp_path / "a.txt").write_text("a")
    tree = hash_tree(tmp_path)
    assert list(tree) == ["a.txt", "b.txt"]
    assert tree["a.txt"] == sha256_file(tmp_path / "a.txt")
    assert sha256_json({"x": 1, "y": 2}) == sha256_json({"y": 2, "x": 1})
    assert outputs_digest({"b": "2", "a": "1"}) == outputs_digest({"a": "1", "b": "2"})


def test_git_dirty_tree_is_refused(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    _git(
        tmp_path,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "init",
    )
    clean = git_info(tmp_path, allow_dirty=False)
    assert clean.commit and not clean.dirty
    (tmp_path / "new.py").write_text("x = 1\n")
    with pytest.raises(ReproducibilityError, match="--allow-dirty"):
        git_info(tmp_path, allow_dirty=False)
    dirty = git_info(tmp_path, allow_dirty=True)
    assert dirty.dirty and dirty.allow_dirty


def test_outside_git(tmp_path: Path) -> None:
    info = git_info(tmp_path, allow_dirty=False)
    assert info.commit is None


def test_manifest_roundtrip(tmp_path: Path) -> None:
    utc, ist = now_pair()
    assert ist.endswith("+05:30")
    m = Manifest(
        run_id="r1",
        command="run",
        client_name="c",
        framework="ind_as_nbfc",
        reporting_date="2026-12-31",
        operator="op",
        started_at_utc=utc,
        started_at_ist=ist,
        git=git_info(tmp_path, allow_dirty=False),
        environment=environment_info(tmp_path),
        config_sha256="abc",
    )
    write_manifest(m, tmp_path / "manifest.json")
    assert read_manifest(tmp_path / "manifest.json") == m
    with pytest.raises(ReproducibilityError):
        read_manifest(tmp_path / "missing.json")
