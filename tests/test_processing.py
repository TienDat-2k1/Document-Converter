"""Synthetic fixtures contain no workplace documents or personal information."""
import csv
import hashlib
import socket
import shutil
from contextlib import closing
from datetime import datetime
from pathlib import Path
from threading import Event

import pymupdf as pdf
import pytest
from docx import Document
from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont

from app.core.models import Cancelled, DocumentError, ExportOptions, Options, Paths, Span, page_numbers
from app.database.storage import Storage
from app.engines.image import prepare
from app.engines.ocr import Tesseract
from app.engines.table import raster_tables
from app.services.documents import Documents, Output
from app.services.extraction import extract
from app.services.toolkit import toolkit

ROOT = Path(__file__).resolve().parents[1]
FONT = Path("C:/Windows/Fonts/arial.ttf")
HEADERS = ("CCCD", "Ngày giao dịch", "Số tiền")
REFERENCE = "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM"


@pytest.fixture
def service(monkeypatch):
    def blocked(*args, **kwargs):
        raise OSError("network unavailable in processing tests")
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    return Documents(Paths(ROOT), Event(), lambda done, total: None)


def put_text(page, at, text, size=11):
    page.insert_text(at, text, fontsize=size, fontname="TestArial", fontfile=str(FONT))


def make_table(page, index, ruled=True):
    rows = [HEADERS, ("001234567890", "05/11/2026", "1.200.000"), ("001234567890", "05/11/2026", "1.200.000")]
    if index == 1:
        rows.append(("004321000001", "06/11/2026", "530,5"))
    xs = (30, 170, 320, 460)
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            put_text(page, (xs[c] + 7, 100 + r * 28), text)
    if ruled:
        for r in range(len(rows) + 1):
            y = 82 + r * 28
            page.draw_line((xs[0], y), (xs[-1], y))
        for x in xs:
            page.draw_line((x, 82), (x, 82 + len(rows) * 28))


@pytest.fixture
def native(tmp_path):
    path = tmp_path / "tài liệu.pdf"
    with pdf.open() as doc:
        for i in range(2):
            page = doc.new_page()
            put_text(page, (30, 40), REFERENCE)
            put_text(page, (30, 62), "Mã hồ sơ: HS0001")
            make_table(page, i)
        doc.save(path)
    return path


@pytest.fixture
def scan(tmp_path):
    if not FONT.is_file():
        pytest.skip("Windows Arial font needed for the Vietnamese synthetic fixture.")
    image = Image.new("RGB", (1500, 900), "white")
    draw = ImageDraw.Draw(image)
    for index, line in enumerate([
        REFERENCE, "Độc lập - Tự do - Hạnh phúc", "Thông báo về chuyển đổi tài liệu",
        "Thông tin được xử lý trên máy tính.", "Tài liệu thử nghiệm nhận dạng tiếng Việt.",
        "Mã hồ sơ: HS-0001", "Xin cảm ơn.",
    ]):
        draw.text((95, 70 + 93 * index), line, font=ImageFont.truetype(str(FONT), 46), fill="black")
    source = tmp_path / "bản quét.png"
    image.save(source)
    return source


def models_ready():
    return all((ROOT / "models/tessdata" / f"{lang}.traineddata").exists() for lang in ("vie", "eng"))


def edit_distance(reference, actual):
    previous = list(range(len(actual) + 1))
    for i, token in enumerate(reference, 1):
        current = [i]
        for j, other in enumerate(actual, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (token != other)))
        previous = current
    return previous[-1]


def test_page_selection_and_cancel(tmp_path):
    assert page_numbers("3,1-2,3", 3) == [2, 0, 1]
    assert page_numbers("3,1-2,3", 3, repeated=True) == [2, 0, 1, 2]
    for expression in ("0", "1,,2", "5", "3-2"):
        with pytest.raises(DocumentError):
            page_numbers(expression, 3)
    output = Output(tmp_path)
    stop = Event()
    with pytest.raises(Cancelled), output.staging() as stage:
        (stage / "cancelled.txt").write_text("text")
        stop.set()
        output.publish(stage, stop)
    assert list(tmp_path.iterdir()) == []


