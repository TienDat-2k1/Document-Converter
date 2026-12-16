"""Extract vector tables and reconstruct raster grids from line masks."""
from collections import defaultdict
from unicodedata import normalize

import cv2
import numpy as np
import pymupdf as pdf
from PIL import Image

from app.core.models import Box, Span, Table, center_in
from app.engines.ocr import LOW_CONFIDENCE


def vector_tables(page: pdf.Page, strategy: str, clip: pdf.Rect | None = None) -> list[Table]:
    options = {"min_words_vertical": 2, "min_words_horizontal": 1} if strategy == "text" else {}
    found = page.find_tables(clip=clip, strategy="text" if strategy == "text" else "lines", **options)
    tables = []
    for source in found.tables:
        if source.col_count < 2 or source.row_count < 2:
            continue
        cells = {(r, c): tuple(box) for r, row in enumerate(source.rows)
                 for c, box in enumerate(row.cells) if box}
        rows = [[normalize("NFC", value or "") for value in row] for row in source.extract()]
        columns = sorted({round(box[0], 2) for box in cells.values()})
        levels = sorted({round(box[1], 2) for box in cells.values()})
        merges = []
        if len(columns) == source.col_count and len(levels) == source.row_count:
            for (r, c), box in cells.items():
                r1 = sum(level < box[3] - 1 for level in levels) - 1
                c1 = sum(column < box[2] - 1 for column in columns) - 1
                if (r1 > r or c1 > c) and all((rr, cc) not in cells
                    for rr in range(r, r1 + 1) for cc in range(c, c1 + 1) if (rr, cc) != (r, c)):
                    merges.append((r, c, r1, c1))
        tables.append(Table(rows, tuple(source.bbox), cells, merges=merges))
    return tables


def make_grid(xs: list[int], ys: list[int], spans: list[Span]) -> Table:
    cells = {(r, c): (x0, y0, x1, y1) for r, (y0, y1) in enumerate(zip(ys, ys[1:]))
             for c, (x0, x1) in enumerate(zip(xs, xs[1:]))}
    words = defaultdict(list)
    for span in spans:
        x = (span.box[0] + span.box[2]) / 2
        y = (span.box[1] + span.box[3]) / 2
        c, r = np.searchsorted(xs, x, side="right") - 1, np.searchsorted(ys, y, side="right") - 1
        if (r, c) in cells:
            words[r, c].append(span)
    rows = [[cell_text(words[r, c]) for c in range(len(xs) - 1)]
            for r in range(len(ys) - 1)]
    uncertain = {cell for cell, entries in words.items()
                 if any(word.confidence is None or word.confidence < LOW_CONFIDENCE for word in entries)}
    return Table(rows, (xs[0], ys[0], xs[-1], ys[-1]), cells, uncertain)


def _axes(mask: np.ndarray, axis: int, threshold: int, offset: int) -> list[int]:
    points = np.flatnonzero(np.count_nonzero(mask, axis=axis) >= threshold)
    bands = np.split(points, np.flatnonzero(np.diff(points) > 2) + 1)
    return [int(np.median(band)) + offset for band in bands if band.size]


def grid_merges(table: Table, xs: list[int], ys: list[int], horizontal: np.ndarray, vertical: np.ndarray, *, margin=2):
    """Join cells only when an internal separator is absent and the union is rectangular."""
    rows, cols = len(ys) - 1, len(xs) - 1
    adjacent = defaultdict(set)
    def connect(first, second):
        adjacent[first].add(second)
        adjacent[second].add(first)
    for r in range(rows):
        top, bottom = ys[r] + 3, ys[r + 1] - 3
        for c in range(cols):
            left, right = xs[c] + 3, xs[c + 1] - 3
            if c + 1 < cols and bottom > top:
                boundary = vertical[top:bottom, max(0, xs[c + 1] - margin):xs[c + 1] + margin + 1]
                if np.count_nonzero(np.any(boundary, axis=1)) < .15 * (bottom - top):
                    connect((r, c), (r, c + 1))
            if r + 1 < rows and right > left:
                boundary = horizontal[max(0, ys[r + 1] - margin):ys[r + 1] + margin + 1, left:right]
                if np.count_nonzero(np.any(boundary, axis=0)) < .15 * (right - left):
                    connect((r, c), (r + 1, c))
    seen = set()
    for cell in adjacent:
        if cell in seen:
            continue
        group, pending = set(), [cell]
        while pending:
            current = pending.pop()
            if current not in group:
                group.add(current)
                pending.extend(adjacent[current] - group)
        seen.update(group)
        r0, r1 = min(r for r, _ in group), max(r for r, _ in group)
        c0, c1 = min(c for _, c in group), max(c for _, c in group)
        if len(group) != (r1 - r0 + 1) * (c1 - c0 + 1) or len(group) == rows * cols:
            continue
        words = [" ".join(table.rows[r][c] for c in range(c0, c1 + 1) if table.rows[r][c])
                 for r in range(r0, r1 + 1)]
        if any(cell in table.uncertain for cell in group):
            table.uncertain.difference_update(group)
            table.uncertain.add((r0, c0))
        for r, c in group:
            table.rows[r][c] = ""
            table.cells.pop((r, c))
        table.cells[r0, c0] = xs[c0], ys[r0], xs[c1 + 1], ys[r1 + 1]
        table.rows[r0][c0] = "\n".join(line for line in words if line)
        table.merges.append((r0, c0, r1, c1))


