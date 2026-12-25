"""xlsx and CSV in and out (ImportParserPort, ExportPort), with openpyxl (MIT).

Reading guards an upload before openpyxl opens it (OWASP File Upload cheat sheet; openpyxl's docs warn
that it expands whole sheets in memory): the file's signature, not its name, says xlsx or CSV; a zip with
too many entries, too many expanded bytes or an extreme ratio is refused (zip bomb); XML goes through
defusedxml (openpyxl uses it when installed: no entity expansion). Cells come out as text: cached values
only (data_only, so formulas are never evaluated here), numbers as their shortest round-trip text.

Writing puts numbers in as numbers with the report's places as the number format, and every text cell
through safe_cell (OWASP CSV Injection).
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Iterator, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import defusedxml
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ports.documents import Report, Row
from shasmi.ports.safe_cell import safe_cell

__all__ = ["MAX_COLUMNS", "MAX_ROWS", "SpreadsheetExport", "SpreadsheetParser", "is_xlsx"]

MAX_ROWS = 20_000
MAX_COLUMNS = 60
_MAX_ENTRIES = 2_000
_MAX_EXPANDED = 200 * 1024 * 1024
_MAX_RATIO = 200
_ZIP_MAGIC = b"PK\x03\x04"
_CSV_DELIMITERS = ",;\t|"

assert defusedxml  # imported so openpyxl's XML parsing goes through it (openpyxl.xml.DEFUSEDXML)


def _refuse(why: str) -> ShasmiError:
    return ShasmiError(ProblemType.VALIDATION, "The file can't be read", why)


def is_xlsx(data: bytes) -> bool:
    """Whether the bytes are a zip container (xlsx, xlsm), by signature."""
    return data[:4] == _ZIP_MAGIC


def _guard_zip(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
    except zipfile.BadZipFile:
        raise _refuse("not a valid xlsx file") from None
    if len(infos) > _MAX_ENTRIES:
        raise _refuse("too many parts inside the workbook")
    expanded = sum(i.file_size for i in infos)
    if expanded > _MAX_EXPANDED or any(
        i.compress_size and i.file_size / i.compress_size > _MAX_RATIO for i in infos
    ):
        raise _refuse("the workbook expands too far (zip bomb guard)")


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        text = repr(value)  # shortest text that reads back as the same double: the cell's own digits
        return text[:-2] if text.endswith(".0") else text
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    return str(value).strip()


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _csv_rows(data: bytes) -> Iterator[list[str]]:
    text = _decode(data)
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(text[:4096], _CSV_DELIMITERS)
    except csv.Error:
        dialect = csv.excel
    for n, row in enumerate(csv.reader(io.StringIO(text), dialect)):
        if n >= MAX_ROWS:
            raise _refuse(f"more than {MAX_ROWS} rows")
        yield [c.strip() for c in row[:MAX_COLUMNS]]


class SpreadsheetParser:
    """ImportParserPort for xlsx/xlsm (by signature) and CSV (everything else, UTF-8 or Windows-1252)."""

    def sheets(self, data: bytes) -> list[str]:
        """Visible worksheets in order; a CSV file is the one sheet "CSV"."""
        if not is_xlsx(data):
            return ["CSV"]
        _guard_zip(data)
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            return [ws.title for ws in wb.worksheets if ws.sheet_state == "visible"]
        finally:
            wb.close()

    def rows(self, data: bytes, sheet: str | None) -> Iterator[list[str]]:
        """Each row's cells as text (at most MAX_COLUMNS), for the named sheet or the first visible one."""
        if not is_xlsx(data):
            yield from _csv_rows(data)
            return
        _guard_zip(data)
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            visible = [ws for ws in wb.worksheets if ws.sheet_state == "visible"]
            ws = next((w for w in visible if sheet is None or w.title == sheet), None)
            if ws is None:
                raise _refuse("no such sheet")
            for n, row in enumerate(ws.iter_rows(max_col=MAX_COLUMNS, values_only=True)):
                if n >= MAX_ROWS:
                    raise _refuse(f"more than {MAX_ROWS} rows")
                cells = [_text(v) for v in row]
                while cells and not cells[-1]:
                    cells.pop()  # read-only sheets pad every row to max_col
                yield cells
        finally:
            wb.close()


def _number_format(places: int) -> str:
    return "#,##0" + ("." + "0" * places if places else "")


def _style(ws: Any, r: int, report: Report, row: Row) -> None:
    for i, col in enumerate(report.columns, start=1):
        cell = ws.cell(row=r, column=i)
        if col.kind == "TEXT" and i == 2 and row.depth:
            cell.alignment = Alignment(indent=min(row.depth, 10), wrap_text=True)
        elif col.kind in {"RATE", "AMOUNT"}:
            cell.number_format = _number_format(col.places)
        if row.kind in {"TOTAL", "HEADING"}:
            cell.font = Font(bold=True)


class SpreadsheetExport:
    """ExportPort: CSV rows, and a report as an xlsx sheet."""

    def write_rows(self, header: Sequence[str], rows: Sequence[Sequence[str]]) -> bytes:
        """CSV (UTF-8 with BOM, so Excel opens it as UTF-8), every cell through safe_cell."""
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow([safe_cell(h) for h in header])
        for row in rows:
            writer.writerow([safe_cell(c) for c in row])
        return ("\ufeff" + buffer.getvalue()).encode("utf-8")

    def write_xlsx(self, report: Report) -> bytes:
        """One sheet: title, subtitle, header row (frozen), then the rows; totals in bold."""
        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "Report"
        ws.append([safe_cell(report.title)])
        ws.append([safe_cell(report.subtitle)])
        ws.append([safe_cell(c.title) for c in report.columns])
        for cell in ws[3]:
            cell.font = Font(bold=True)
        ws.freeze_panes = "A4"
        for row in report.rows:
            values: list[object] = []
            for col, value in zip(report.columns, row.cells, strict=True):
                if value is None:
                    values.append(None)
                elif col.kind == "TEXT":
                    values.append(safe_cell(value))
                else:
                    values.append(Decimal(value))  # written as the exact decimal text
            ws.append(values)
            _style(ws, ws.max_row, report, row)
        for note in report.notes:
            ws.append([safe_cell(note)])
        for i, col in enumerate(report.columns, start=1):
            ws.column_dimensions[get_column_letter(i)].width = 10 + 8 * col.width
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
