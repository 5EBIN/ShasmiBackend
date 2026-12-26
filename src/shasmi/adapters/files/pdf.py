"""PDF prints (RenderPort) with ReportLab (BSD-3-Clause), pure Python, so it packages for Electron.

A report prints as tables (a row can start a new page): the column header repeats on every page,
numbers are right-aligned as the report gives them, descriptions wrap and indent by depth, totals are
bold, pages are numbered.
Cell text is escaped before it reaches ReportLab's paragraph markup, so a description can't inject
markup, links or images.
"""

from __future__ import annotations

import io
from collections.abc import Mapping
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A3, A4, landscape, portrait
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from shasmi.ports.documents import Report, Row

__all__ = ["PdfRender"]

_PAPER = {"A4": A4, "A3": A3}
_BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=8, leading=10)
_BOLD = ParagraphStyle("bold", parent=_BODY, fontName="Helvetica-Bold")
_TITLE = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=13, leading=16)
_SUB = ParagraphStyle("sub", fontName="Helvetica", fontSize=9, leading=12)


def _para(text: str, style: ParagraphStyle, indent: int = 0) -> Paragraph:
    s = (
        ParagraphStyle(f"{style.name}-{indent}", parent=style, leftIndent=indent * 3 * mm)
        if indent
        else style
    )
    return Paragraph(escape(text), s)


def _page_number(canvas: Any, doc: Any) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.drawRightString(doc.pagesize[0] - doc.rightMargin, 8 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _pages(report: Report) -> list[list[Row]]:
    """The report's rows split where a row starts a new page."""
    parts: list[list[Row]] = [[]]
    for row in report.rows:
        if row.page_break and parts[-1]:
            parts.append([])
        parts[-1].append(row)
    return parts


def _table(report: Report, rows: list[Row], widths: list[float]) -> LongTable:
    """One table of rows under the repeated column header."""
    data: list[list[object]] = [[_para(c.title, _BOLD) for c in report.columns]]
    style: list[Any] = [
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("FONT", (0, 1), (-1, -1), "Helvetica", 8),
    ]
    for n, row in enumerate(rows, start=1):
        strong = row.kind in {"TOTAL", "HEADING"}
        cells: list[object] = []
        for i, (col, value) in enumerate(zip(report.columns, row.cells, strict=True)):
            if col.kind == "TEXT":
                cells.append(_para(value or "", _BOLD if strong else _BODY, row.depth if i == 1 else 0))
            else:
                cells.append(value or "")
        data.append(cells)
        if strong:
            style.append(("FONT", (0, n), (-1, n), "Helvetica-Bold", 8))
        if row.kind == "TOTAL":
            style.append(("LINEABOVE", (0, n), (-1, n), 0.4, colors.black))
        if row.kind == "DETAIL":
            style.append(("TEXTCOLOR", (0, n), (-1, n), colors.HexColor("#444444")))
    for i, col in enumerate(report.columns):
        if col.kind != "TEXT":
            style.append(("ALIGN", (i, 0), (i, -1), "RIGHT"))
    table = LongTable(data, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle(style))
    return table


class PdfRender:
    """RenderPort. `template` is the layout (NORMAL or ADVANCED); context holds report, paper, orientation."""

    def render_pdf(self, template: str, context: Mapping[str, object]) -> bytes:
        """Draw the report in context["report"] as PDF bytes."""
        report = context["report"]
        if not isinstance(report, Report):
            raise TypeError("context['report'] must be a Report")
        size = _PAPER[str(context.get("paper", "A4"))]
        size = landscape(size) if context.get("orientation") == "LANDSCAPE" else portrait(size)
        out = io.BytesIO()
        doc = SimpleDocTemplate(out, pagesize=size, title=report.title, author="Shasmi", subject=template)
        doc.leftMargin = doc.rightMargin = doc.topMargin = 12 * mm
        doc.bottomMargin = 14 * mm
        usable = size[0] - doc.leftMargin - doc.rightMargin
        shares = sum(c.width for c in report.columns)
        widths = [usable * c.width / shares for c in report.columns]
        story: list[Any] = [_para(report.title, _TITLE), _para(report.subtitle, _SUB), Spacer(1, 4 * mm)]
        for n, part in enumerate(_pages(report)):
            if n:
                story.append(PageBreak())  # a page break the bill's layout asked for (T10)
            story.append(_table(report, part, widths))
        story += [Spacer(1, 3 * mm)] + [_para(note, _SUB) for note in report.notes]
        doc.build(story, onFirstPage=_page_number, onLaterPages=_page_number)
        return out.getvalue()