def raster_tables(image: Image.Image, spans: list[Span], strategy: str, *, allow_empty=False) -> list[Table]:
    if strategy == "text":
        return borderless_tables(spans)
    gray = np.array(image.convert("L"))
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 12)
    height, width = ink.shape
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, max(18, width // 32)), np.uint8))
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((max(18, height // 36), 1), np.uint8))
    horizontal = cv2.morphologyEx(horizontal, cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))
    vertical = cv2.morphologyEx(vertical, cv2.MORPH_CLOSE, np.ones((5, 1), np.uint8))
    contours, _ = cv2.findContours(horizontal | vertical, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    result = []
    for x, y, w, h in sorted((cv2.boundingRect(c) for c in contours), key=lambda b: (b[1], b[0])):
        if w < 60 or h < 28:
            continue
        xs = _axes(vertical[y:y+h, x:x+w], 0, max(12, h // 3), x)
        ys = _axes(horizontal[y:y+h, x:x+w], 1, max(20, w // 3), y)
        if len(xs) < 3 or len(ys) < 3 or len(xs) * len(ys) > 25_000:
            continue
        table = make_grid(xs, ys, spans)
        if allow_empty or any(any(row) for row in table.rows):
            grid_merges(table, xs, ys, horizontal, vertical)
            result.append(table)
    return result or (borderless_tables(spans) if strategy == "auto" else [])


def cell_text(words: list[Span]) -> str:
    groups = span_lines(words)
    groups.sort(key=lambda line: min(word.box[1] for word in line))
    return "\n".join(" ".join(word.text for word in sorted(line, key=lambda word: word.box[0])) for line in groups)


def span_lines(spans: list[Span]) -> list[list[Span]]:
    lines = defaultdict(list)
    for span in spans:
        lines[span.line].append(span)
    return list(lines.values())


def bounds(spans: list[Span]) -> Box:
    return (min(w.box[0] for w in spans), min(w.box[1] for w in spans),
            max(w.box[2] for w in spans), max(w.box[3] for w in spans))


def borderless_tables(spans: list[Span]) -> list[Table]:
    """Infer aligned columns from large gaps across consecutive visual rows."""
    if not spans:
        return []
    height = max(1., float(np.median([s.box[3] - s.box[1] for s in spans])))
    visual_rows: list[list[Span]] = []
    for span in sorted(spans, key=lambda word: (word.box[1] + word.box[3]) / 2):
        if visual_rows and abs((sum(span.box[1::2]) - sum(visual_rows[-1][0].box[1::2])) / 2) < height * .55:
            visual_rows[-1].append(span)
        else:
            visual_rows.append([span])
    candidates: list[list[list[Span]]] = []
    for line in visual_rows:
        groups: list[list[Span]] = []
        for word in sorted(line, key=lambda entry: entry.box[0]):
            if not groups or word.box[0] - groups[-1][-1].box[2] > height * 1.4:
                groups.append([word])
            else:
                groups[-1].append(word)
        candidates.append(groups)

    def aligned(first, second):
        return (first and second and abs(second[0][0].box[1] - first[0][0].box[1]) <= height * 5
                and len(first) == len(second) and all(
                    abs(a[0].box[0] - b[0].box[0]) <= height * 1.5
                    or abs(a[-1].box[2] - b[-1].box[2]) <= height for a, b in zip(first, second)))

    runs: list[list[list[list[Span]]]] = []
    run: list[list[list[Span]]] = []
    index = 0
    while index < len(candidates):
        current = candidates[index]
        anchor = next((row for row in reversed(run) if all(row)), None)
        if anchor and aligned(anchor, current):
            run.append(current)
        elif anchor and index + 1 < len(candidates) and len(current) < len(anchor) and aligned(anchor, candidates[index + 1]):
            positioned = [[] for _ in anchor]
            for group in current:
                matching = [c for c, previous in enumerate(anchor)
                            if abs(group[0].box[0] - previous[0].box[0]) <= height * 1.5
                            or abs(group[-1].box[2] - previous[-1].box[2]) <= height]
                if len(matching) != 1 or positioned[matching[0]]:
                    break
                positioned[matching[0]] = group
            else:
                run.append(positioned)
                index += 1
                continue
            runs.append(run)
            run = [current] if len(current) >= 2 else []
        else:
            if run:
                runs.append(run)
            run = [current] if len(current) >= 2 else []
        index += 1
    if run:
        runs.append(run)
    tables = []
    for group_rows in runs:
        if len(group_rows) < 2:
            continue
        words = [w for row in group_rows for group in row for w in group]
        rows = [[" ".join(w.text for w in group) for group in row] for row in group_rows]
        cells = {(r, c): bounds(group) for r, row in enumerate(group_rows) for c, group in enumerate(row) if group}
        uncertain = {(r, c) for r, row in enumerate(group_rows) for c, group in enumerate(row)
                     if any(w.confidence is not None and w.confidence < LOW_CONFIDENCE for w in group)}
        tables.append(Table(rows, bounds(words), cells, uncertain, sparse=True))
    return tables


def without_tables(spans: list[Span], tables: list[Table]) -> list[Span]:
    def inside(word, table):
        return (center_in(word.box, table.box)
                and (not table.sparse or any(center_in(word.box, cell) for cell in table.cells.values())))
    return [word for word in spans if not any(inside(word, table) for table in tables)]
