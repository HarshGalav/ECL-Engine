"""Column-mapping workflow: suggest, let a person approve, then run (ADR 0020).

``ecl map-suggest`` proposes a canonical field for every client column and writes a YAML file
with ``approved: false``. The engine refuses the file until a named person sets it to true.

The suggestion uses names first (synonyms, then similarity). With the LLM module on, columns
that are still unmatched are sent as a name plus five masked sample values, in which every
digit is 9 and every letter is A or a. Columns that look like personal data are never sent.
"""

from __future__ import annotations

import difflib
import re
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self

import polars as pl
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ecl.config.models import CANONICAL_FIELDS
from ecl.errors import ConfigError
from ecl.intake.pii import looks_like_pii
from ecl.intake.readers import read_table
from ecl.intake.schema import LOAN_TAPE

if TYPE_CHECKING:
    from ecl.llm.client import LLMClient

MIN_SIMILARITY = 0.8
SYNONYMS: dict[str, tuple[str, ...]] = {
    "snapshot_date": ("as_on_date", "ason_date", "report_date", "month_end", "position_date"),
    "loan_id": ("loan_no", "loan_number", "account_no", "account_number", "lan", "agreement_no"),
    "borrower_id": ("customer_id", "cust_id", "client_id", "cif", "ucic"),
    "product": ("product_type", "loan_type", "scheme", "product_code"),
    "secured_flag": ("secured", "is_secured", "secured_unsecured"),
    "collateral_type": ("security_type", "asset_type"),
    "sanction_date": ("disbursal_date", "disbursement_date", "loan_date", "start_date"),
    "maturity_date": ("end_date", "closure_due_date", "last_emi_date", "expiry_date"),
    "sanctioned_amount": ("loan_amount", "disbursed_amount", "sanction_amount", "sanction_amt"),
    "limit": ("credit_limit", "sanctioned_limit"),
    "outstanding_principal": ("pos", "principal_outstanding", "outstanding", "balance", "os_amt"),
    "accrued_interest": ("interest_accrued", "interest_receivable", "int_accrued"),
    "interest_rate": ("roi", "rate_of_interest", "rate", "int_rate", "coupon"),
    "eir": ("effective_interest_rate",),
    "emi": ("installment", "instalment", "emi_amount", "installment_amount"),
    "dpd": ("days_past_due", "overdue_days", "days_overdue"),
    "asset_classification": ("asset_class", "npa_status", "sma_npa_status", "classification"),
    "restructured_flag": ("restructured", "is_restructured"),
    "write_off_flag": ("written_off", "is_written_off", "writeoff_flag"),
    "write_off_amount": ("writeoff_amount", "written_off_amount"),
    "collateral_value": ("security_value", "asset_value", "valuation_amount"),
    "bureau_score_origination": ("cibil_at_sanction", "origination_score"),
    "bureau_score_current": ("cibil_score", "cibil", "bureau_score", "current_score"),
}


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    field: str | None
    confidence: float = Field(ge=0.0, le=1.0)
    basis: Literal["exact", "synonym", "similar name", "language model", "none", "personal data"]


class MappingFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved: bool = False
    approved_by: str | None = None
    approved_on: date | None = None
    missing_required_fields: list[str] = Field(default_factory=list)
    columns: list[Suggestion]

    @model_validator(mode="after")
    def _approval_needs_a_person(self) -> Self:
        if self.approved and (not self.approved_by or self.approved_on is None):
            raise ValueError("an approved mapping needs approved_by and approved_on")
        return self

    def mapping(self) -> dict[str, str]:
        """Client column -> canonical field, leaving out columns that need no renaming."""
        return {s.column: s.field for s in self.columns if s.field and s.field != s.column}


class _LlmColumn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    field: str | None
    confidence: float


class _LlmReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    columns: list[_LlmColumn]


def _norm(s: str) -> str:
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", s.strip())
    return re.sub(r"[^a-z0-9]+", "_", snake.lower()).strip("_")


