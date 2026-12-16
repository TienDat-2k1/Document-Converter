"""Edit source-space dividers on a rectangular recognition grid."""
from math import isclose

from app.core.models import CellOrigin


def split_merged(table, row, column):
    """Restore missing crop boxes from the measured grid when splitting an OCR merge."""
    selected = next((area for area in table.merges if area[0] <= row <= area[2]
                     and area[1] <= column <= area[3]), None)
    if selected is None:
        return False
    r0, c0, r1, c1 = selected
    keys = [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]
    if any(key not in table.cells for key in keys) and (r0, c0) in table.cells:
        box = table.cells[r0, c0]
        def edges(axis, count):
            positions = sorted({x for cell in table.cells.values() for x in cell[axis::2]
                                if box[axis] <= x <= box[axis + 2]})
            if len(positions) == count + 1:
                return positions
            # Leave the user an adjustable guide if no neighbouring row or
            # column contains the divider. Never split the OCR text by length.
            return [box[axis] + (box[axis + 2] - box[axis]) * i / count for i in range(count + 1)]
        xs, ys = edges(0, c1 - c0 + 1), edges(1, r1 - r0 + 1)
        for r, c in keys:
            i, j = c - c0, r - r0
            table.cells[r, c] = xs[i], ys[j], xs[i + 1], ys[j + 1]
            mark_changed(table, (r, c))
    table.merges.remove(selected)
    return True


def change_boundary(table, action, axis, value, target):
    """Apply one divider edit to a copy of the table. Axis 0 is a column edge."""
    if not table.cells or axis not in (0, 1):
        return False
    edges = sorted({coord for box in table.cells.values() for coord in (box[axis], box[axis + 2])})
    if len(edges) < 2:
        return False
    if action == "move":
        edge = min(edges, key=lambda n: abs(n - value))
        if not isclose(edge, value, abs_tol=.01):
            return False
        i = edges.index(edge)
        if (i and target <= edges[i - 1] + 2) or (i + 1 < len(edges) and target >= edges[i + 1] - 2):
            return False
        if isclose(edge, target, abs_tol=.01):
            return False
        for key, box in table.cells.items():
            values = list(box)
            for j in (axis, axis + 2):
                if values[j] == edge:
                    values[j] = target
            if tuple(values) != box:
                table.cells[key] = tuple(values)
                mark_changed(table, key)
        update_bounds(table)
        return True

    height, width = len(table.rows), len(table.rows[0])
    if (table.merges or len(table.cells) != height * width
            or len(edges) != (height if axis else width) + 1):
        return False
    if action == "insert":
        split = next((i for i, (a, b) in enumerate(zip(edges, edges[1:])) if a + 2 < value < b - 2), None)
        if split is None:
            return False
    elif action == "delete":
        split = next((i for i, edge in enumerate(edges[1:-1]) if isclose(edge, value, abs_tol=.01)), None)
        if split is None:
            return False
    else:
        return False

    # Preserve row order and edits. Splitting keeps the current text on the
    # first side. Removing a divider joins both values, including duplicates.
    delta = 1 if action == "insert" else -1
    rows = [[""] * (width + (0 if axis else delta)) for _ in range(height + (delta if axis else 0))]
    cells, origins, warnings = {}, {}, {}
    uncertain, verified = set(), set()
    for key, box in sorted(table.cells.items()):
        r, c = key
        position = r if axis else c
        offset = delta if position > split else 0
        new = (r + offset, c) if axis else (r, c + offset)
        text = table.rows[r][c]
        origin = table.origins.get(key, CellOrigin(text, box))
        bounds = list(box)
        if position == split and action == "insert":
            other = (r + 1, c) if axis else (r, c + 1)
            second = list(box)
            second[axis] = value
            cells[other] = tuple(second)
            bounds[axis + 2] = value
            warnings[other] = {"boundary_changed"}
        if new in cells:
            bounds[axis] = cells[new][axis]
            text = combine(rows[new[0]][new[1]], text)
            origin = CellOrigin(combine(origins[new].text, origin.text), tuple(bounds))
        rows[new[0]][new[1]] = text
        cells[new], origins[new] = tuple(bounds), origin
        if key in table.uncertain:
            uncertain.add(new)
        if key in table.warnings:
            warnings.setdefault(new, set()).update(table.warnings[key])
        if position == split or (action == "delete" and position == split + 1):
            warnings.setdefault(new, set()).add("boundary_changed")
        elif key in table.verified:
            verified.add(new)
    table.rows, table.cells, table.origins = rows, cells, origins
    table.warnings, table.uncertain, table.verified = warnings, uncertain, verified
    update_bounds(table)
    return True


def combine(first, second):
    return "\n".join(text for text in (first, second) if text)


def mark_changed(table, key):
    table.verified.discard(key)
    table.warnings.setdefault(key, set()).add("boundary_changed")


def update_bounds(table):
    boxes = table.cells.values()
    table.box = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                 max(b[2] for b in boxes), max(b[3] for b in boxes))

