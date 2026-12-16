"""Document Converter Pro desktop entry point."""
import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.models import Paths
from app.database.storage import Storage
from app.ui.window import Window


def smoke_test(window: Window, app: QApplication, paths: Paths) -> None:
    """Exercise the frozen UI and local OCR/export stack with synthetic text."""
    import pymupdf
    from docx import Document
    from openpyxl import load_workbook
    from PIL import Image, ImageDraw, ImageFont

    from app.core.models import ExportOptions, Options
    from app.services.documents import Documents

    for index in range(window.nav.count()):
        window.nav.setCurrentRow(index)
    window.show()
    app.processEvents()
    with TemporaryDirectory(dir=paths.root / "temp") as directory:
        output = Path(directory)
        image = Image.new("RGB", (1000, 240), "white")
        draw = ImageDraw.Draw(image)
        draw.text((36, 65), "DOCUMENT CONVERTER", fill="black", font=ImageFont.truetype("arial.ttf", 56))
        source = output / "synthetic.png"
        image.save(source)
        engine = Documents(paths, Event(), lambda *_: None)
        options = Options(auto_rotate=False, deskew=False)
        docx = engine.convert(source, output, "docx", options, ExportOptions())[0]
        if "DOCUMENT CONVERTER" not in " ".join(p.text for p in Document(docx).paragraphs):
            raise RuntimeError("OCR to Word smoke test failed.")
        searchable = engine.convert(source, output, "searchable", options, ExportOptions())[0]
        with pymupdf.open(searchable) as pdf:
            if not pdf[0].search_for("DOCUMENT CONVERTER"):
                raise RuntimeError("Searchable PDF smoke test failed.")
        table_source = output / "table.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for x in (20, 120, 220):
                page.draw_line((x, 20), (x, 80))
            for y in (20, 50, 80):
                page.draw_line((20, y), (220, y))
            for x, y, text in ((25, 40, "ID"), (125, 40, "Name"), (25, 70, "000123"), (125, 70, "Synthetic")):
                page.insert_text((x, y), text)
            pdf.save(table_source)
        xlsx = engine.convert(table_source, output, "xlsx", options, ExportOptions())[0]
        workbook = load_workbook(xlsx, read_only=True)
        try:
            if workbook.active["A2"].value != "000123":
                raise RuntimeError("Excel identifier smoke test failed.")
        finally:
            workbook.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke-test", action="store_true", help="Check the desktop UI and offline OCR exports.")
    args = parser.parse_args()
    root = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Document Converter Pro")
    app.setFont(QFont("Segoe UI", 10))
    paths = Paths(root)
    try:
        paths.prepare()
        window = Window(paths, Storage(root / "data" / "application.sqlite"))
    except (OSError, ValueError) as error:
        if not args.smoke_test:
            QMessageBox.critical(None, "Document Converter Pro", str(error))
        return 1
    if args.smoke_test:
        try:
            smoke_test(window, app, paths)
        except Exception as error:
            if sys.stderr is not None:
                print(f"Smoke test failed: {error}", file=sys.stderr)
            return 1
        return 0
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