def mask(value: str) -> str:
    """'AB-1234 x' -> 'AA-9999 a': keeps the shape of a value, not its content."""
    return "".join(
        "9" if c.isdigit() else "A" if c.isupper() else "a" if c.isalpha() else c for c in value
    )[:40]


def _by_name(column: str) -> Suggestion:
    n = _norm(column)
    if n in CANONICAL_FIELDS:
        return Suggestion(column=column, field=n, confidence=1.0, basis="exact")
    for f, names in SYNONYMS.items():
        if n in names:
            return Suggestion(column=column, field=f, confidence=0.9, basis="synonym")
    if looks_like_pii(column):
        return Suggestion(column=column, field=None, confidence=1.0, basis="personal data")
    candidates = {c: c for c in CANONICAL_FIELDS} | {s: f for f, v in SYNONYMS.items() for s in v}
    close = difflib.get_close_matches(n, sorted(candidates), n=1, cutoff=MIN_SIMILARITY)
    if close:
        score = difflib.SequenceMatcher(None, n, close[0]).ratio()
        return Suggestion(
            column=column, field=candidates[close[0]], confidence=round(0.8 * score, 2),
            basis="similar name",
        )  # fmt: skip
    return Suggestion(column=column, field=None, confidence=0.0, basis="none")


def _ask_model(df: pl.DataFrame, columns: list[str], free: set[str], llm: LLMClient) -> _LlmReply:
    samples = {c: [mask(str(v)) for v in df[c].drop_nulls().head(5).to_list()] for c in columns}
    prompt = (
        "Match each column of a lender's loan file to one field of our data model, or null if "
        "none fits. Sample values are masked: 9 stands for any digit, A or a for any letter. "
        "Confidence is between 0 and 1.\n"
        f"Fields: {sorted(free)}\nColumns and masked samples: {samples}"
    )
    return llm.complete(prompt, _LlmReply)


def suggest_mapping(path: Path, llm: LLMClient | None = None) -> MappingFile:
    """Propose a mapping for one loan file. When two columns want a field, the better one wins."""
    df = read_table(path)
    out = {c: _by_name(c) for c in df.columns}
    taken: dict[str, str] = {}
    for c, s in sorted(out.items(), key=lambda kv: (-kv[1].confidence, kv[0])):
        if s.field is None:
            continue
        if s.field in taken:
            out[c] = Suggestion(column=c, field=None, confidence=0.0, basis="none")
        else:
            taken[s.field] = c
    open_columns = [c for c, s in out.items() if s.basis == "none"]
    if llm is not None and open_columns:
        free = set(CANONICAL_FIELDS) - set(taken)
        for r in _ask_model(df, open_columns, free, llm).columns:
            if r.column in open_columns and r.field in free:
                free.discard(r.field)
                taken[r.field] = r.column
                conf = min(max(r.confidence, 0.0), 1.0)
                out[r.column] = Suggestion(
                    column=r.column, field=r.field, confidence=conf, basis="language model"
                )
    missing = [f for f, spec in LOAN_TAPE.items() if spec.required and f not in taken]
    return MappingFile(columns=list(out.values()), missing_required_fields=missing)


HEADER = """\
# Proposed column mapping. Check every line: `field` is what the engine will read the column as.
# Set `field: null` for columns the engine should ignore. When it is right, set approved: true
# and fill approved_by and approved_on (YYYY-MM-DD). Then point the client config at this file:
#   mapping_file: "<this file>"
"""


def write_mapping(m: MappingFile, path: Path) -> None:
    if path.exists():
        raise ConfigError(f"{path} already exists; it may hold an approved mapping. Choose --out.")
    body = yaml.safe_dump(m.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    path.write_text(HEADER + body, encoding="utf-8")


def load_mapping(path: Path) -> dict[str, str]:
    """Mapping from an approved file; an unapproved one is refused."""
    if not path.is_file():
        raise ConfigError(f"mapping_file {path} not found")
    try:
        m = MappingFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (ValidationError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path} is not a valid mapping file: {exc}") from exc
    if not m.approved:
        raise ConfigError(
            f"{path} has not been approved. Check each line, then set approved: true, "
            "approved_by and approved_on."
        )
    return m.mapping()
