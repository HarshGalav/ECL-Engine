"""Drop columns that look like personal data (constraint 5: privacy by design).

The engine needs no personal data. Any column whose name looks like a name, phone,
email, address, PAN, Aadhaar or date of birth is dropped at intake unless the client
config lists it under ``pii.allow_columns``. Canonical engine fields are never dropped.
Matching is case-insensitive and tolerant of separators and camelCase.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ecl.config.models import CANONICAL_FIELDS

# Tokens that must match a whole word (short, ambiguous as substrings: "pan" in "company").
_WORD_TOKENS = frozenset(
    {"pan", "dob", "mob", "addr", "uid", "contact", "mail", "phone", "mobile", "email", "name"}
)
# Substrings that identify PII wherever they appear ("custphone", "emailid", "fathername").
_SUBSTRINGS = (
    "name",
    "phone",
    "mobile",
    "email",
    "e_mail",
    "address",
    "aadhaar",
    "aadhar",
    "birth",
    "pancard",
    "pan_no",
    "panno",
    "pan_number",
    "landline",
    "telephone",
)


@dataclass(frozen=True)
class PiiDecision:
    column: str
    dropped: bool
    reason: str


def _normalise(col: str) -> tuple[str, list[str]]:
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", col.strip())
    flat = re.sub(r"[^a-z0-9]+", "_", snake.lower()).strip("_")
    return flat, [t for t in flat.split("_") if t]


def looks_like_pii(col: str) -> str | None:
    """Return the matched pattern if ``col`` looks like personal data, else ``None``."""
    flat, tokens = _normalise(col)
    for t in tokens:
        if t in _WORD_TOKENS:
            return f"word '{t}'"
    for s in _SUBSTRINGS:
        if s in flat:
            return f"contains '{s}'"
    return None


def pii_decisions(columns: list[str], allow: list[str]) -> list[PiiDecision]:
    """Decide, per column, whether to drop it. Order follows ``columns``."""
    allow_l = {a.lower() for a in allow}
    out: list[PiiDecision] = []
    for c in columns:
        if c in CANONICAL_FIELDS:
            out.append(PiiDecision(c, False, "canonical field"))
            continue
        hit = looks_like_pii(c)
        if hit and c.lower() in allow_l:
            out.append(PiiDecision(c, False, f"looks like PII ({hit}) but allowed in config"))
        elif hit:
            out.append(PiiDecision(c, True, f"looks like PII ({hit})"))
        else:
            out.append(PiiDecision(c, False, "no PII pattern"))
    return out
