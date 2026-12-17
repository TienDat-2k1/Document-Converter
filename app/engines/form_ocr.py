"""OCR of ruled forms via cropped cells packed with whitespace."""
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import replace
from statistics import mean, median
import re
import unicodedata

import cv2
import numpy as np
from PIL import Image, ImageOps, ImageFilter

from app.core.models import CellOrigin, Options, Table, center_in
from app.core.quality import amount_string, cell_issues, column_type, field_kind, header_key, numeric_identifier, parsed_date
from app.engines.form_grid import FormGrid, quarter_turn
from app.engines.image import prepare, text_ink
from app.engines.ocr import LOW_CONFIDENCE
from app.engines.quality_ocr import region_ocr
from app.engines.table import cell_text, grid_merges, make_grid, span_lines


def _interior(image, box):
    x0, y0, x1, y1 = box
    inset = max(2, min(7, round(min(x1 - x0, y1 - y0) * .035)))
    crop = image.crop((x0 + inset, y0 + inset, x1 - inset, y1 - inset)).convert("L")
    if min(crop.size) < 10:
        return crop
    data = np.array(crop)
    dark = data < 190
    # Only erase page-length rules near the crop boundary; preserve short glyph strokes.
    for pixels, along in ((data, dark), (data.T, dark.T)):
        width = pixels.shape[1]
        boundary = max(2, min(12, round(width * .04)))
        for column in (*range(boundary), *range(width - boundary, width)):
            if np.mean(along[:, column]) > .70:
                pixels[:, column] = 255
    return Image.fromarray(data)


def _packed(engine, images, language, dpi, checkpoint):
    """Try sparse-text OCR on batches rather than spawning a process per cell."""
    results = defaultdict(list)
    batch, height = [], 20

    def flush():
        if not batch:
            return
        checkpoint()
        width = max(crop.width for _, crop, _, _ in batch) + 48
        atlas = Image.new("L", (width, height), 255)
        slots = []
        for key, crop, top, dimensions in batch:
            atlas.paste(crop, (24, top))
            slots.append((key, (22, top - 2, crop.width + 26, top + crop.height + 2),
                          (dimensions[0] / crop.width, dimensions[1] / crop.height)))
        for word in engine.recognize(atlas, language, dpi, 11):
            for key, box, scales in slots:
                if center_in(word.box, box):
                    local = tuple((v - box[i % 2] - 2) * scales[i % 2] for i, v in enumerate(word.box))
                    results[key].append(replace(word, box=local))
                    break

    for key, crop in images:
        dimensions = crop.size
        if max(crop.size) > 1900:
            crop = crop.copy()
            crop.thumbnail((1900, 1900), Image.Resampling.LANCZOS)
        if batch and height + crop.height + 30 > 2300:
            flush()
            batch, height = [], 20
        batch.append((key, crop, height, dimensions))
        height += crop.height + 30
    flush()
    return results


def _orientation_score(readings):
    return sum(min(20, sum(ch.isalpha() for ch in word.text)) * max(0, (word.confidence or 0) - 40)
               for words in readings.values() for word in words)