def test_office_native_and_identifiers(native, service, tmp_path):
    out = tmp_path / "output"
    source_hash = hashlib.sha256(native.read_bytes()).hexdigest()
    result = service.convert(native, out, "docx", Options(), ExportOptions())[0]
    word = Document(result)
    assert [p.text for p in word.paragraphs].count(REFERENCE) == 2
    assert len(word.tables) == 2 and word.tables[0].cell(1, 0).text == "001234567890"
    layout = service.convert(native, out, "docx", Options(), ExportOptions(layout=True))[0]
    assert layout != result and len(Document(layout).inline_shapes) == 2
    settings = ExportOptions(sheet_mode="group", source_page=True)
    result = service.convert(native, out, "xlsx", Options(), settings)[0]
    sheet = load_workbook(result).active
    assert sheet.max_row == 6
    assert sheet["A2"].value == "001234567890" and sheet["A2"].data_type == "s"
    assert sheet["B2"].value == datetime(2026, 11, 5)
    assert sheet["C2"].value == 1_200_000
    assert sheet["D4"].value == 2
    assert sheet.freeze_panes == "A2" and len(sheet.tables) == 1
    result = service.convert(native, out, "csv", Options(), settings)[0]
    with result.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream))[2][0] == "001234567890"
    assert hashlib.sha256(native.read_bytes()).hexdigest() == source_hash


def test_borderless_region_and_invalid_pdf(tmp_path, service):
    source = tmp_path / "no-lines.pdf"
    with pdf.open() as doc:
        make_table(doc.new_page(), 0, ruled=False)
        doc.save(source)
    pages = list(service.analyze(source, Options(table_strategy="text", crop=(0, .08, .9, .23))))
    assert pages[0].tables
    assert any("001234567890" in row for table in pages[0].tables for row in table.rows)
    bad = tmp_path / "corrupt.pdf"
    bad.write_text("invalid pdf")
    with pytest.raises(pdf.FileDataError):
        list(service.analyze(bad, Options()))


@pytest.mark.skipif(not models_ready(), reason="Requires installed local vie and eng model files.")
def test_vietnamese_scan_ocr_and_searchable(scan, service, tmp_path, capsys):
    with closing(service.analyze(scan, Options(deskew=False, auto_rotate=False), review=True, tables=False)) as pages:
        page = next(pages)
    line = min(page.text.splitlines(), key=lambda text: edit_distance(REFERENCE, text))
    cer = edit_distance(REFERENCE, line) / len(REFERENCE)
    wer = edit_distance(REFERENCE.split(), line.split()) / len(REFERENCE.split())
    print(f"Synthetic Vietnamese header CER={cer:.3f}, WER={wer:.3f}")
    assert cer < .1 and wer < .1 and page.preview and page.spans
    if (ROOT / "models/engine/tesseract.exe").is_file():
        assert any(span.confidence is not None for span in page.spans)
    target = service.convert(scan, tmp_path, "searchable", Options(), ExportOptions())[0]
    with pdf.open(target) as document:
        assert len(document) == 1
        assert document[0].search_for("VIỆT NAM")
        assert document[0].get_images()
    pdf_source = service.convert(scan, tmp_path, "pdf", Options(), ExportOptions())[0]
    target = service.convert(pdf_source, tmp_path, "searchable", Options(), ExportOptions())[0]
    with pdf.open(pdf_source) as original, pdf.open(target) as document:
        assert document[0].search_for("VIỆT NAM")
        assert original[0].get_pixmap().samples == document[0].get_pixmap().samples
    with capsys.disabled():
        print(f"Vietnamese synthetic header CER={cer:.3f}, WER={wer:.3f}")


@pytest.mark.skipif(not models_ready(), reason="Requires installed local vie and eng model files.")
def test_degraded_scan_and_rotated_osd(scan, service, tmp_path):
    with Image.open(scan) as image:
        skewed = image.rotate(4, fillcolor="white")
        adjusted = prepare(skewed, Options(deskew=True, shadow=True, contrast=True, binarize=True))
        assert adjusted.getbbox() and adjusted.size != skewed.size
        degraded = image.resize((900, 540)).rotate(4, fillcolor="white")
        path = tmp_path / "low-quality.jpg"
        degraded.save(path, quality=35)
        rotated = tmp_path / "rotated.png"
        image.rotate(90, expand=True).save(rotated)
    result = list(service.analyze(path, Options(denoise=True, contrast=True), tables=False))[0]
    assert "VIỆT NAM" in result.text
    if service.ocr.executable:
        result = list(service.analyze(rotated, Options(), tables=False))[0]
        assert "VIỆT NAM" in result.text


@pytest.mark.skipif(not models_ready(), reason="Requires installed local vie and eng model files.")
def test_scan_table_cell_recovery(native, service, tmp_path):
    source = tmp_path / "scan-only.pdf"
    with pdf.open(native) as original, pdf.open() as document:
        page = original[0]
        target = document.new_page(width=page.rect.width, height=page.rect.height)
        target.insert_image(target.rect, stream=page.get_pixmap(dpi=220).tobytes("png"))
        document.save(source)
    pages = list(service.analyze(source, Options(table_strategy="lines")))
    expected = [list(HEADERS), ["001234567890", "05/11/2026", "1.200.000"],
                ["001234567890", "05/11/2026", "1.200.000"]]
    table = pages[0].tables[0]
    assert len(table.rows) == len(expected) and all(len(row) == 3 for row in table.rows)
    matches = sum(a == b for row, ground in zip(table.rows, expected) for a, b in zip(row, ground))
    print(f"Synthetic scan cell match: {matches}/9")
    assert matches >= 7, table.rows


