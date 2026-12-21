"""Config validation: good YAML loads, bad YAML fails with a clear, located message."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from ecl.config import (
    load_bank_floors_table,
    load_client_config,
    load_iracp_table,
    unverified_items,
)
from ecl.errors import ConfigError


def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    p = tmp_path / "client.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


@pytest.fixture
def template(template_config_path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(template_config_path.read_text(encoding="utf-8"))
    return data


def test_template_loads(template_config_path: Path) -> None:
    cfg = load_client_config(template_config_path)
    assert cfg.default_definition.first_default_dpd == 91
    assert cfg.staging.first_stage2_dpd == 31
    assert cfg.pd.dpd_buckets[-1] == 91


def test_unknown_key_is_rejected_with_location(tmp_path: Path, template: dict[str, Any]) -> None:
    template["staging"]["stage2_dpd_treshold"] = 30
    with pytest.raises(ConfigError, match=r"staging\.stage2_dpd_treshold: unknown key"):
        load_client_config(_write(tmp_path, template))


def test_bucket_edge_must_match_default_definition(
    tmp_path: Path, template: dict[str, Any]
) -> None:
    template["default_definition"]["comparison"] = "ge"
    with pytest.raises(ConfigError, match="must equal the first default DPD"):
        load_client_config(_write(tmp_path, template))


def test_nbfc_layer_required(tmp_path: Path, template: dict[str, Any]) -> None:
    template["client"]["nbfc_layer"] = None
    with pytest.raises(ConfigError, match="nbfc_layer is required"):
        load_client_config(_write(tmp_path, template))


def test_mapping_to_unknown_field(tmp_path: Path, template: dict[str, Any]) -> None:
    template["column_mapping"] = {"Loan No": "loan_number"}
    with pytest.raises(ConfigError, match="unknown canonical fields"):
        load_client_config(_write(tmp_path, template))


def test_overlay_unknown_segment(tmp_path: Path, template: dict[str, Any]) -> None:
    template["overlays"][0]["segment"] = "nonexistent"
    with pytest.raises(ConfigError, match="overlays name unknown segments"):
        load_client_config(_write(tmp_path, template))


def test_haircut_out_of_range(tmp_path: Path, template: dict[str, Any]) -> None:
    template["lgd"]["collateral_haircuts"]["vehicle"] = 1.4
    with pytest.raises(ConfigError, match="between 0 and 1"):
        load_client_config(_write(tmp_path, template))


def test_missing_file_and_bad_yaml(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_client_config(tmp_path / "nope.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("client: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_client_config(bad)


def test_regulatory_tables_load_and_are_unverified(repo_root: Path) -> None:
    iracp = load_iracp_table(repo_root / "configs/regulatory/iracp_nbfc.yaml")
    floors = load_bank_floors_table(repo_root / "configs/regulatory/rbi_bank_floors.yaml")
    assert not iracp.verified and not floors.verified
    assert len(unverified_items(iracp)) >= 9
    paths = [p for p, _ in unverified_items(floors)]
    assert "rbi_bank_floors.pd_floor" in paths
    assert "rbi_bank_floors.backstop_lgd.senior_unsecured" in paths


def test_verified_table_needs_signoff(tmp_path: Path, repo_root: Path) -> None:
    data = yaml.safe_load((repo_root / "configs/regulatory/iracp_nbfc.yaml").read_text())
    data["verified"] = True
    p = tmp_path / "iracp.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError, match="verified_by"):
        load_iracp_table(p)


def test_bad_segment_filter_rejected_at_load(tmp_path: Path, template: dict[str, Any]) -> None:
    template["segmentation"]["segments"][0]["filter"] = "open('x')"
    with pytest.raises(ConfigError, match="segment 'vehicle_secured'"):
        load_client_config(_write(tmp_path, template))
