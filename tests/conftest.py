"""Shared pytest fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO


@pytest.fixture(scope="session")
def template_config_path() -> Path:
    return REPO / "configs" / "client_template.yaml"


@pytest.fixture(scope="session")
def template_cfg(template_config_path: Path):  # type: ignore[no-untyped-def]
    from ecl.config import load_client_config

    return load_client_config(template_config_path)