def test_scan_grid_detects_a_merged_header():
    image = Image.new("RGB", (600, 340), "white")
    draw = ImageDraw.Draw(image)
    for y in (20, 90, 160, 230):
        draw.line((20, y, 500, y), fill="black", width=3)
    for x in (20, 500):
        draw.line((x, 20, x, 230), fill="black", width=3)
    draw.line((260, 90, 260, 230), fill="black", width=3)
    spans = [Span("Header", (35, 36, 102, 63), 92), Span("Cell", (35, 105, 88, 131), 91),
             Span("Value", (275, 105, 320, 131), 91)]
    table = raster_tables(image, spans, "lines")[0]
    assert table.merges == [(0, 0, 0, 1)]
    assert table.rows[:2] == [["Header", ""], ["Cell", "Value"]]


@pytest.mark.skipif(not models_ready() or not (ROOT / "models/engine/tesseract.exe").is_file()
                    or not (ROOT / "models/tessdata/pdf.ttf").is_file(),
                    reason="Requires the packaged local Tesseract CLI, models and PDF font.")
def test_unicode_model_path(scan, tmp_path):
    directory = tmp_path / "mô hình OCR"
    directory.mkdir()
    for filename in ("vie.traineddata", "eng.traineddata", "pdf.ttf"):
        shutil.copyfile(ROOT / "models" / "tessdata" / filename, directory / filename)
    engine = Tesseract(directory, ROOT / "models/engine", Event())
    with Image.open(scan) as image:
        data = engine.searchable(image, "vie+eng", 300)
        assert any(span.text == "VIỆT" for span in engine.recognize(image, "vie+eng", 300, 3))
    with pdf.open(stream=data, filetype="pdf") as document:
        assert document[0].search_for("VIỆT NAM")


def test_toolkit_password_redact_and_large(native, tmp_path):
    encrypted = tmp_path / "locked.pdf"
    with pdf.open(native) as document:
        document.save(encrypted, encryption=pdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="open")
    out = tmp_path / "out"
    def run(operation, sources=None, pages="", region=None, password=""):
        return toolkit(operation, sources or [native], out, pages, password, region, 90, "BẢN SAO", Event(), lambda *_: None)
    with pytest.raises(DocumentError, match="password"):
        run("extract", [encrypted], "1")
    reversed_pdf = run("reorder", [encrypted], "2,1,2", password="open")[0]
    with pdf.open(reversed_pdf) as document:
        assert len(document) == 3 and "004321000001" in document[0].get_text()
    with pdf.open(run("rotate", pages="2")[0]) as document:
        assert document[1].rotation == 90 and not document[0].rotation
    assert len(run("split")) == 2
    with pdf.open(run("merge", [native] * 45)[0]) as document:
        assert len(document) == 90
    target = run("redact", pages="1", region=(.03, .025, .80, .17))[0]
    with pdf.open(target) as document, pdf.open(native) as original:
        assert not document[0].get_text() and not document[0].search_for("HS0001")
        assert not document[1].get_text()
        assert len(document[0].get_images()) == len(document[1].get_images()) == 1
        xref = document[1].get_images()[0][0]
        assert pdf.Pixmap(document, xref).samples == original[1].get_pixmap(dpi=200).samples
    for operation in ("compress", "crop", "number", "watermark", "delete"):
        assert run(operation, pages="1", region=(.08, .08, .92, .92))[0].stat().st_size > 0


def test_extraction_missing_value_and_private_settings(native, service, tmp_path):
    fields = [{"name": "Mã", "pattern": r"Mã hồ sơ:\s*(HS\d+)", "page": 1},
              {"name": "Số", "pattern": r"Không có:\s*(\d+)"}]
    target = extract(service, native, tmp_path, fields, "json", Options())[0]
    import json
    assert json.loads(target.read_text(encoding="utf-8")) == {"Mã": "HS0001", "Số": None}
    storage = Storage(tmp_path / "settings.sqlite")
    assert storage.start("extract", 1) is None
    storage.set("history", True)
    task = storage.start("extract", 1)
    storage.finish(task, "done")
    assert storage.history()[0][1:] == ("extract", "done", 1)
    assert b"HS0001" not in storage.path.read_bytes()
    storage.clear_history()
    assert not storage.history()
