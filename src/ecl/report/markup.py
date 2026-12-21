"""A small line-based markup shared by the Word and PDF writers.

Jinja2 templates render to lines; each line is one block:

    # / ## heading      - bullet      !! warning banner      | a | b | table row
    (first row of a table is its header)                     anything else: paragraph
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from jinja2 import Environment, PackageLoader, StrictUndefined

from ecl.report import money
from ecl.report.ooxml import normalise

Kind = Literal["h1", "h2", "p", "bullet", "banner", "table"]


@dataclass
class Block:
    kind: Kind
    text: str = ""
    rows: list[list[str]] = field(default_factory=list)


def _inline(value: Any) -> str:
    """Template values cannot add markup: line breaks and table separators are removed."""
    return " ".join(str(value).split()).replace("|", "/")


def render(template: str, context: dict[str, Any]) -> list[Block]:
    env = Environment(
        loader=PackageLoader("ecl.report", "templates"),
        undefined=StrictUndefined,
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
        finalize=_inline,
    )
    env.filters.update(cr=money.crore, inr=money.inr, scr=money.signed_crore, pct=money.pct)
    return parse(env.get_template(template).render(**context))


def parse(text: str) -> list[Block]:
    blocks: list[Block] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            blocks.append(Block("p"))  # separates consecutive tables; dropped below
        elif line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if not blocks or blocks[-1].kind != "table":
                blocks.append(Block("table"))
            blocks[-1].rows.append(cells)
        elif line.startswith("## "):
            blocks.append(Block("h2", line[3:]))
        elif line.startswith("# "):
            blocks.append(Block("h1", line[2:]))
        elif line.startswith("- "):
            blocks.append(Block("bullet", line[2:]))
        elif line.startswith("!! "):
            blocks.append(Block("banner", line[3:]))
        else:
            blocks.append(Block("p", line))
    return [b for b in blocks if b.text or b.rows]


def write_docx(blocks: list[Block], path: Path, title: str, as_of: date) -> None:
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    stamp = datetime(as_of.year, as_of.month, as_of.day)
    p = doc.core_properties
    p.title, p.author, p.last_modified_by = title, "ecl-engine", "ecl-engine"
    p.created, p.modified, p.comments = stamp, stamp, ""
    for b in blocks:
        if b.kind in ("h1", "h2"):
            doc.add_heading(b.text, level=0 if b.kind == "h1" else 1)
        elif b.kind == "bullet":
            doc.add_paragraph(b.text, style="List Bullet")
        elif b.kind == "banner":
            run = doc.add_paragraph().add_run(b.text)
            run.bold = True
            run.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
        elif b.kind == "table":
            _docx_table(doc, b.rows)
        else:
            doc.add_paragraph(b.text)
    doc.save(str(path))
    normalise(path, as_of)


def _docx_table(doc: Any, rows: list[list[str]]) -> None:
    width = max(len(r) for r in rows)
    t = doc.add_table(rows=0, cols=width, style="Light Grid Accent 1")
    for i, r in enumerate(rows):
        row = t.add_row()
        for c, text in zip(row.cells, r + [""] * (width - len(r)), strict=True):
            run = c.paragraphs[0].add_run(text)
            run.bold = i == 0
            run.font.size = Pt(9)
        if i == 0:  # repeat the header row when a table spans pages
            row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            row._tr.trPr[-1].set(qn("w:val"), "true")
    doc.add_paragraph()


_PDF_SAFE = str.maketrans(
    {"₹": "INR ", "−": "-", "≥": ">=", "≤": "<=", "→": "to", "Σ": "sum", "×": "x"}
)


def write_pdf(blocks: list[Block], path: Path, title: str) -> None:
    """A4 PDF with reportlab; ``invariant`` removes timestamps and random ids (ADR 0007)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ss = getSampleStyleSheet()
    small = ParagraphStyle("cell", parent=ss["BodyText"], fontSize=8, leading=10, wordWrap="CJK")
    head = ParagraphStyle("head", parent=small, fontName="Helvetica-Bold")
    warn = ParagraphStyle(
        "warn",
        parent=ss["BodyText"],
        textColor=colors.HexColor("#C00000"),
        fontName="Helvetica-Bold",
    )
    styles = {
        "h1": ss["Title"],
        "h2": ss["Heading2"],
        "p": ss["BodyText"],
        "bullet": ss["BodyText"],
        "banner": warn,
    }
    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        title=title,
        author="ecl-engine",
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
        invariant=1,
    )

    def para(text: str, style: Any) -> Any:
        return Paragraph(escape(text.translate(_PDF_SAFE)), style)

    flow: list[Any] = []
    for b in blocks:
        if b.kind != "table":
            flow.append(para(("- " if b.kind == "bullet" else "") + b.text, styles[b.kind]))
            continue
        n = max(len(r) for r in b.rows)
        first = 0.36 if n > 2 else 0.4
        widths = (
            [doc.width * first] + [doc.width * (1 - first) / (n - 1)] * (n - 1) if n > 1 else None
        )
        data = [
            [para(c, head if i == 0 else small) for c in r + [""] * (n - len(r))]
            for i, r in enumerate(b.rows)
        ]
        t = Table(data, colWidths=widths, repeatRows=1)
        t.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#B0B0B0")),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#D9E1F2")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        flow += [Spacer(1, 2 * mm), t, Spacer(1, 4 * mm)]
    doc.build(flow)
