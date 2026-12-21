"""The README's acceptance example must be a file the engine accepts."""

from __future__ import annotations

import re
from pathlib import Path

from ecl.validate.checks import load_acceptances


def test_acceptance_example_is_valid(repo_root: Path, tmp_path: Path) -> None:
    text = (repo_root / "README.md").read_text(encoding="utf-8")
    block = re.search(r"```yaml\n(.*?)```", text, re.DOTALL)
    assert block
    f = tmp_path / "accepted.yaml"
    f.write_text(block.group(1), encoding="utf-8")
    assert load_acceptances(f).accepted[0].check_id == "DQ010"
