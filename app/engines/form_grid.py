"""Recover the geometry of a large ruled form independently of OCR tokens."""
from dataclasses import dataclass
from math import hypot

import cv2
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Rule:
    slope: float
    intercept: float
    start: float
    end: float

    def at(self, coordinate):
        return self.slope * coordinate + self.intercept


@dataclass(frozen=True)
class FormGrid:
    columns: list[int]
    rows: list[int]

    @property
    def box(self):
        return self.columns[0], self.rows[0], self.columns[-1], self.rows[-1]

    def turn(self, quarter: int, width: int, height: int):
        if quarter == 1:  # PIL ROTATE_90 is counterclockwise.
            return FormGrid(self.rows, [width - value for value in reversed(self.columns)])
        if quarter == 2:
            return FormGrid([width - value for value in reversed(self.columns)],
                            [height - value for value in reversed(self.rows)])
        if quarter == 3:
            return FormGrid([height - value for value in reversed(self.rows)], self.columns)
        return self


def quarter_turn(image: Image.Image, quarter: int) -> Image.Image:
    turns = (None, Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_270)
    return image.transpose(turns[quarter]) if quarter else image


def _rule_mask(gray, positions, start, end):
    """Follow each expected rule in a narrow band, including local curvature."""
    span = end - start
    radius = max(3, min(32, round(np.median(np.diff(positions)) * .08)))
    mask = np.zeros_like(gray)
    length = max(15, min(100, span // 32))
    for y in positions:
        top, bottom = max(0, y - radius), min(gray.shape[0], y + radius + 1)
        strip = gray[top:bottom, start:end]
        ink = cv2.threshold(strip, 196, 255, cv2.THRESH_BINARY_INV)[1]
        # Close small gaps in a dotted scan before measuring horizontal runs.
        runs = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1, 4), np.uint8))
        runs = cv2.morphologyEx(runs, cv2.MORPH_OPEN, np.ones((1, length), np.uint8))
        if np.count_nonzero(np.any(runs, axis=0)) < span * .18:
            continue
        # A tall letter near the boundary also passes a short line-opening
        # kernel. Require support along the same track across multiple cells.
        support = np.count_nonzero(runs, axis=1).astype(np.float32)
        peak = int(support.argmax())
        local = np.convolve(support, np.ones(min(5, len(support))), mode="same")
        unsupported = (local < span * .16) | ((support < .18 * support[peak])
                                              & (np.abs(np.arange(len(support)) - peak) > 5))
        runs[unsupported] = 0
        mask[top:bottom, start:end] = cv2.dilate(runs, np.ones((3, 3), np.uint8))
    return mask


def separate_rules(image, grid):
    """Remove only long strokes at measured borders, leaving glyphs inside cells."""
    gray = np.asarray(image.convert("L"))
    x0, y0, x1, y1 = grid.box
    horizontal = _rule_mask(gray, grid.rows, x0, x1)
    vertical = _rule_mask(gray.T, grid.columns, y0, y1).T
    clean = gray.copy()
    clean[(horizontal | vertical) != 0] = 255
    return Image.fromarray(clean), horizontal, vertical


def axis_grid(image):
    """Fallback for already straight, small tables and tightly cropped forms."""
    from app.engines.table import raster_tables

    proposals = raster_tables(image, [], "lines", allow_empty=True)
    for table in proposals:
        x0, y0, x1, y1 = table.box
        if (x1 - x0) * (y1 - y0) < image.width * image.height * .16:
            continue
        xs = sorted({x for box in table.cells.values() for x in box[::2]})
        ys = sorted({y for box in table.cells.values() for y in box[1::2]})
        if (len(xs) != len(table.rows[0]) + 1 or len(ys) != len(table.rows) + 1
                or len(xs) * len(ys) > 600 or min(np.diff(xs)) < 10 or min(np.diff(ys)) < 10):
            continue
        return FormGrid(xs, ys)
    return None


def _rules(segments, ink, center, vertical, tolerance):
    raster = ink.T if vertical else ink
    candidates = []
    for x0, y0, x1, y1 in segments:
        first, a, last, b = (y0, x0, y1, x1) if vertical else (x0, y0, x1, y1)
        dx, dy = int(last) - int(first), int(b) - int(a)
        if abs(dx) <= 1 or abs(dy / dx) > .14:
            continue
        slope = dy / dx
        rule = Rule(slope, float(a) - slope * first, min(first, last), max(first, last))
        sample = np.arange(rule.start, rule.end, 2, dtype=int)
        y = np.rint(rule.at(sample)).astype(int)
        support = np.any([raster[np.clip(y + offset, 0, raster.shape[0] - 1), sample] != 0
                          for offset in (-1, 0, 1)], axis=0)
        if np.mean(support) < .72:
            continue
        candidates.append(rule)
    clusters = []
    for rule in sorted(candidates, key=lambda part: part.at(center)):
        if not clusters or rule.at(center) - clusters[-1][0].at(center) > tolerance:
            clusters.append([])
        clusters[-1].append(rule)
    rules = []
    for group in clusters:
        longest = max(group, key=lambda part: part.end - part.start)
        agreeing = [part for part in group if abs(part.slope - longest.slope) <= .024]
        center_y = float(np.median([part.at(center) for part in agreeing]))
        rules.append(Rule(longest.slope, center_y - longest.slope * center,
                          min(part.start for part in agreeing), max(part.end for part in agreeing)))
    return rules


