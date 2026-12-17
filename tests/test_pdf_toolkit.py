"""Acceptance fixtures for native edits, offline exports and the Qt page workflow."""
import hashlib
import json
import socket
from dataclasses import replace
from io import BytesIO
from threading import Event

import pymupdf as pdf
import pytest
from PIL import Image

from app.core.models import Cancelled, DocumentError
from app.engines.pdf_inspection import candidates, inspect_source
from app.services.pdf_export import prepare_export
from app.services.pdf_plan import PageRef, ToolkitOptions
from app.services.toolkit import toolkit


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Unexpected network connection")
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source.pdf"
    with pdf.open() as doc:
        for i in range(4):
            page = doc.new_page(width=300 + (i % 2)*40, height=400)
            if i < 3:
                page.insert_text((35, 75), f"Native page {i+1}", fontsize=15)
        doc[0].insert_link({"kind": pdf.LINK_URI, "uri": "https://example.invalid", "from": pdf.Rect(10, 10, 110, 30)})
        doc[0].add_text_annot((150, 150), "Review note")
        widget = pdf.Widget()
        widget.field_name, widget.field_type = "sample", pdf.PDF_WIDGET_TYPE_TEXT
        widget.rect, widget.field_value = pdf.Rect(30, 200, 130, 230), "field value"
        doc[0].add_widget(widget)
        doc[1].set_rotation(90)
        doc.set_toc([[1, "Begin", 1], [1, "End", 4]])
        doc.set_metadata({"title": "Keep title", "author": "Remove author"})
        doc.set_xml_metadata("<sample>Remove XMP</sample>")
        doc.save(path)
    return path


def run(path, op, pages="", settings=None, *, password="", region=None, label="Nhãn", sources=None, stop=None, progress=None):
    return toolkit(op, sources or [path], path.parent / "out", pages, password, region, 90, label,
                   stop or Event(), progress or (lambda *_: None), settings=settings)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_native_edits_and_structure(source):
    before = digest(source)
    result = run(source, "rotate", "2")[0]
    with pdf.open(result) as doc:
        assert [p.rotation for p in doc] == [0, 180, 0, 0]
        assert doc.get_toc() == [[1, "Begin", 1], [1, "End", 4]]
        page = doc[0]
        assert page.first_widget.field_value == "field value" and page.first_annot.info["content"] == "Review note"
        assert page.get_links()[0]["uri"] == "https://example.invalid"
    chunks = run(source, "split", "1-2,3-4", ToolkitOptions(split="ranges"))
    with pdf.open(chunks[0]) as doc:
        assert len(doc) == 2 and doc.get_toc() == [[1, "Begin", 1]]
        assert doc[0].get_links() and doc[0].first_widget and doc[0].first_annot
    assert len(run(source, "split", settings=ToolkitOptions(split="count", chunk=3))) == 2
    with pdf.open(run(source, "extract", "odd")[0]) as doc:
        assert len(doc) == 2 and "Native page 3" in doc[1].get_text()
    with pdf.open(run(source, "delete", "even")[0]) as doc:
        assert len(doc) == 2 and "Native page 1" in doc[0].get_text()
    assert digest(source) == before
    with pytest.raises(DocumentError):
        run(source, "delete")
    with pytest.raises(DocumentError):
        run(source, "rotate", "0,50")


def test_composed_order_and_independent_copies(source):
    other = source.with_name("extra.pdf")
    with pdf.open() as doc:
        doc.new_page().insert_text((40, 50), "Inserted page")
        doc.set_toc([[1, "Inserted", 1]])
        doc.save(other)
    order = (PageRef(source, 1, 90), PageRef(other, 0), PageRef(None), PageRef(source, 1), PageRef(source, 0))
    with pdf.open(run(source, "organize", settings=ToolkitOptions(order=order), sources=[source, other])[0]) as doc:
        assert len(doc) == 5
        assert [p.rotation for p in doc] == [180, 0, 0, 90, 0]
        assert [p.get_text().splitlines()[0] if p.get_text() else "" for p in doc] == [
            "Native page 2", "Inserted page", "", "Native page 2", "Native page 1"]
    with pdf.open(run(source, "merge", sources=[source, other])[0]) as doc:
        assert doc.get_toc()[-1] == [1, "Inserted", 5]
    with pdf.open(run(source, "reverse")[0]) as doc:
        assert "Native page 1" in doc[-1].get_text()


