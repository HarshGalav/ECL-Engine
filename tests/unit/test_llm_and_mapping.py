"""LLM guards (with fake providers; no network) and the column-mapping workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl
import pytest
import yaml

from ecl.config import load_client_config
from ecl.config.models import LlmConfig
from ecl.errors import ConfigError
from ecl.intake.mapping import load_mapping, mask, suggest_mapping, write_mapping
from ecl.llm.client import LLMClient, LlmError, Reply, make_client
from ecl.llm.narrative import Draft, fill

FIGS = {"final_ecl": "INR 23.04 Cr", "stage2_name": "Stage 2"}


class Fake:
    name = "fake"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def send(self, model: str, prompt: str, schema: dict[str, Any]) -> Reply:
        assert schema["additionalProperties"] is False
        self.prompts.append(prompt)
        return Reply(self.reply, 10, 5)


def test_off_by_default_and_model_required() -> None:
    with pytest.raises(ConfigError, match="off"):
        make_client(LlmConfig())
    with pytest.raises(ConfigError, match=r"llm\.model"):
        make_client(LlmConfig(enabled=True))
    assert make_client(LlmConfig(enabled=True, model="m")).provider.name == "ollama"


def test_figures_are_filled_by_code() -> None:
    d = Draft(paragraphs=["ECL is {final_ecl}, mostly in {stage2_name}."])
    assert fill(d, FIGS) == ["ECL is INR 23.04 Cr, mostly in Stage 2."]


@pytest.mark.parametrize(
    "text",
    [
        "ECL is 23.04.",
        "ECL rose by ten per cent to {final_ecl}.",
        "ECL doubled.",
        "ECL is {made_up}.",
        "ECL is {final_ecl.",
        "ECL is ₹२३.",
    ],
)
def test_numbers_from_the_model_are_rejected(text: str) -> None:
    with pytest.raises(LlmError, match="rejected"):
        fill(Draft(paragraphs=[text]), FIGS)


def test_malformed_reply_is_an_error() -> None:
    with pytest.raises(LlmError, match="expected format"):
        LLMClient(Fake('{"other": 1}'), "m").complete("p", Draft)


def _client_file(tmp_path: Path) -> Path:
    p = tmp_path / "tape.csv"
    pl.DataFrame(
        {
            "LoanNo": ["LN-0042"],
            "CustomerName": ["Asha Example"],
            "ROI": ["12.5"],
            "DPD": ["3"],
            "OverdueDays": ["3"],
            "Outstanding_Principle": ["1000"],
            "XQ7": ["AB12"],
        }
    ).write_csv(p)
    return p


def test_mapping_suggestions(tmp_path: Path) -> None:
    m = suggest_mapping(_client_file(tmp_path))
    got = {s.column: (s.field, s.basis) for s in m.columns}
    assert got["LoanNo"] == ("loan_id", "synonym")
    assert got["ROI"] == ("interest_rate", "synonym")
    assert got["DPD"] == ("dpd", "exact")
    assert got["OverdueDays"] == (None, "none")  # dpd already taken by a better match
    assert got["Outstanding_Principle"] == ("outstanding_principal", "similar name")
    assert got["CustomerName"] == (None, "personal data")
    assert "snapshot_date" in m.missing_required_fields


def test_model_sees_masked_samples_and_no_personal_data(tmp_path: Path) -> None:
    fake = Fake('{"columns": [{"column": "XQ7", "field": "branch", "confidence": 0.7},'
                ' {"column": "DPD", "field": "state", "confidence": 1}]}')  # fmt: skip
    m = suggest_mapping(_client_file(tmp_path), LLMClient(fake, "m"))
    got = {s.column: s.field for s in m.columns}
    assert got["XQ7"] == "branch"
    assert got["DPD"] == "dpd", "the model cannot override a name match"
    prompt = fake.prompts[0]
    assert "AA99" in prompt
    for secret in ("AB12", "Asha", "CustomerName", "0042"):
        assert secret not in prompt
    assert mask("Ab-12 é") == "Aa-99 a"


def test_mapping_must_be_approved(tmp_path: Path, template_config_path: Path) -> None:
    f = tmp_path / "map.yaml"
    write_mapping(suggest_mapping(_client_file(tmp_path)), f)
    with pytest.raises(ConfigError, match="already exists"):
        write_mapping(suggest_mapping(_client_file(tmp_path)), f)
    with pytest.raises(ConfigError, match="not been approved"):
        load_mapping(f)
    data = yaml.safe_load(f.read_text())
    data["approved"] = True
    f.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError, match="approved_by"):
        load_mapping(f)
    data |= {"approved_by": "A Person", "approved_on": "2026-12-22"}
    f.write_text(yaml.safe_dump(data))
    cfg_data = yaml.safe_load(template_config_path.read_text())
    cfg_data |= {"mapping_file": "map.yaml"}
    c = tmp_path / "client.yaml"
    c.write_text(yaml.safe_dump(cfg_data))
    cfg = load_client_config(c)
    assert cfg.column_mapping["LoanNo"] == "loan_id"
    assert cfg.mapping_file is None