def orient_form(engine, image, grid, language, dpi, checkpoint):
    """Compare the same cropped text in competing directions; ignore numeric-only votes."""
    rows, cols = len(grid.rows) - 1, len(grid.columns) - 1
    cells = make_grid(grid.columns, grid.rows, []).cells
    samples = []
    for r in sorted({0, 1, rows // 3, rows // 2, rows * 2 // 3, rows - 2, rows - 1}):
        for c in sorted({0, 1, cols // 3, cols // 2, cols - 2, cols - 1}):
            crop = _interior(image, cells[r, c])
            if text_ink(crop) >= 4:
                samples.append(((r, c), crop))
    if not samples:
        return image, grid
    if len(samples) > 16:
        samples = [samples[round(index * (len(samples) - 1) / 15)] for index in range(16)]
    original = _orientation_score(_packed(engine, samples, language, dpi, checkpoint))
    best, chosen = original, 0
    for turn in (2, 1, 3):
        score = _orientation_score(_packed(engine, [(key, quarter_turn(crop, turn)) for key, crop in samples],
                                           language, dpi, checkpoint))
        if score > best:
            best, chosen = score, turn
    if not chosen or best - original < max(260, original * .24):
        return image, grid
    return quarter_turn(image, chosen), grid.turn(chosen, image.width, image.height)


def _score(words, header):
    value = cell_text(words).strip()
    if not value:
        return -1
    confidence = mean(word.confidence or 0 for word in words) - 15 * sum(word.text.strip() in {"|", "¦"} for word in words)
    kind = field_kind(header)
    if kind == "date":
        confidence += 18 if parsed_date(value) else -18
    elif kind == "amount":
        confidence += 18 if amount_string(value, header) else -18
    elif kind == "identifier" and numeric_identifier(header):
        digits = "".join(char for char in value if char.isdecimal())
        confidence += 15 if len(digits) >= 7 and not any(char.isalpha() for char in value) else -18
    return confidence


def _has_weak_outer_line(words, other):
    """Prefer a corroborated reading when only one pass sees a weak extra line."""
    if not other or mean(word.confidence or 0 for word in other) < LOW_CONFIDENCE:
        return False
    lines = sorted(span_lines(words), key=lambda line: min(word.box[1] for word in line))
    if len(lines) < 2:
        return False
    other_text = cell_text(other).split()
    for extra, shared in ((lines[0], lines[1:]), (lines[-1], lines[:-1])):
        if (all((word.confidence or 0) < LOW_CONFIDENCE for word in extra)
                and cell_text([word for line in shared for word in line]).split() == other_text):
            return True
    return False


def recognize_form(engine, image: Image.Image, grid: FormGrid, spans, language, dpi, checkpoint) -> Table:
    """Read individual cells on the recovered grid and retain better-supported text."""
    table = make_grid(grid.columns, grid.rows, spans)
    primary = defaultdict(list)
    for span in spans:
        x = (span.box[0] + span.box[2]) / 2
        y = (span.box[1] + span.box[3]) / 2
        key = bisect_right(grid.rows, y) - 1, bisect_right(grid.columns, x) - 1
        if key in table.cells:
            primary[key].append(span)
    snippets = []
    for key, box in table.cells.items():
        crop = _interior(image, box)
        if text_ink(crop) >= 1:
            snippets.append((key, ImageOps.autocontrast(crop, cutoff=.3)))
    packed = _packed(engine, snippets, language, dpi, checkpoint)
    if not packed:
        return table
    for key, _ in snippets:
        r, c = key
        original, alternative = primary[key], packed[key]
        header = table.rows[0][c] if r else ""
        original_has_extra = _has_weak_outer_line(original, alternative)
        alternative_has_extra = _has_weak_outer_line(alternative, original)
        if original_has_extra or alternative_has_extra:
            table.warnings.setdefault(key, set()).add("ocr_alternative_disagrees")
        if alternative and not alternative_has_extra and (
                original_has_extra or _score(alternative, header) >= _score(original, header) - 3):
            if original and table.rows[r][c] != cell_text(alternative):
                table.origins[key] = CellOrigin(table.rows[r][c], table.cells[key])
                if field_kind(header) != "text":
                    table.warnings.setdefault(key, set()).add("ocr_alternative_disagrees")
            table.rows[r][c] = cell_text(alternative)
            table.uncertain.discard(key)
            if any(word.confidence is None or word.confidence < LOW_CONFIDENCE for word in alternative):
                table.uncertain.add(key)
        if not table.rows[r][c]:
            table.warnings.setdefault(key, set()).add("unreadable_cell")
    return table


def _reading(words):
    """Collapse spacing within lines. Keep distinct lines and repeated values."""
    return "\n".join(" ".join(line.split()) for line in cell_text(words).splitlines() if line.strip())


def _without_edge_rules(words, crop):
    """Ignore a thin rule fragment only on its own line, outside the text."""
    if len(words) < 2:
        return words
    width, height = crop.size
    text = [w for w in words if any(ch.isalnum() for ch in w.text)]
    if not text:
        return words
    top = min(w.box[1] for w in text)
    bottom = max(w.box[3] for w in text)
    kept = []
    for word in words:
        x0, y0, x1, y1 = word.box
        thin = x1 - x0 >= max(width * .15, (y1 - y0) * 18) and y1 - y0 <= height * .025
        outside = y1 <= min(.10 * height, top - .08 * height) or y0 >= max(.90 * height, bottom + .08 * height)
        if thin and outside and re.fullmatch(r"[—–_~\-]+", word.text):
            continue
        kept.append(word)
    return kept


def _variant(crop, options):
    # Evaluate one alternative against the unfiltered cell. Stacking threshold,
    # shadow correction and CLAHE can turn JPEG speckle into entire false lines.
    gray = np.asarray(crop)
    background = np.percentile(gray, 85)
    if background < 208 and options.shadow:
        return prepare(crop, Options(deskew=False, shadow=True)).convert("L")
    if background - np.percentile(gray, 3) < 95:
        return prepare(crop, Options(deskew=False, contrast=True)).convert("L")
    if options.binarize and background < 235:
        return prepare(crop, Options(deskew=False, binarize=True)).convert("L")
    if options.denoise and min(crop.size) >= 90:
        return crop.filter(ImageFilter.MedianFilter(3))
    return ImageOps.autocontrast(crop, cutoff=.2)


def _pattern(value):
    return re.sub(r"\d+", lambda m: "#" * len(m[0]), re.sub(r"[^\W\d_]", "A", value))


def _dominant_patterns(table):
    patterns = {}
    for c, header in enumerate(table.rows[0]):
        if column_type(header) not in {"identifier", "phone", "date", "amount"}:
            continue
        values = [row[c] for row in table.rows[1:] if row[c].strip()]
        if len(values) >= 4:
            pattern, count = Counter(map(_pattern, values)).most_common(1)[0]
            if count >= .75 * len(values):
                patterns[c] = pattern
    return patterns


def _choose_cell(readings, header, pattern):
    candidates = [words for words in readings if _reading(words)]
    if not candidates:
        return [], False
    # Only choose complete observed strings. A column pattern never supplies
    # a missing digit or overwrites two individually plausible numeric readings.
    votes = Counter(_reading(words) for words in candidates)
    best = candidates[0]
    for other in candidates[1:]:
        value, alternate = _reading(best), _reading(other)
        if value == alternate:
            continue
        if _has_weak_outer_line(best, other):
            best = other
        elif _has_weak_outer_line(other, best):
            continue
        elif votes[alternate] > votes[value]:
            best = other
        elif votes[alternate] == votes[value]:
            if pattern and _pattern(alternate) == pattern and _pattern(value) != pattern:
                best = other
            elif not pattern and _score(other, header) > _score(best, header) + 12:
                best = other
    return best, len(votes) > 1 and votes[_reading(best)] < 2


def _valid_field(value, header):
    kind = column_type(header)
    if kind == "date":
        return parsed_date(value)
    if kind == "amount":
        return amount_string(value, header)
    if numeric_identifier(header):
        digits = re.sub(r"[\s.()+-]", "", value)
        return digits if digits.isdecimal() else None
    return None


def _retry_vertical_glyph(words, crop, engine, language, dpi, checkpoint, trace, key):
    """Check one weak, isolated glyph inside prose without a digit whitelist."""
    bars = [w for w in words if w.text == "|"]
    if len(bars) != 1 or (bars[0].confidence or 0) >= LOW_CONFIDENCE:
        return words
    bar = bars[0]
    if not any(w.line == bar.line and any(c.isalpha() for c in w.text) for w in words):
        return words
    x0, y0, x1, y1 = map(round, bar.box)
    height = y1 - y0
    if not (12 <= height <= 120 and 2 <= x1 - x0 <= .55 * height
            and x0 >= 4 and y0 >= 4 and x1 + 4 <= crop.width and y1 + 4 <= crop.height):
        return words
    glyph = crop.crop((x0 - 4, y0 - 4, x1 + 4, y1 + 4))
    ink = (np.asarray(glyph) < 170).sum(axis=1)[4:-4]
    # A straight separator has no widening at the top and bottom.
    stem = np.median(ink[height // 3:2 * height // 3])
    if stem < 1 or min(max(ink[:height // 3]), max(ink[-height // 3:])) <= stem:
        return words
    votes = []
    for factor, mode in ((1, 10), (2, 8)):
        checkpoint()
        sized = glyph.resize((glyph.width * factor, glyph.height * factor), Image.Resampling.LANCZOS)
        trial = engine.recognize(ImageOps.expand(sized, 10, 255), language, dpi, mode)
        trace.setdefault(f"glyph_{mode}", {})[key] = trial
        if len(trial) != 1 or (trial[0].confidence or 0) < 85 or not re.fullmatch(r"\d", trial[0].text):
            return words
        votes.append(trial[0].text)
    if votes[0] != votes[1]:
        return words
    return [replace(w, text=votes[0]) if w is bar else w for w in words]


def _restore_cell_ink(source, clean):
    """Recover isolated glyphs erased by a rule mask, within this cell only."""
    original = np.asarray(source)
    pixels = np.asarray(clean)
    lost = (original < 170) & (pixels >= 230)
    if not lost.any():
        return None
    height, width = pixels.shape
    count, labels, stats, _ = cv2.connectedComponentsWithStats(np.uint8(original < 175))
    restore = np.zeros(count, dtype=bool)
    for i, (x, y, w, h, area) in enumerate(stats[1:], 1):
        # Rules or neighboring ink that enter the cell are attached to its edge.
        if (x == 0 or y == 0 or x + w == width or y + h == height or area < 5
                or w >= 14 * h or h >= 14 * w):
            continue
        component = labels[y:y + h, x:x + w] == i
        restore[i] = np.count_nonzero(component & lost[y:y + h, x:x + w]) >= max(3, area * .045)
    return Image.fromarray(np.where(restore[labels], original, pixels)) if restore.any() else None


def _retry_local_cell(engine, cell, language, dpi, checkpoint, *, numeric, multiline, alternate):
    """Check a questionable cell with independent, padded readings."""
    passes = {}
    readings = {}
    if numeric:
        modes = ((.75, 7, language), (1.4, 7, language), (1.0, 7, "vie"))
    elif multiline:
        modes = ((1.0, 6, "vie"), (1.4, 6, language))
    else:
        modes = ((1.4, 7, "vie"), (.75, 7, language))
    for i, (factor, psm, lang) in enumerate(modes, 1):
        checkpoint()
        size = tuple(max(1, round(n * factor)) for n in cell.size)
        scaled = cell.resize(size, Image.Resampling.LANCZOS)
        words = region_ocr(engine, scaled, (0, 0, *size), lang, dpi, "original", psm, numeric=numeric)
        scale = tuple(n / m for n, m in zip(cell.size, size))
        words = [replace(word, box=tuple(v * scale[j % 2] for j, v in enumerate(word.box))) for word in words]
        passes[f"local_{i}"] = (scaled, words)
        value = _reading(words)
        if value and (not numeric or value.isdecimal()):
            if value == alternate or value in readings:
                return max((words, readings.get(value, [])), key=lambda result: _score(result, "")), passes
            readings[value] = words
    return [], passes


def _without_accents(value):
    return "".join(c for c in unicodedata.normalize("NFD", value) if not unicodedata.combining(c))


def recognize_cells(engine, image, grid, rules, options, dpi, checkpoint, debug=None, *,
                    word_layout=False, aligned_source=None):
    """OCR on a fixed geometry. No OCR token can create a row or a column."""
    table = make_grid(grid.columns, grid.rows, [])
    median_gap = min(median(np.diff(grid.rows)), median(np.diff(grid.columns)))
    margin = max(2, round(median_gap * .09))
    if word_layout:
        margin = max(margin, min(18, round(min(np.diff(grid.columns).min(), np.diff(grid.rows).min())*.24)))
    grid_merges(table, grid.columns, grid.rows, *rules, margin=margin)
    crops = []
    for key, (x0, y0, x1, y1) in table.cells.items():
        inset = 1 if min(x1 - x0, y1 - y0) > 8 else 0
        crop = image.crop((x0 + inset, y0 + inset, x1 - inset, y1 - inset))
        crops.append((key, crop))
    # Retain sparse punctuation and single digits, skipping only clean white space.
    populated = [(key, crop) for key, crop in crops if crop.getextrema()[0] < 190]
    raw = _packed(engine, populated, options.language, dpi, checkpoint)
    primary = {key: _without_edge_rules(raw[key], crop) for key, crop in populated}
    for (r, c), _ in populated:
        table.rows[r][c] = _reading(primary[r, c])
    headers = table.rows[0]
    patterns = _dominant_patterns(table)
    local_vietnamese = aligned_source is not None and "vie" in options.language.split("+")
    restored = {}
    if local_vietnamese:
        source = aligned_source.convert("L")
        for key, box in table.cells.items():
            repaired = _restore_cell_ink(source.crop(box), image.crop(box))
            if repaired is not None:
                restored[key] = repaired
    recovered = _packed(engine, restored.items(), options.language, dpi, checkpoint)
    numeric_columns = set()
    for c in range(len(headers)):
        values = [row[c] for row in table.rows[1:] if row[c]]
        if (header_key(headers[c]) in {"stt", "so thu tu"} or
                len(values) >= 4 and sum(value.isdecimal() for value in values) >= .85 * len(values)):
            numeric_columns.add(c)
    vietnamese = {}
    if "vie" in options.language.split("+") and options.language != "vie":
        identity = [(key, crop) for key, crop in populated
                    if key[0] and column_type(headers[key[1]]) in {"name", "address"}]
        vietnamese = _packed(engine, identity, "vie", dpi, checkpoint)
    retries = []
    for key, crop in populated:
        r, c = key
        words = primary[key]
        entry = table.rows[r][c]
        table.origins[key] = CellOrigin(_reading(raw[key]), table.cells[key])
        if (not words or any((word.confidence or 0) < LOW_CONFIDENCE for word in words)
                or cell_issues(table, r, c) or "|" in entry
                or (r and c in patterns and _pattern(entry) != patterns[c])
                or (key in vietnamese and _reading(vietnamese[key]) != entry)):
            retries.append((key, _variant(crop, options)))
    alternatives = _packed(engine, retries, options.language, dpi, checkpoint)
    blocks = {}
    extra_passes = {}
    digits = {}
    local_images = {}
    for key, crop in crops:
        if key not in primary and key not in restored:
            continue
        r, c = key
        header = headers[c] if r else ""
        kind = column_type(header)
        candidates = [_without_edge_rules(words, crop) for words in
                      (vietnamese.get(key, []), primary.get(key, []), alternatives.get(key, []))]
        pattern = patterns.get(c) if r else None
        best, disputed = _choose_cell(candidates, header, pattern)
        value = _reading(best)
        if r and value and ("|" in value or (kind == "name" and "\n" in value)):
            checkpoint()
            language = "vie" if "vie" in options.language.split("+") else options.language
            blocks[key] = region_ocr(engine, crop, (0, 0, *crop.size), language, dpi, "original", 6)
            alternate = _reading(blocks[key])
            # Discard a weak extra line only when an independent, tightly
            # segmented reading agrees with the remaining text.
            edge_noise = (kind == "name" and alternate and value.startswith(alternate + "\n")
                          and any(word.box[3] > .92 * crop.height and (word.confidence or 0) < LOW_CONFIDENCE
                                  for word in best)
                          and all((word.confidence or 0) >= LOW_CONFIDENCE for word in blocks[key]))
            confirmed = ("|" in value and alternate and "|" not in alternate
                         and alternate in [_reading(words) for words in candidates])
            if _has_weak_outer_line(best, blocks[key]) or edge_noise or confirmed:
                best, value, disputed = blocks[key], alternate, True
            elif "|" in value and crop.width * crop.height < 1_000_000:
                # A short vertical stroke inside a word line can be a legitimate
                # symbol. Only accept a complete reading seen twice at different
                # resolutions, with all other characters unchanged.
                large = crop.resize(tuple(round(n * 1.5) for n in crop.size), Image.Resampling.LANCZOS)
                readings = {alternate: blocks[key]}
                if options.language != language:
                    checkpoint()
                    full = region_ocr(engine, crop, (0, 0, *crop.size), options.language, dpi, "original", 6)
                    readings[_reading(full)] = full
                    extra_passes.setdefault("block_all", {})[key] = full
                for lang in dict.fromkeys((options.language, language)):
                    checkpoint()
                    other = region_ocr(engine, large, (0, 0, *large.size), lang, dpi, "original", 6)
                    extra_passes.setdefault(f"enlarged_{lang}", {})[key] = other
                    alternate = _reading(other)
                    if (alternate in readings and len(value) == len(alternate)
                            and "|" not in alternate and all(a == b or (a == "|" and b.isdecimal())
                                                           for a, b in zip(value, alternate))):
                        best, value, disputed = readings[alternate], alternate, True
                        break
                if "|" in value and kind == "text":
                    checked = _retry_vertical_glyph(best, crop, engine, options.language, dpi,
                                                    checkpoint, extra_passes, key)
                    if checked != best:
                        best, value, disputed = checked, _reading(checked), True
        if r and (kind in {"date", "amount", "phone"} or numeric_identifier(header)):
            if disputed or not _valid_field(value, header):
                checkpoint()
                block = region_ocr(engine, crop, (0, 0, *crop.size), options.language, dpi, "original", 6)
                extra_passes.setdefault("field", {})[key] = block
                reading = _reading(block)
                plausible = {_valid_field(_reading(words), header) for words in candidates}
                plausible.discard(None)
                if (_valid_field(reading, header) and reading in [_reading(words) for words in candidates]
                        and len(plausible) == 1):
                    best, value, disputed = block, reading, False
                elif reading and reading != value:
                    disputed = True
            # The whitelist is a second opinion only. Do not coerce an ambiguous
            # field into a plausible-looking number by deleting its letters.
            if not _valid_field(value, header) and hasattr(engine, "recognize_region"):
                checkpoint()
                numeric = engine.recognize_region(ImageOps.expand(crop, 12, fill=255),
                                                  options.language, dpi, 7, numeric=True)
                digits[key] = numeric
                reading = _reading(numeric)
                if _valid_field(reading, header) and any(reading == _reading(candidate) for candidate in candidates):
                    best = next(candidate for candidate in candidates if reading == _reading(candidate))
                    value = reading
                    disputed = False
                elif reading and value != reading:
                    disputed = True
        if local_vietnamese:
            repaired = restored.get(key)
            alternate = _reading(recovered[key])
            numeric = (r > 0 and kind == "text" and c in numeric_columns
                       and re.fullmatch(r"\S{1,4}", value) and not value.isdecimal()
                       and hasattr(engine, "recognize_region"))
            weak = (best and any((word.confidence or 0) < LOW_CONFIDENCE for word in best)
                    and (disputed or value != _reading(alternatives.get(key, []))))
            if (repaired is not None and alternate != value) or numeric or weak:
                cell = repaired if repaired is not None else crop
                local, passes = _retry_local_cell(engine, cell, options.language, dpi, checkpoint,
                                                 numeric=numeric, multiline="\n" in value or "\n" in alternate,
                                                 alternate="" if numeric else alternate)
                if debug:
                    for name, (surface, words) in passes.items():
                        local_images.setdefault(name, {})[key] = surface
                        extra_passes.setdefault(name, {})[key] = words
                reading = _reading(local)
                if reading and reading != value:
                    typed = kind in {"date", "amount"} or numeric_identifier(header)
                    score, previous = _score(local, header), _score(best, header)
                    accent_only = _without_accents(reading) == _without_accents(value)
                    stronger = score >= previous + 4 or (accent_only and score >= previous)
                    if (not typed or _valid_field(reading, header)) and score >= 75 and (
                            repaired is not None or numeric or stronger):
                        best, value, disputed = local, reading, False
                    else:
                        disputed = True
        table.rows[r][c] = value
        if not value:
            if text_ink(crop) >= 1:
                table.warnings.setdefault(key, set()).add("unreadable_cell")
            continue
        if disputed:
            table.warnings.setdefault(key, set()).add("ocr_alternative_disagrees")
        if "|" in value or re.search(r"[—–_~=\-]{3,}", value):
            table.warnings.setdefault(key, set()).add("possible_rule")
        if pattern and kind in {"identifier", "phone"} and _pattern(value) != pattern:
            table.warnings.setdefault(key, set()).add("identifier_pattern")
        if (sum(_reading(words) == value for words in candidates) < 2
                and any((word.confidence or 0) < LOW_CONFIDENCE for word in best)):
            table.uncertain.add(key)
    if debug:
        debug.readings(table.cells, crops, {"original": raw, "vie": vietnamese, "retry": alternatives,
                                           "block": blocks, "numeric": digits,
                                           "restored": recovered, **extra_passes},
                       variants={"preprocess": dict(retries), "restored": restored, **local_images})
    return table