@pytest.mark.parametrize("paper,dimensions", [("A4", (595, 842)), ("A3", (842, 1191)),
                                              ("Letter", (612, 792)), ("custom", (450, 700))])
def test_paper_sizes_and_rotated_content(source, paper, dimensions):
    opts = ToolkitOptions(paper=paper, width=450, height=700)
    with pdf.open(run(source, "resize", "2", opts)[0]) as doc:
        assert tuple(doc[1].rect)[2:] == dimensions
        assert "Native page 2" in doc[1].get_text()
        assert doc[0].first_widget and doc.get_toc()[0][1] == "Begin"


def test_numbering_and_stamps(source):
    opts = ToolkitOptions(pattern="P {n} / {total}", position="top-right", size=15, start=7)
    with pdf.open(run(source, "number", "2,4", opts)[0]) as doc:
        assert "P 7 / 4" in doc[1].get_text() and "P 8 / 4" in doc[3].get_text()
        assert not doc[0].search_for("P 7")
        assert (doc[1].search_for("P 7 / 4")[0] * doc[1].rotation_matrix).y0 < 40
    for op in ("header", "footer", "watermark"):
        with pdf.open(run(source, op, "2", opts)[0]) as doc:
            assert "Nhãn" in doc[1].get_text()
    image = source.with_suffix(".png")
    Image.new("RGB", (100, 60), "green").save(image)
    with pdf.open(run(source, "image_mark", "1,2", replace(opts, image=image))[0]) as doc:
        assert doc[0].get_images() and not doc[2].get_images()


def test_resize_keeps_fields_and_links_and_crop_uses_display_space(source):
    with pdf.open(run(source, "resize", "1,4")[0]) as doc:
        page = doc[0]
        assert page.get_links()[0]["uri"] == "https://example.invalid"
        assert page.first_widget.field_value == "field value"
        assert doc[3].rect.width == 595 and not doc[3].get_text()
    region = (.1, .2, .7, .8)
    with pdf.open(source) as original, pdf.open(run(source, "crop", "2", region=region)[0]) as doc:
        expected = original[1].get_pixmap(clip=pdf.Rect(40, 68, 280, 272), alpha=False)
        actual = doc[1].get_pixmap(alpha=False)
        assert (expected.width, expected.height, expected.samples) == (actual.width, actual.height, actual.samples)


def test_protection_metadata_and_inspection(source):
    opts = ToolkitOptions(user_password="reader", owner_password="owner", printing=False, copying=False, modifying=False)
    path = run(source, "protect", settings=opts)[0]
    info = inspect_source(path, allow_locked=True)
    assert info["encrypted"] and info["locked"] and info["pages"] == 4
    with pdf.open(path) as doc:
        assert doc.needs_pass and not doc.authenticate("wrong")
        assert doc.authenticate("reader") and not doc.permissions & (pdf.PDF_PERM_COPY | pdf.PDF_PERM_PRINT | pdf.PDF_PERM_MODIFY)
    with pytest.raises(DocumentError):
        run(path, "unlock", password="wrong")
    with pdf.open(run(path, "unlock", password="reader")[0]) as doc:
        assert not doc.needs_pass and "Native page" in doc[0].get_text()
    with pdf.open(run(source, "metadata", settings=ToolkitOptions(metadata=("author", "XMP")))[0]) as doc:
        assert not doc.metadata["author"] and not doc.get_xml_metadata() and doc.metadata["title"] == "Keep title"
    info = json.loads(run(source, "info")[0].read_text("utf-8"))
    assert info["pages"] == 4 and info["page_sizes"] and info["metadata"]["title"] == "Keep title"
    assert json.loads(run(path, "info")[0].read_text("utf-8"))["locked"]


