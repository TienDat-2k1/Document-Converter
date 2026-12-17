from threading import Event

import pymupdf
from docx import Document
from docx.oxml.ns import qn
from PySide6.QtWidgets import QApplication

from app.core.models import ExportOptions, Options, Page, Paths, Span
from app.engines.word_source import split_columns
from app.exporters.office import word
from app.services.documents import Documents
from app.ui.word_preview import WordPreview


def test_column_gutter_preserves_two_blocks():
    words = [Span("Ministry", (50,20,120,30), 95, (0,)),
             Span("Republic", (340,20,405,30), 96, (0,))]
    result = split_columns(words,600)
    assert result[0].line != result[1].line
    assert [w.text for w in words] == [w.text for w in result]


def test_block_edits_reach_word_xml(tmp_path):
    app = QApplication.instance() or QApplication([])
    page = Page(1,(500,700),"Left\nRight",[],[],coordinate_size=(500,700),
                text_boxes=[(10,20,70,33),(300,20,390,33)])
    editor = WordPreview(lambda vi,en: en)
    editor.load(page)
    editor.choices.setCurrentIndex(1)
    editor.fields["size"].setValue(16)
    editor.fields["y"].setValue(40)
    editor.flags["italic"].setChecked(True)
    editor.order.setValue(1)
    editor.apply()
    path = tmp_path / "edit.docx"
    word(path,[page],ExportOptions(word_mode="hybrid"))
    first,second = [p for p in Document(path).paragraphs if p.text]
    assert (first.text,second.text) == ("Right","Left")
    assert first.runs[0].italic and first.runs[0].font.size.pt == 16
    assert first._p.xpath(".//w:framePr")[0].get(qn("w:y")) == "800"
    editor.close()


def test_native_header_keeps_independent_paragraphs(tmp_path):
    src = tmp_path / "two-columns.pdf"
    with pymupdf.open() as doc:
        p=doc.new_page(width=500,height=700)
        p.insert_text((40,45),"Agency")
        p.insert_text((325,45),"Republic")
        doc.save(src)
    service=Documents(Paths(tmp_path),Event(),lambda *_:None)
    target,=service.convert(src,tmp_path,"docx",Options(),ExportOptions(word_mode="hybrid"))
    paras=[p for p in Document(target).paragraphs if p.text]
    assert [p.text for p in paras]==["Agency","Republic"]
    assert [int(p._p.xpath(".//w:framePr")[0].get(qn("w:x"))) for p in paras]==[800,6500]
