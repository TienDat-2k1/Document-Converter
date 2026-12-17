"""Independently read serialized Office files before a job publishes them."""
import hashlib
from datetime import date, datetime
from decimal import Decimal
from xml.etree import ElementTree
from zipfile import ZipFile

from docx import Document
from docx.oxml.ns import qn
from openpyxl import load_workbook
from openpyxl.utils.escape import unescape

from app.core.models import DocumentError


def valid_excel_table_headers(values):
    """Check ListObject column names without changing the worksheet cells."""
    return (all(isinstance(value, str) and value.strip() and value.isprintable() and unescape(value) == value
                and len(value.encode("utf-16-le")) <= 510 for value in values)
            and len({value.strip().casefold() for value in values}) == len(values))


def _excel_value(cell):
    if cell.data_type == "f":
        raise DocumentError("Workbook verification detected a formula in the exported data.")
    value = cell.value
    if isinstance(value, datetime):
        return ("date", value.date().isoformat())
    if isinstance(value, date):
        return ("date", value.isoformat())
    if isinstance(value, (int, float, Decimal)):
        return ("number", format(Decimal(str(value)).normalize(), "f"))
    return ("text", "" if value is None else value)


def excel_signature(book):
    signature = []
    for sheet in book.worksheets:
        digest = hashlib.sha256()
        for row in sheet.iter_rows():
            digest.update(repr(tuple(_excel_value(cell) for cell in row)).encode("utf-8"))
            digest.update(b"\n")
        signature.append((sheet.title, sheet.max_row, sheet.max_column, digest.digest()))
    return signature


def verify_excel(path, expected, *, picture_count=0):
    with ZipFile(path) as package:
        if package.testzip() is not None:
            raise DocumentError("The generated XLSX archive failed checksum verification.")
        for name in package.namelist():
            if name.startswith("xl/tables/") and name.endswith(".xml"):
                table = ElementTree.fromstring(package.read(name))
                headers = [unescape(column.get("name", "")) for column in table.findall("./{*}tableColumns/{*}tableColumn")]
                if not headers or not valid_excel_table_headers(headers):
                    raise DocumentError("XLSX verification found incompatible Excel Table headers.")
        if picture_count:
            actual = sum(len(ElementTree.fromstring(package.read(name)).findall(".//{*}pic"))
                         for name in package.namelist() if name.startswith("xl/drawings/drawing") and name.endswith(".xml"))
            if actual != picture_count:
                raise DocumentError("XLSX verification found missing image regions.")
    book = load_workbook(path, read_only=True)
    try:
        if excel_signature(book) != expected:
            raise DocumentError("XLSX verification found a change in cells, types or sheet dimensions.")
    finally:
        book.close()


def word_signature(document):
    body = document.element.body
    digest = hashlib.sha256()
    tags = {qn("w:"+name) for name in (
        "t", "tbl", "tr", "tc", "sectPr", "pgSz", "br", "gridSpan", "vMerge",
        "framePr", "tblpPr", "pgMar", "gridCol", "tcW", "trHeight", "shd", "jc",
        "spacing", "ind", "rFonts", "sz", "b", "i", "u")}
    tags.add(qn("wp:extent"))
    for node in body:
        values = [(element.tag, element.text or "", tuple(sorted(element.attrib.items())))
                  for element in node.iter() if element.tag in tags]
        digest.update(repr((node.tag, values)).encode("utf-8"))
    return digest.digest()


def verify_word(path, expected):
    with ZipFile(path) as package:
        if package.testzip() is not None:
            raise DocumentError("The generated DOCX archive failed checksum verification.")
    if word_signature(Document(path)) != expected:
        raise DocumentError("DOCX verification found a change in text, tables, images or page sections.")


def verify_word_grid(table, source):
    """Check native DOCX cells against the recognized grid, including merge continuations."""
    from app.core.quality import safe_merges
    width = max(map(len,source.rows))
    if len(table.columns) != width or len(table.rows) != len(source.rows):
        raise DocumentError("DOCX grid dimensions differ from the recognized table.")
    expected = {}
    for r,c,bottom,right in safe_merges(source):
        for row in range(r,bottom+1):
            expected[row,c] = (right-c+1, None if bottom == r else "restart" if row == r else "continue")
    for r,row in enumerate(table.rows):
        column = 0
        for cell in row._tr.tc_lst:
            span, merge = expected.get((r,column),(1,None))
            if cell.grid_span != span or cell.vMerge != merge:
                raise DocumentError("DOCX cell merge differs from the recognized table.")
            column += span
        if column != width:
            raise DocumentError("DOCX row does not cover the recognized columns.")