def test_candidates_compare_and_extract(source):
    with pdf.open(source) as doc:
        doc.fullcopy_page(2)
        copy = source.with_name("almost.pdf")
        doc.save(copy)
    quiet = lambda *_: None
    assert candidates(copy, "", "duplicates", Event(), quiet) == [(5, 3)]
    assert candidates(copy, "", "blanks", Event(), quiet) == [(4, None)]
    for mode in ("visual", "text"):
        report = run(source, "compare", sources=[source, copy], settings=ToolkitOptions(compare=mode))[0]
        assert json.loads(report.read_text("utf-8"))["differences"] == [{"page": 5, "change": "added"}]
    assert "Native page 2" in run(source, "text", "2")[0].read_text("utf-8")
    image = source.with_suffix(".png")
    Image.new("RGB", (80, 60), "green").save(image)
    mark = run(source, "image_mark", "2", ToolkitOptions(image=image))[0]
    with Image.open(run(mark, "images", "2")[0]) as extracted:
        assert extracted.size == (80, 60)


def test_large_scan_and_cancellation(tmp_path):
    path = tmp_path / "large.pdf"
    raster = Image.effect_noise((2250, 1800), 72).convert("RGB")
    stream = BytesIO()
    raster.save(stream, format="PNG", compress_level=0)
    with pdf.open() as doc:
        page = doc.new_page(width=540, height=432)
        page.insert_image(page.rect, stream=stream.getvalue())
        page.insert_text((15, 32), "Searchable scan")
        for i in range(350):
            doc.new_page().insert_text((24, 64), f"Page {i+2}")
        doc.save(path)
    assert path.stat().st_size > 10_000_000
    sizes = []
    for quality in ("high", "balanced", "small"):
        result = run(path, "compress", settings=ToolkitOptions(quality=quality))[0]
        sizes.append(result.stat().st_size)
        with pdf.open(result) as doc:
            assert len(doc) == 351 and doc[0].get_images() and doc[0].search_for("Searchable scan")
            assert doc[-1].search_for("Page 351")
    assert sizes[2] < sizes[1] < sizes[0]
    stop = Event()
    before = set((tmp_path / "out").iterdir())
    with pytest.raises(Cancelled):
        run(path, "split", stop=stop, progress=lambda n, total: stop.set() if n == 3 else None)
    assert set((tmp_path / "out").iterdir()) == before


def test_no_source_overwrite_or_collision(source):
    kwargs = dict(sources=[source], directory=source.parent, selection="1", password="", region=None,
                  angle=90, label="", stop=Event(), progress=lambda *_: None)
    previous = source.with_name("source-rotate.pdf")
    previous.write_bytes(b"existing")
    before = digest(source)
    target = toolkit("rotate", **kwargs)[0]
    assert target.name == "source-rotate (2).pdf" and previous.read_bytes() == b"existing" and digest(source) == before
    assert not list(source.parent.glob(".dcpro-*"))


def test_batch_same_name_and_rollback(tmp_path, source):
    other = tmp_path / "more" / source.name
    other.parent.mkdir()
    with pdf.open() as doc:
        doc.new_page().insert_text((20, 50), "Other input")
        doc.save(other)
    directory = tmp_path / "results"
    def prepare(expression):
        return prepare_export("extract", [[source], [other]], directory, expression, "", None,
                              90, "", ToolkitOptions(), Event(), lambda *_: None)
    with pytest.raises(DocumentError, match="Invalid page selection"):
        prepare("2")
    assert not list(directory.iterdir())
    prepared = prepare("1")
    try:
        files = prepared.publish(Event())
        assert len(set(files)) == 2 and set(files.source_by_output.values()) == {source, other}
        for file in files:
            with pdf.open(file) as doc:
                marker = "Other input" if files.source_by_output[file] == other else "Native page 1"
                assert marker in doc[0].get_text()
    finally:
        prepared.discard()
    assert set(directory.iterdir()) == set(files)
