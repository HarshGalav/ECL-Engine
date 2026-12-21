"""Load and validate YAML configuration files with actionable error messages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from ecl.config.models import ClientConfig
from ecl.config.regulatory import BankFloorsTable, IracpNbfcTable
from ecl.errors import ConfigError


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping at the top level")
    return data


def format_validation_error(path: Path, exc: ValidationError) -> str:
    """Turn a Pydantic error into one line per problem, naming the YAML key path."""
    lines = [f"{path}: {exc.error_count()} problem(s) found"]
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "(top level)"
        msg = err["msg"].removeprefix("Value error, ")
        if err["type"] == "extra_forbidden":
            msg = "unknown key (check spelling)"
        lines.append(f"  - {loc}: {msg}")
    return "\n".join(lines)


def _validate[M: BaseModel](model: type[M], path: Path) -> M:
    data = _read_yaml(path)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(path, exc)) from exc


def load_client_config(path: Path) -> ClientConfig:
    """Read and validate a client YAML file; an approved ``mapping_file`` is merged in."""
    cfg = _validate(ClientConfig, path)
    if cfg.mapping_file is None:
        return cfg
    from ecl.intake.mapping import load_mapping

    mapping = load_mapping(resolve_path(cfg.mapping_file, path))
    data = {**cfg.model_dump(), "mapping_file": None, "column_mapping": mapping}
    try:
        return ClientConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(Path(cfg.mapping_file), exc)) from exc


def resolve_path(ref: str, config_path: Path) -> Path:
    """Resolve a path from config: relative to the config file first, then to the CWD."""
    p = Path(ref)
    if p.is_absolute():
        return p
    beside = (config_path.parent / p).resolve()
    if beside.exists():
        return beside
    return (Path.cwd() / p).resolve()


def load_iracp_table(path: Path) -> IracpNbfcTable:
    return _validate(IracpNbfcTable, path)


def load_bank_floors_table(path: Path) -> BankFloorsTable:
    return _validate(BankFloorsTable, path)
