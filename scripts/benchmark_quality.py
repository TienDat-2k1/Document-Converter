"""Repeatable CPU benchmark. Fixtures are synthetic and temporary."""
import argparse
import ctypes
import hashlib
from io import BytesIO
import json
import os
import socket
import sys
import time
import unicodedata
from itertools import chain, zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import pymupdf as pdf
from PIL import Image, ImageDraw, ImageFont, ImageFilter

from app.core.models import Options, Paths
from app.services.documents import Documents

TEXT = (
    "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM",
    "Độc lập - Tự do - Hạnh phúc",
    "Thông báo về chuyển đổi tài liệu",
    "Phường Nguyễn Trãi, Thành phố Hà Nội",
    "Họ và tên: Nguyễn Thị Ánh",
    "Mã hồ sơ: HS0001",
    "Xin cảm ơn.",
)
ROWS = [
    ["CCCD", "Diễn giải", "Số tiền"],
    ["001234567890", "Điều chỉnh\nsố dư", "1.200.000"],
    ["004321000001", "", "530,5"],
]


def peak_memory() -> float | None:
    if os.name != "nt":
        return None
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("peak", "working", "peak_paged", "paged",
                                               "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]
    counts = Counters()
    counts.cb = ctypes.sizeof(counts)
    handle = ctypes.windll.kernel32.GetCurrentProcess
    handle.restype = wintypes.HANDLE
    query = ctypes.windll.psapi.GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    return round(counts.peak / 2**20, 2) if query(handle(), ctypes.byref(counts), counts.cb) else None


def distance(left, right):
    row = list(range(len(right) + 1))
    for index, item in enumerate(left, 1):
        following = [index]
        for column, candidate in enumerate(right, 1):
            following.append(min(row[column] + 1, following[-1] + 1, row[column - 1] + (candidate != item)))
        row = following
    return row[-1]


def normalized(value):
    return " ".join(unicodedata.normalize("NFC", value).split())


def fixtures(root, fontfile):
    with pdf.open() as administrative:
        page = administrative.new_page()
        for index, line in enumerate(TEXT):
            page.insert_text((36, 54 + index * 25), line, fontsize=13, fontname="ArialTest", fontfile=str(fontfile))
        native = root / "administrative.pdf"
        administrative.save(native)
        yield native, TEXT, None, 1
        for dpi in (150, 300):
            scan = root / f"scan-{dpi}.pdf"
            with pdf.open() as scanned:
                target = scanned.new_page()
                target.insert_image(target.rect, stream=page.get_pixmap(dpi=dpi).tobytes("png"))
                scanned.save(scan)
            yield scan, TEXT, None, 1
    image = Image.new("RGB", (1220, 770), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(fontfile), 37)
    for i, line in enumerate(TEXT):
        draw.text((48, 50 + i * 80), line, font=font, fill="black")
    for label, variant in (("skew", image.rotate(5, fillcolor="white")),
                           ("rotated", image.rotate(90, expand=True)),
                           ("degraded", image.resize((700, 442)).filter(ImageFilter.GaussianBlur(.8)))):
        out = root / f"{label}.jpg"
        variant.save(out, quality=35 if label == "degraded" else 88)
        yield out, TEXT, None, 1
    cropped = image.crop((0, 0, image.width, 650))
    with pdf.open() as document:
        page = document.new_page()
        native_line = "Mã định danh gốc: 00O010I"
        page.insert_text((35, 42), native_line, fontsize=8, fontname="ArialTest", fontfile=str(fontfile))
        data = BytesIO()
        cropped.save(data, "PNG")
        page.insert_image(pdf.Rect(30, 80, 560, 370), stream=data.getvalue())
        out = root / "mixed.pdf"
        document.save(out)
    yield out, (native_line, *TEXT), None, 1
    with pdf.open() as document:
        page = document.new_page()
        page.insert_image(pdf.Rect(30, 40, 560, 330), stream=data.getvalue())
        xs, ys = (40, 170, 330, 470), (390, 420, 470, 510)
        for x in xs:
            page.draw_line((x, ys[0]), (x, ys[-1]))
        for y in ys:
            page.draw_line((xs[0], y), (xs[-1], y))
        for r, row in enumerate(ROWS):
            for c, value in enumerate(row):
                for line, word in enumerate(value.splitlines()):
                    page.insert_text((xs[c] + 10, ys[r] + 17 + line * 14), word, fontsize=11,
                                     fontname="ArialTest", fontfile=str(fontfile))
        out = root / "mixed-with-vector-table.pdf"
        document.save(out)
    yield out, TEXT, ROWS, 1
    with pdf.open() as document:
        for _ in range(2):
            page = document.new_page()
            xs, ys = (40, 174, 334, 475), (55, 85, 140, 170)
            for x in xs:
                page.draw_line((x, ys[0]), (x, ys[-1]), color=(.32, .32, .32))
            for y in ys:
                page.draw_line((xs[0], y), (xs[-1], y), color=(.32, .32, .32))
            for r, row in enumerate(ROWS):
                for c, value in enumerate(row):
                    for line, word in enumerate(value.splitlines()):
                        page.insert_text((xs[c] + 9, ys[r] + 19 + 15 * line), word, fontsize=11,
                                         fontname="ArialTest", fontfile=str(fontfile))
        out = root / "multipage-table.pdf"
        document.save(out)
        yield out, (), ROWS * 2, 2
        scanned = root / "scanned-table.pdf"
        with pdf.open() as target:
            image_page = target.new_page()
            image_page.insert_image(image_page.rect, stream=document[0].get_pixmap(dpi=180).tobytes("png"))
            target.save(scanned)
        yield scanned, (), ROWS, 1
    merged_rows = [["BẢNG TỔNG HỢP", "", ""], *ROWS]
    with pdf.open() as document:
        page = document.new_page()
        xs, ys = (40, 174, 334, 475), (50, 82, 112, 162, 195)
        for x in xs:
            page.draw_line((x, ys[0] if x in {xs[0], xs[-1]} else ys[1]), (x, ys[-1]), color=(.5, .5, .5))
        for y in ys:
            page.draw_line((xs[0], y), (xs[-1], y), color=(.5, .5, .5))
        for r, row in enumerate(merged_rows):
            for c, value in enumerate(row):
                for line, word in enumerate(value.splitlines()):
                    page.insert_text((xs[c] + 8, ys[r] + 19 + line * 15), word, fontsize=11,
                                     fontname="ArialTest", fontfile=str(fontfile))
        out = root / "merged-header.pdf"
        document.save(out)
    yield out, (), merged_rows, 1


def evaluate(source, expected_text, expected_rows, expected_pages, engine, preset):
    original = hashlib.sha256(source.read_bytes()).digest()
    start, cpu = time.perf_counter(), time.process_time()
    pages = list(engine.analyze(source, Options(preset=preset), tables=expected_rows is not None))
    result = {"seconds": round(time.perf_counter() - start, 3), "python_cpu_seconds": round(time.process_time() - cpu, 3),
              "pages": len(pages),
              "expected_pages": expected_pages, "unchanged": original == hashlib.sha256(source.read_bytes()).digest()}
    if expected_text:
        reference = normalized(" ".join(expected_text))
        found = normalized(" ".join(page.text for page in pages))
        result["cer"] = round(distance(reference, found) / len(reference), 4)
        result["wer"] = round(distance(reference.split(), found.split()) / len(reference.split()), 4)
    if expected_rows:
        rows = [row for page in pages for table in page.tables for row in table.rows]
        pairs = list(zip_longest(chain.from_iterable(expected_rows), chain.from_iterable(rows)))
        result["cells_exact"] = sum(a is not None and b is not None and normalized(a) == normalized(b) for a, b in pairs)
        result["cells_total"] = len(pairs)
        result["rows"] = len(rows)
        result["expected_rows"] = len(expected_rows)
        result["column_profile_exact"] = [len(row) for row in rows] == [len(row) for row in expected_rows]
        result["merged_ranges"] = sum(len(table.merges) for page in pages for table in page.tables)
        result["identifiers_exact"] = sum(i > 0 and i % 3 == 0 and a and a.isdigit() and a == b
                                          for i, (a, b) in enumerate(pairs) if a)
        result["amounts_exact"] = sum(i % 3 == 2 and a and a[0].isdigit() and a == b
                                      for i, (a, b) in enumerate(pairs) if a)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--preset", default="high")
    parser.add_argument("--rapid-models", type=Path, help="Opt-in experiment with locally provisioned PP-OCRv5 assets.")
    parser.add_argument("--rapid-libraries", type=Path, help="Isolated pip target for the optional experiment.")
    args = parser.parse_args()
    fontfile = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"
    paths = Paths(args.model_root.resolve())
    stop = Event()
    def network_blocked(*args, **kwargs):
        raise OSError("Benchmark networking is disabled.")
    with patch.object(socket.socket, "connect", network_blocked), patch.object(socket, "create_connection", network_blocked):
        engine = Documents(paths, stop, lambda *_: None)
        if args.rapid_models:
            if args.rapid_libraries:
                sys.path.insert(0, str(args.rapid_libraries.resolve()))
            from scripts.benchmark_rapidocr import RapidBenchmarkOCR
            engine = Documents(paths, stop, lambda *_: None, RapidBenchmarkOCR(args.rapid_models.resolve(), engine.ocr))
        with TemporaryDirectory() as scratch:
            results = {source.name: evaluate(source, text, rows, pages, engine, args.preset)
                       for source, text, rows, pages in fixtures(Path(scratch), fontfile)}
    args.output.write_text(json.dumps({"preset": args.preset, "ocr": "rapidocr-latin" if args.rapid_models else "tesseract",
                                      "peak_python_mib": peak_memory(), "cases": results},
                                      indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
