"""Explicit, local diagnostic captures. Each conversion has its own directory."""
from dataclasses import asdict
import json
from pathlib import Path
from uuid import uuid4

import numpy as np
from PIL import Image, ImageDraw


class PipelineDebug:
    def __init__(self, directory: Path, number: int):
        self.path = directory / f"page-{number:04}-{uuid4().hex[:8]}"
        self.path.mkdir(parents=True, exist_ok=False)

    def write(self, name, data):
        (self.path / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def source(self, image, options, dpi):
        image.save(self.path / "01-source.png")
        self.write("01-source.json", dict(size=image.size, dpi=dpi, language=options.language,
                                         preset=options.preset, crop=options.crop, rotation=options.scan_rotation,
                                         perspective=options.perspective))

    def surface(self, image, clean, rules=None):
        image.save(self.path / "02-aligned.png")
        if rules is not None:
            horizontal, vertical = rules
            Image.fromarray(np.maximum(horizontal, vertical)).save(self.path / "03-rules.png")
        clean.save(self.path / "04-ocr-input.png")

    def readings(self, cells, crops, readings, *, variants=None):
        folder = self.path / "cells"
        folder.mkdir(exist_ok=True)
        for (r, c), image in crops:
            image.save(folder / f"r{r + 1:04}-c{c + 1:03}.png")
        for name, images in (variants or {}).items():
            if not images:
                continue
            variant = self.path / "cell-variants" / name
            variant.mkdir(parents=True, exist_ok=True)
            for (r, c), image in images.items():
                image.save(variant / f"r{r + 1:04}-c{c + 1:03}.png")
        self.cell_boxes = []
        for (r, c), (x, y, x1, y1) in cells.items():
            inset = 1 if min(x1 - x, y1 - y) > 8 else 0
            for word in readings["original"].get((r, c), []):
                self.cell_boxes.append(tuple(v + (x, y)[i % 2] + inset for i, v in enumerate(word.box)))
        self.write("05-cell-ocr.json", [
            dict(row=r + 1, column=c + 1, box=box,
                 passes={name: [asdict(word) for word in words.get((r, c), [])]
                         for name, words in readings.items()})
            for (r, c), box in cells.items()
        ])

    def result(self, image, page):
        drawing = image.convert("RGB")
        draw = ImageDraw.Draw(drawing)
        sx, sy = (length / extent for length, extent in zip(drawing.size, page.coordinate_size))
        def rectangle(box, color):
            draw.rectangle(tuple(v * (sx, sy)[i % 2] for i, v in enumerate(box)), outline=color, width=2)
        for span in page.spans:
            rectangle(span.box, "#E12D45")
        for box in getattr(self, "cell_boxes", []):
            rectangle(box, "#E12D45")
        for i, table in enumerate(page.tables, 1):
            for (r, c), box in table.cells.items():
                rectangle(box, "#007275")
                if not (self.path / "cells").is_dir():
                    folder = self.path / f"table-{i}"
                    folder.mkdir(exist_ok=True)
                    clip = tuple(round(v * (sx, sy)[j % 2]) for j, v in enumerate(box))
                    if clip[2] > clip[0] and clip[3] > clip[1]:
                        image.crop(clip).save(folder / f"r{r + 1:04}-c{c + 1:03}.png")
        drawing.save(self.path / "06-boxes.png")
        self.write("07-raw.json", [asdict(span) for span in page.spans])
        self.write("08-result.json", dict(page=page.number, source=page.source_kind,
                                        size=page.coordinate_size, warnings=sorted(page.warnings),
                                        text=page.text, tables=[dict(rows=t.rows, merges=t.merges, box=t.box,
                                                                    cells=[dict(row=r + 1, column=c + 1, box=box,
                                                                                warnings=sorted(t.warnings.get((r, c), ())),
                                                                                uncertain=(r, c) in t.uncertain)
                                                                           for (r, c), box in t.cells.items()])
                                                                for t in page.tables]))

