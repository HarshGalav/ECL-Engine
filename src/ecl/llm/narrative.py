"""Draft commentary for the board note. The model writes words; the engine fills numbers.

The model sees portfolio-level figures only and must refer to each one as ``{key}``. A reply
is rejected if, outside placeholders, it has any digit or number word, or if it uses an
unknown placeholder. Figures are substituted by code after that check.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ecl.audit.manifest import read_manifest, write_manifest
from ecl.errors import ReproducibilityError
from ecl.llm.client import LLMClient, LlmError
from ecl.report.build import COMMENTARY
from ecl.report.data import ReportData
from ecl.report.money import crore, pct, ratio, signed_crore

_PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")
_NUMBER_WORDS = re.compile(
    r"\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty|"
    r"fifty|sixty|seventy|eighty|ninety|hundred|thousand|lakhs?|crores?|millions?|billions?|"
    r"half|halved|doubled?|tripled?|quarter of|per ?cent|percent)\b",
    re.IGNORECASE,
)
PROMPT = """You are drafting commentary for the board of an Indian lender about its expected
credit loss (ECL). Write two to four short, plain-English paragraphs that explain the main
drivers. State facts only; do not speculate about causes the figures do not show, and do not
give advice.

Never write a number, digit, number word or percentage yourself. To mention a figure, write its
key in braces, for example {final_ecl}. Use only these keys. The amounts already include their
currency and units.

Figures:
"""


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paragraphs: list[str]


def figures(d: ReportData) -> dict[str, str]:
    """Portfolio-level figures as display text. No loan-level data."""
    t = d.totals
    out = {
        "reporting_date": str(d.cfg.client.reporting_date),
        "final_ecl": crore(t["final_ecl_paise"]),
        "model_ecl": crore(t["model_ecl_paise"]),
        "overlays": crore(t["overlays_paise"]),
        "gross_carrying_amount": crore(t["gross_carrying_amount_paise"]),
        "coverage": pct(ratio(t["final_ecl_paise"], t["gross_carrying_amount_paise"])),
    }
    stages = d.csv("summary_by_stage.csv")
    assert stages is not None  # always written by the run
    for r in stages.iter_rows(named=True):
        k = f"stage{r['stage']}"
        out[f"{k}_name"] = f"Stage {r['stage']}"
        out[f"{k}_ecl"] = crore(r["final_ecl_paise"])
        out[f"{k}_coverage"] = pct(r["coverage"])
    if d.waterfall is not None:
        for i, (step, paise, _) in enumerate(d.waterfall.iter_rows()):
            out[f"movement{i}_name"] = str(step)
            out[f"movement{i}_amount"] = signed_crore(paise)
    return out


def fill(draft: Draft, figs: dict[str, str]) -> list[str]:
    """Check the draft and substitute figures; raise :class:`LlmError` if it breaks a rule."""
    if not draft.paragraphs:
        raise LlmError("The draft is empty")
    out = []
    for p in draft.paragraphs:
        unknown = sorted(set(_PLACEHOLDER.findall(p)) - set(figs))
        if unknown:
            raise LlmError(f"Draft rejected: unknown figures {unknown}")
        rest = _PLACEHOLDER.sub(" ", p)
        if re.search(r"\d", rest) or _NUMBER_WORDS.search(rest) or "{" in rest or "}" in rest:
            raise LlmError("Draft rejected: it states a number that did not come from the engine")
        out.append(_PLACEHOLDER.sub(lambda m: figs[m.group(1)], p))
    return out


def draft_commentary(run_dir: Path, client: LLMClient) -> Path:
    """Write ``commentary.json`` for a run; the next ``ecl report`` includes it, marked draft."""
    path = run_dir / "manifest.json"
    m = read_manifest(path)
    if m.signed_off_at_utc:
        raise ReproducibilityError(f"Run {m.run_id} is signed off and can no longer be changed")
    figs = figures(ReportData.load(run_dir))
    draft = client.complete(PROMPT + json.dumps(figs, indent=1), Draft)
    paragraphs = fill(draft, figs)
    out = run_dir / COMMENTARY
    body = {"provider": client.provider.name, "model": client.model, "paragraphs": paragraphs}
    out.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    m.report_files = {}  # the earlier pack no longer matches
    m.notes.append(f"Draft commentary written by {client.provider.name}/{client.model}")
    write_manifest(m, path)
    return out
