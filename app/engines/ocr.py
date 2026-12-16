"""Local OCR adapters. No discovery path performs a download."""
import csv
import io
import os
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path
from threading import Event
from typing import Protocol

import pymupdf as pdf
from PIL import Image

from app.core.models import Cancelled, DocumentError, Span
from app.engines.image import png

PRESETS = {"fast": (150, 6), "balanced": (300, 3), "high": (400, 3), "forensic": (400, 3)}
LOW_CONFIDENCE = 70


class OCR(Protocol):
    def recognize(self, image: Image.Image, language: str, dpi: int, psm: int) -> list[Span]: ...
    def orient(self, image: Image.Image, dpi: int) -> Image.Image: ...
    def searchable(self, image: Image.Image, language: str, dpi: int) -> bytes: ...


class Tesseract:
    def __init__(self, tessdata: Path, engine: Path, cancelled: Event):
        self.tessdata = tessdata
        self.cancelled = cancelled
        bundled = engine / "tesseract.exe"
        executable = bundled if bundled.is_file() else shutil.which("tesseract")
        self.executable = str(Path(executable).resolve()) if executable else None

    def _check_language(self, language: str) -> None:
        for entry in language.split("+"):
            if not re.fullmatch(r"[a-zA-Z0-9_]+", entry):
                raise DocumentError("Invalid OCR language code.")
            if not (self.tessdata / f"{entry}.traineddata").is_file():
                raise DocumentError(f"Missing offline model: {entry}.traineddata in models/tessdata.")

    def _run(self, image: Image.Image, language: str, dpi: int, psm: int, output: str, numeric=False) -> bytes:
        self._check_language(language)
        # On Windows the native model loader uses narrow file paths. Launching
        # with a Unicode working directory lets it open models by relative name.
        command = [self.executable, "stdin", "stdout", "--tessdata-dir", ".",
                   "--dpi", str(dpi), "-l", language, "--psm", str(psm)]
        if output:
            command.extend(("-c", f"tessedit_create_{output}=1"))
        if numeric:
            command.extend(("-c", "tessedit_char_whitelist=0123456789.,-+/()"))
        env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              cwd=self.tessdata, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                              env=env) as process:
            payload = png(image)
            while True:
                if self.cancelled.is_set():
                    process.kill()
                    process.communicate()
                    raise Cancelled
                try:
                    result, diagnostics = process.communicate(payload, timeout=.25)
                    break
                except subprocess.TimeoutExpired:
                    payload = None
            if b"Failed loading language" in diagnostics or b"Error opening data file" in diagnostics:
                raise DocumentError(f"Tesseract could not load the requested local models ({language}).")
            if process.returncode:
                raise DocumentError(f"Tesseract failed (exit {process.returncode}).")
        return result

    def orient(self, image: Image.Image, dpi: int) -> Image.Image:
        if not self.executable or not (self.tessdata / "osd.traineddata").is_file():
            return image
        try:
            output = self._run(image, "osd", dpi, 0, "").decode("utf-8")
        except DocumentError:
            return image
        degrees = re.search(r"^Rotate: (90|180|270)\r?$", output, re.MULTILINE)
        return image.rotate(-int(degrees[1]), expand=True) if degrees else image

    def searchable(self, image: Image.Image, language: str, dpi: int) -> bytes:
        self._check_language(language)
        if self.cancelled.is_set():
            raise Cancelled
        if self.executable and (self.tessdata / "pdf.ttf").is_file():
            return self._run(image, language, dpi, 3, "pdf")
        rgb = image.convert("RGB")
        pix = pdf.Pixmap(pdf.csRGB, rgb.width, rgb.height, rgb.tobytes(), False)
        pix.set_dpi(dpi, dpi)
        return pix.pdfocr_tobytes(language=language, tessdata=str(self.tessdata))

    def recognize(self, image: Image.Image, language: str, dpi: int, psm: int) -> list[Span]:
        if not self.executable:
            if psm != 3:
                raise DocumentError("This segmentation setting requires the Tesseract CLI. Use Balanced/High or install the local CLI.")
            with pdf.open(stream=self.searchable(image, language, dpi), filetype="pdf") as document:
                page = document[0]
                sx, sy = image.width / page.rect.width, image.height / page.rect.height
                return [Span(unicodedata.normalize("NFC", w[4]), (w[0] * sx, w[1] * sy, w[2] * sx, w[3] * sy), line=(w[5], w[6]))
                        for w in page.get_text("words", sort=True)]
        return self.recognize_region(image, language, dpi, psm)

    def recognize_region(self, image: Image.Image, language: str, dpi: int, psm: int, numeric=False) -> list[Span]:
        if not self.executable:
            return self.recognize(image, language, dpi, 3)
        data = self._run(image, language, dpi, psm, "tsv", numeric)
        spans = []
        rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), delimiter="\t", quoting=csv.QUOTE_NONE)
        if not rows.fieldnames or not {"level", "text", "conf"} <= set(rows.fieldnames):
            raise DocumentError("Tesseract returned invalid TSV output.")
        for row in rows:
            if row["level"] != "5" or not (row["text"] or "").strip():
                continue
            x, y, w, h = (int(row[key]) for key in ("left", "top", "width", "height"))
            line = tuple(int(row[key]) for key in ("block_num", "par_num", "line_num"))
            spans.append(Span(unicodedata.normalize("NFC", row["text"]), (x, y, x + w, y + h), float(row["conf"]), line))
        return spans
