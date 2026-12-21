from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from ecl.audit.manifest import Environment, GitInfo, Manifest, write_manifest
from ecl.audit.purge import execute_purge, plan_purge
from ecl.cli import app
from ecl.errors import EclError


def _run(runs: Path, name: str, client: str, signed: bool = False) -> Path:
    d = runs / name
    (d / "outputs").mkdir(parents=True)
    (d / "outputs" / "loans.csv").write_text("x")
    m = Manifest(
        run_id=name,
        command="run",
        client_name=client,
        framework="ifrs9",
        reporting_date="2026-12-31",
        operator="op",
        started_at_utc="t",
        started_at_ist="t",
        signed_off_at_utc="t" if signed else None,
        git=GitInfo(commit=None, dirty=False, allow_dirty=False),
        environment=Environment(python="3", platform="p", packages={}, lockfile_sha256=None),
        config_sha256="c",
    )
    write_manifest(m, d / "manifest.json")
    return d


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    runs = tmp_path / "runs"
    w = {
        "root": tmp_path,
        "runs": runs,
        "clients": tmp_path / "data" / "clients",
        "a": _run(runs, "a", "Alpha"),
        "signed": _run(runs, "signed", "Alpha", signed=True),
        "b": _run(runs, "b", "Beta"),
        "odd": runs / "odd",
        "inputs": tmp_path / "data" / "clients" / "alpha",
    }
    w["odd"].mkdir()
    w["inputs"].mkdir(parents=True)
    (w["inputs"] / "tape.csv").write_text("secret")
    return w


def test_purge_deletes_only_this_client(world: dict[str, Path]) -> None:
    outside = world["root"] / "keep.txt"
    outside.write_text("keep")
    (world["a"] / "link").symlink_to(outside)
    plan = plan_purge("Alpha", world["runs"], world["clients"], world["inputs"], False)
    assert plan.kept_signed_off == [world["signed"]]
    assert plan.unreadable == [world["odd"]]
    cert = json.loads(execute_purge(plan, world["root"] / "cert").read_text())
    assert not world["a"].exists() and not world["inputs"].exists()
    assert world["signed"].exists() and world["b"].exists() and world["odd"].exists()
    assert outside.read_text() == "keep"
    assert cert["status"] == "complete"
    assert len(cert["files"]) == 4  # loans.csv, manifest.json, link, tape.csv
    assert "secret" not in json.dumps(cert)


def test_inputs_must_be_below_clients_dir(world: dict[str, Path]) -> None:
    for bad in (world["root"], world["clients"], world["inputs"] / ".." / ".."):
        with pytest.raises(EclError, match="below"):
            plan_purge("Alpha", world["runs"], world["clients"], bad, False)


def test_cli_is_a_dry_run_until_confirmed(world: dict[str, Path]) -> None:
    def call(*extra: str) -> Any:
        return CliRunner().invoke(
            app,
            ["purge", "--client", "Alpha", "--runs-dir", str(world["runs"]),
             "--certificates", str(world["root"] / "cert"), *extra],
        )  # fmt: skip

    assert "Dry run" in call().output
    assert world["a"].exists()
    assert call("--confirm", "alpha").exit_code == 2
    assert world["a"].exists()
    assert call("--confirm", "Alpha").exit_code == 0
    assert not world["a"].exists()
