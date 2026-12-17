"""Page identities and validated export plans shared by the grid and PDF writer."""
from dataclasses import dataclass, field
from pathlib import Path

from app.core.models import DocumentError, page_numbers


@dataclass(frozen=True)
class PageRef:
    source: Path | None
    index: int = 0
    rotation: int = 0


@dataclass(frozen=True)
class ToolkitOptions:
    split: str = "pages"
    chunk: int = 1
    quality: str = "high"
    paper: str = "A4"
    width: float = 595
    height: float = 842
    position: str = "bottom-center"
    size: int = 12
    start: int = 1
    pattern: str = "{n}"
    image: Path | None = None
    user_password: str = field(default="", repr=False)
    owner_password: str = field(default="", repr=False)
    printing: bool = True
    copying: bool = True
    modifying: bool = True
    metadata: tuple[str, ...] = ()
    compare: str = "text"
    order: tuple[PageRef, ...] = ()


PAGE_TOOLS = {"extract", "reorder", "delete", "rotate", "split", "crop", "number", "watermark",
              "image_mark", "header", "footer", "resize", "redact", "images", "text"}
OPERATIONS = PAGE_TOOLS | {"merge", "organize", "reverse", "compress", "protect", "unlock",
                           "metadata", "info", "compare", "blanks", "duplicates"}
META_FIELDS = ("title", "author", "subject", "keywords", "creator", "producer", "creationDate", "modDate", "XMP")


def selected_pages(expression, count, repeated=False):
    keyword = expression.strip().lower()
    if keyword == "all":
        return list(range(count))
    if keyword in {"odd", "even"}:
        indices = list(range(int(keyword == "even"), count, 2))
        if not indices:
            raise DocumentError("No pages match the selection.")
        return indices
    return page_numbers(expression, count, repeated=repeated)


def page_groups(operation, expression, count, settings):
    if operation not in OPERATIONS:
        raise DocumentError("Unknown PDF operation.")
    pages = selected_pages(expression if operation in PAGE_TOOLS else "", count, operation == "reorder")
    if operation != "split":
        return [pages]
    if settings.split == "ranges" and expression.strip() and expression.strip().lower() not in {"odd", "even"}:
        return [selected_pages(part, count) for part in expression.split(",")]
    if settings.split == "ranges":
        return [pages]
    size = 1 if settings.split == "pages" else settings.chunk
    if settings.split not in {"pages", "count"} or size < 1:
        raise DocumentError("Invalid split mode or page count.")
    return [pages[i:i + size] for i in range(0, len(pages), size)]


def page_order(operation, sources, counts, groups, settings):
    first = sources[0]
    if operation == "organize":
        order = settings.order
        if any(p.rotation not in {0, 90, 180, 270} or
               (p.source is not None and not 0 <= p.index < counts.get(p.source, 0)) for p in order):
            raise DocumentError("The organizer contains an invalid page.")
    elif operation == "merge":
        order = [PageRef(path, i) for path in sources for i in range(counts[path])]
    else:
        indices = range(counts[first])
        if operation in {"extract", "reorder", "split"}:
            indices = [i for group in groups for i in group]
        elif operation == "delete":
            removed = set(groups[0])
            indices = [i for i in indices if i not in removed]
        elif operation == "reverse":
            indices = reversed(indices)
        order = [PageRef(first, i) for i in indices]
    if not order:
        raise DocumentError("The result must have at least one page.")
    return order