def _intersection(horizontal, vertical):
    x = (vertical.slope * horizontal.intercept + vertical.intercept) / (1 - vertical.slope * horizontal.slope)
    return x, horizontal.at(x)


def align_form_grid(image: Image.Image, *, check_edges=False) -> tuple[Image.Image, FormGrid | None]:
    """Rectify a well-supported form grid while retaining the margins and annotations."""
    thumb = image.convert("L")
    thumb.thumbnail((1650, 1650), Image.Resampling.LANCZOS)
    gray = np.asarray(thumb)
    h, w = gray.shape
    shorter = min(h, w)
    if shorter < 200:
        return image, None
    binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 35, 11)
    kernel = max(10, shorter // 60)
    horizontal_ink = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((1, kernel), np.uint8))
    vertical_ink = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((kernel, 1), np.uint8))
    segments = cv2.HoughLinesP(horizontal_ink | vertical_ink, 1, np.pi / 720,
                              threshold=max(30, shorter // 22), minLineLength=max(45, shorter // 6),
                              maxLineGap=max(12, shorter // 31))
    if segments is None:
        return image, None
    tolerance = max(4, shorter * .006)
    horizontal = _rules(segments.reshape(-1, 4), horizontal_ink, w / 2, False, tolerance)
    vertical = _rules(segments.reshape(-1, 4), vertical_ink, h / 2, True, tolerance)
    reach = max(10, shorter * .028)

    def crosses(a, b):
        x, y = _intersection(a, b)
        return a.start - reach <= x <= a.end + reach and b.start - reach <= y <= b.end + reach

    for _ in range(2):
        horizontal = [a for a in horizontal if sum(crosses(a, b) for b in vertical) >= 4]
        vertical = [b for b in vertical if sum(crosses(a, b) for a in horizontal) >= 4]
    if min(len(horizontal), len(vertical)) < 5 or len(horizontal) * len(vertical) > 600:
        return image, None
    if check_edges:
        # A scanner-bed edge may cross the extrapolated rows while lying beyond their ink.
        for side in (0, -1):
            while len(vertical) > 3:
                outer, inner = vertical[side], vertical[1 if side == 0 else -2]
                support = []
                for row in horizontal:
                    left, right = sorted((_intersection(row, outer)[0], _intersection(row, inner)[0]))
                    xs = np.arange(max(0, int(left)+2), min(w, int(right)-2))
                    if xs.size:
                        ys = np.rint(row.at(xs)).astype(int)
                        support.append(np.mean(np.any([horizontal_ink[np.clip(ys+d,0,h-1),xs]
                                                       for d in range(-3,4)], axis=0)))
                if not support or np.median(support) >= .25:
                    break
                vertical.pop(side)
    coverage = sum(crosses(a, b) for a in horizontal for b in vertical) / (len(horizontal) * len(vertical))
    if coverage < .85:
        return image, None
    top, bottom, left, right = horizontal[0], horizontal[-1], vertical[0], vertical[-1]
    quad = [_intersection(top, left), _intersection(top, right),
            _intersection(bottom, right), _intersection(bottom, left)]
    src = np.float32([(x * image.width / w, y * image.height / h) for x, y in quad])
    if not cv2.isContourConvex(src) or cv2.contourArea(src) < image.width * image.height * .18:
        return image, None
    for x, y in quad:
        if not (0 <= x <= w and 0 <= y <= h):
            return image, None
    a, b, c, d = src
    width = (hypot(*(b - a)) + hypot(*(c - d))) / 2
    height = (hypot(*(d - a)) + hypot(*(c - b))) / 2
    target = np.float32([(0, 0), (width, 0), (width, height), (0, height)])
    matrix = cv2.getPerspectiveTransform(src, target)
    frame = np.float32([[(0, 0), (image.width, 0), (image.width, image.height), (0, image.height)]])
    canvas = cv2.perspectiveTransform(frame, matrix)[0]
    minimum = np.floor(canvas.min(axis=0))
    maximum = np.ceil(canvas.max(axis=0))
    size = tuple((maximum - minimum).astype(int))
    if min(size) <= 0 or size[0] * size[1] > min(60_000_000, image.width * image.height * 1.45):
        return image, None
    translate = np.eye(3)
    translate[:2, 2] = -minimum
    matrix = translate @ matrix
    intersections = [[_intersection(row, col) for col in vertical] for row in horizontal]
    points = np.float32(intersections) * np.float32([image.width / w, image.height / h])
    fitted = cv2.perspectiveTransform(points.reshape(1, -1, 2), matrix).reshape(points.shape)
    xs = np.rint(np.median(fitted[:, :, 0], axis=0)).astype(int).tolist()
    ys = np.rint(np.median(fitted[:, :, 1], axis=1)).astype(int).tolist()
    # Axis spread distinguishes one homogeneous form from unrelated lines and fractures.
    if (min(np.diff(xs)) < image.width * .008 or min(np.diff(ys)) < image.height * .008
            or np.max(np.ptp(fitted[:, :, 0], axis=0)) > image.width * .025
            or np.max(np.ptp(fitted[:, :, 1], axis=1)) > image.height * .025):
        return image, None
    warped = cv2.warpPerspective(np.asarray(image.convert("RGB")), matrix, size,
                                 flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))
    return Image.fromarray(warped), FormGrid(xs, ys)
