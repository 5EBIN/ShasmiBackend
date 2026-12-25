"""Spreadsheet reader and writers, PDF printer, header detection, number reading and reconciliation."""

from __future__ import annotations

import io
import zipfile
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader

from shasmi.adapters.files import PdfRender, SpreadsheetExport, SpreadsheetParser
from shasmi.core.money import Kind, NumberError
from shasmi.core.problems import ShasmiError
from shasmi.engine import RoundingPolicy
from shasmi.modules.reports.build import ReconcileError, reconcile
from shasmi.modules.reports.importing import detect_header, plan, read_number
from shasmi.ports.documents import Column, Report, Row


def _xlsx(*sheets: tuple[str, list[list[object]], str]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)  # type: ignore[arg-type]
    for name, rows, state in sheets:
        ws = wb.create_sheet(name)
        ws.sheet_state = state  # type: ignore[assignment]
        for r in rows:
            ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_reader_gives_text_cells_and_skips_hidden_sheets() -> None:
    data = _xlsx(("Bill", [["Qty", "Rate"], [0.1, 12.35], [3, None]], "visible"), ("Old", [["x"]], "hidden"))
    p = SpreadsheetParser()
    assert p.sheets(data) == ["Bill"]
    assert list(p.rows(data, "Bill")) == [["Qty", "Rate"], ["0.1", "12.35"], ["3"]]
    with pytest.raises(ShasmiError):
        list(p.rows(data, "Old"))


def test_reader_sniffs_csv_and_refuses_zip_bombs() -> None:
    p = SpreadsheetParser()
    assert p.sheets(b"a;b\n") == ["CSV"]
    assert list(p.rows("Ref;Qty\n1;2,5\n".encode("cp1252"), None)) == [["Ref", "Qty"], ["1", "2,5"]]
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"0" * 5_000_000)
    with pytest.raises(ShasmiError, match="The file"):
        p.sheets(bomb.getvalue())
    with pytest.raises(ShasmiError):
        p.sheets(b"PK\x03\x04garbage")


def test_numbers_read_exactly() -> None:
    assert read_number("1,234.50", Kind.QTY) == Decimal("1234.50")
    assert read_number("1.234,5", Kind.QTY) == Decimal("1234.5")
    assert read_number("12,5", Kind.QTY) == Decimal("12.5")
    assert read_number("1,200", Kind.QTY) == Decimal("1200")
    assert read_number("(3.25)", Kind.AMOUNT) == Decimal("-3.25")
    assert read_number(" - ", Kind.QTY) is None
    with pytest.raises(NumberError):
        read_number("-1", Kind.RATE)
    with pytest.raises(NumberError):
        read_number("12 m", Kind.QTY)


def test_header_found_below_titles_and_rows_planned() -> None:
    rows = [["Tender"], ["No.", "Description of work", "UoM", "Quantity", "Unit rate", "Total"],
            ["A", "Substructure", "", "", "", ""], ["1", "Dig", "m3", "2", "1.25", "2.50"],
            ["", "Sub-total", "", "", "", "2.50"], ["", "Note: by hand", "", "", "", ""]]  # fmt: skip
    header, mapping = detect_header(rows)
    assert header == 1
    assert [m["field"] for m in mapping] == ["REF", "DESCRIPTION", "UNIT", "QTY", "RATE", "AMOUNT"]
    planned, issues = plan("S", rows, header, mapping, RoundingPolicy())
    assert [(p.node_type, p.depth) for p in planned] == [("LEVEL", 1), ("ITEM", 2), ("NOTE", 2)]
    assert [i["message"] for i in issues] == ["Total or summary row, not imported"]
    planned, issues = plan(
        "S", [*rows[:3], ["1", "Dig", "m3", "2", "1.255", "2.51"]], header, mapping, RoundingPolicy()
    )
    assert issues[0]["column"] == "Total" and "differs" in issues[0]["message"]


def _report() -> Report:
    cols = (Column("Ref", "TEXT"), Column("Description", "TEXT", 4), Column("Unit", "TEXT"),
            Column("Qty", "QTY"), Column("Rate", "RATE", 1, 2), Column("Amount", "AMOUNT", 1, 2))  # fmt: skip
    rows = (
        Row("HEADING", ("1", "=cmd|' /C calc'!A0", None, None, None, None)),
        Row("ITEM", ("a", "<font size=40>x</font>", "m3", "10.5", "12.35", "129.68"), 1),
        Row("ITEM", ("b", "Lump", None, None, None, "100.00"), 1),
        Row(
            "TOTAL", (None, "Total 1", None, None, None, "229.68"), sums=(1, 2), expected="229.68", grand=True
        ),
    )
    return Report("Priced bill", "P1 Tower (AED)", cols, rows, amount_column=5, qty_column=3, rate_column=4)


def test_reconcile_recomputes_from_printed_figures() -> None:
    reconcile(_report())
    r = _report()
    bad_line = Row("ITEM", ("a", "x", "m3", "10.5", "12.35", "129.67"), 1)
    with pytest.raises(ReconcileError) as e:
        reconcile(Report(r.title, r.subtitle, r.columns, (r.rows[0], bad_line, *r.rows[2:]), 5, 3, 4))
    assert "quantity times rate" in str(e.value.detail)
    bad_total = Row("TOTAL", (None, "Total 1", None, None, None, "229.68"), sums=(1, 2), expected="229.69")
    with pytest.raises(ReconcileError) as e:
        reconcile(Report(r.title, r.subtitle, r.columns, (*r.rows[:3], bad_total), 5, 3, 4))
    assert "differs from the app" in str(e.value.detail)


def test_xlsx_and_csv_keep_numbers_exact_and_text_inert() -> None:
    out = SpreadsheetExport()
    data = out.write_xlsx(_report())
    ws = load_workbook(io.BytesIO(data)).active
    assert ws is not None
    assert ws["B4"].value == "'=cmd|' /C calc'!A0" and ws["F5"].number_format == "#,##0.00"
    sheet = zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml").decode()
    assert "<v>129.68</v>" in sheet and "<v>229.68</v>" in sheet and "<f>" not in sheet
    text = out.write_rows(["A"], [["@SUM(1)"], ["-12.5"]]).decode("utf-8-sig")
    assert text.splitlines() == ["A", "'@SUM(1)", "-12.5"]


def test_pdf_prints_text_not_markup() -> None:
    pdf = PdfRender().render_pdf("NORMAL", {"report": _report(), "paper": "A4", "orientation": "LANDSCAPE"})
    page = PdfReader(io.BytesIO(pdf)).pages[0]
    words = page.extract_text()
    assert "<font size=40>x</font>" in words and "229.68" in words and "Page 1" in words
    assert float(page.mediabox.width) > float(page.mediabox.height)
