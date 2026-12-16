"""Conservative reading-order recovery for pages with a stable two-column gutter."""
from app.core.models import Span
from app.engines.table import bounds


def reading_lines(lines: list[list[Span]], width: float) -> list[list[Span]]:
    entries = sorted(((bounds(line), line) for line in lines), key=lambda pair: (pair[0][1], pair[0][0]))
    if not entries:
        return lines
    for split in (width * .5, width * .45, width * .55):
        gutter = width * .025
        left = [box for box, _ in entries if box[2] < split - gutter]
        right = [box for box, _ in entries if box[0] > split + gutter]
        if min(len(left), len(right)) < 3:
            continue
        y0, y1 = max(left[0][1], right[0][1]), min(left[-1][3], right[-1][3])
        if y0 >= y1 or sum(y0 <= box[1] <= y1 for box in left) < 2 or sum(y0 <= box[1] <= y1 for box in right) < 2:
            continue
        ordered, left_zone, right_zone = [], [], []
        for box, line in entries:
            if box[2] < split - gutter:
                left_zone.append(line)
            elif box[0] > split + gutter:
                right_zone.append(line)
            else:
                ordered.extend(left_zone + right_zone)
                left_zone.clear()
                right_zone.clear()
                ordered.append(line)
        return ordered + left_zone + right_zone
    return lines
