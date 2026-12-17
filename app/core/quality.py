"""Quality checks and content-free conversion reports."""
import json
import re
import unicodedata
from collections import Counter
from datetime import date
from difflib import get_close_matches
from pathlib import Path

from app.core.models import DocumentError, Page, Table

IDENTIFIERS = ("cccd", "cmnd", "dien thoai", "phone", "di dong", "tai khoan", "account", "ma ", "code", "dinh danh")
AMOUNTS = ("so tien", "tien thanh toan", "thanh tien", "vnd", "amount", "price", "gia tri", "so du", "don gia")
DECIMAL_VI = r"-?(?:\d{1,3}(?:[. ]\d{3})+|\d+)(?:,\d{1,2})?"
CONFUSABLE = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "S": "5", "B": "8"})
QUALITY_SUFFIX = ".quality.json"


def is_quality_report(path: Path) -> bool:
    # Recognize reports exported before numbered suffixes were moved ahead of .quality.
    return bool(re.search(r"\.quality(?: \(\d+\))?\.json$", path.name, re.IGNORECASE))


def header_key(value: str) -> str:
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", value)
    normalized = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    return " ".join(re.sub(r"[_\-]+", " ", normalized).split())


def field_kind(header: str) -> str:
    key = header_key(header)
    if any(hint in key for hint in IDENTIFIERS) or any(word in {"id", "ma", "sdt"} for word in key.split()):
        return "identifier"
    if key in {"tien", "money"} or "sotien" in key.split() or any(hint in key for hint in AMOUNTS):
        return "amount"
    if key.startswith(("ngay", "date")):
        return "date"
    if any(hint in key for hint in ("ho va ten", "ho ten", "ten nguoi", "dia chi", "diachi", "name", "address")):
        return "identity_text"
    return "text"


def column_type(header: str) -> str:
    """Refine the shared Office types for OCR validation and language choice."""
    key = header_key(header)
    if "sdt" in key.split() or any(hint in key for hint in ("dien thoai", "phone", "di dong")):
        return "phone"
    if any(hint in key for hint in ("dia chi", "diachi", "address")):
        return "address"
    if "ten" in key.split() or "name" in key.split():
        return "name"
    return field_kind(header)


def parsed_date(value: str) -> date | None:
    if not re.fullmatch(r"\d{1,2}([/-])\d{1,2}\1\d{4}|\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        day, month, year = map(int, re.split("[/-]", value))
        return date(year, month, day)
    except ValueError:
        return None


def amount_string(value: str, header: str = "") -> str | None:
    amount = re.sub(r"\s*(?:VND|VNĐ|₫|đ)$", "", value.strip(), flags=re.I)
    if re.fullmatch(DECIMAL_VI, amount):
        return amount
    # COD in these local registers is a whole đồng amount. Accept a comma read
    # as the thousands separator only when every group is exactly three digits.
    if "cod" in header_key(header).split() and re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", amount):
        return amount.replace(",", ".")
    return None


def numeric_identifier(header: str) -> bool:
    key = header_key(header)
    return ("sdt" in key.split()
            or any(hint in key for hint in ("cccd", "cmnd", "dien thoai", "phone", "di dong", "tai khoan", "account")))


def usable_header(table: Table) -> bool:
    if not table.rows:
        return False
    entries = [(c, value) for c, value in enumerate(table.rows[0]) if value.strip()]
    if not entries:
        return False
    doubtful = [(c, value) for c, value in entries if (0, c) in table.uncertain and (0, c) not in table.verified]
    if len(doubtful) * 2 < len(entries):
        return True
    labels = sum(field_kind(value) != "text" or header_key(value).startswith(("noi dung", "ghi chu", "stt"))
                 for _, value in entries)
    return labels >= 2


def cell_issues(table: Table, r: int, c: int) -> set[str]:
    key = r, c
    warnings = set(table.warnings.get(key, ()))
    value = table.rows[r][c].strip()
    if key in table.uncertain:
        warnings.add("low_confidence")
    if key not in table.cells and value and key not in table.origins:
        warnings.add("source_coordinate_missing")
    if any(ch == "\ufffd" or unicodedata.category(ch) == "Co" for ch in value):
        warnings.add("replacement_character")
    if r > 0 and c < len(table.rows[0]) and value and usable_header(table):
        header = table.rows[0][c]
        kind = field_kind(header)
        if kind == "identifier" and numeric_identifier(header):
            digits = re.sub(r"[\s.()+-]", "", value)
            if (not digits.isdigit() or ("cccd" in header_key(header) and len(digits) != 12)
                    or (column_type(header) == "phone" and not 9 <= len(digits) <= 15)):
                warnings.add("identifier_format")
        if kind == "date" and not parsed_date(value):
            warnings.add("date_format")
        if kind == "amount" and not amount_string(value, header):
            warnings.add("amount_format")
    return warnings


def poor_table(table):
    occupied = [(r, c) for r, row in enumerate(table.rows) for c, text in enumerate(row)
                if text.strip() or "unreadable_cell" in table.warnings.get((r, c), ())]
    doubtful = sum(bool(cell_issues(table, *cell) - {"source_coordinate_missing"})
                   and cell not in table.verified for cell in occupied)
    return bool(occupied) and doubtful * 2 > len(occupied)


def cell_status(table: Table, r: int, c: int, *, forensic=False) -> str:
    key = r, c
    if key in table.verified:
        return "User Verified"
    issues = cell_issues(table, r, c)
    if "unreadable_cell" in issues and not table.rows[r][c].strip():
        return "Recognition Failed"
    if issues or forensic:
        return "Needs Review"
    return "High Confidence"


def safe_merges(table: Table):
    """Accept disjoint, in-range spans whose covered cells contain no data."""
    occupied = set()
    for r0, c0, r1, c1 in table.merges:
        if not (0 <= r0 <= r1 < len(table.rows) and 0 <= c0 <= c1
                and all(c1 < len(table.rows[r]) for r in range(r0, r1 + 1))):
            continue
        cells = {(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)}
        if len(cells) > 1 and not occupied & cells and not any(
                table.rows[r][c] for r, c in cells - {(r0, c0)}):
            occupied.update(cells)
            yield r0, c0, r1, c1


def suggestions(header: str, value: str, dictionary: list[str]) -> list[str]:
    if numeric_identifier(header) and re.search(r"\d", value):
        candidate = value.translate(CONFUSABLE)
        if candidate != value and re.fullmatch(r"[0-9\s.()+-]+", candidate):
            return [candidate]
    if field_kind(header) == "identity_text" and value.strip():
        return get_close_matches(value, dictionary, n=3, cutoff=.8)
    return []


def accent_key(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
                   if not unicodedata.combining(ch))


class OutputFiles(list[Path]):
    """Published paths with the quality status available to the caller."""

    def __init__(self, paths, quality_status):
        super().__init__(paths)
        self.quality_status = quality_status


def output_status(paths) -> str:
    if isinstance(paths, OutputFiles):
        return paths.quality_status
    states = set()
    for path in paths:
        if is_quality_report(path):
            with path.open(encoding="utf-8") as stream:
                states.add(json.load(stream)["status"])
    return "partial" if "partial" in states else "needs_review" if "needs_review" in states else "success"


class Inspection:
    """Capture issue codes and source locations while pages stream to an exporter."""

    def __init__(self, expected: list[int], *, forensic=False, requires_tables=False):
        self.expected = expected
        self.forensic = forensic
        self.requires_tables = requires_tables
        self.pages: list[int] = []
        self.classifications: dict[int, str] = {}
        self.counts: Counter = Counter()
        self.unresolved: set[str] = set()
        self.findings: list[dict] = []

    def _add(self, page: Page, issue: str, **position) -> None:
        self.counts[issue] += 1
        if not position.get("verified"):
            self.unresolved.add(issue)
        if len(self.findings) < 10_000:
            region = {"region": page.region_index, "source_box": page.region.box} if page.region else {}
            self.findings.append({"page": page.number, "issue": issue, **region, **position})

    def inspect(self, pages):
        for page in pages:
            self.pages.append(page.number)
            self.classifications[page.number] = page.source_kind
            for code in sorted(page.warnings):
                self._add(page, code)
            if any(ch == "\ufffd" or unicodedata.category(ch) == "Co" for ch in page.text):
                self._add(page, "replacement_character")
            if any(span.confidence is not None and span.confidence < 70 for span in page.spans):
                self._add(page, "low_confidence_text")
            if self.requires_tables and not page.tables and page.region is None:
                self._add(page, "table_not_detected")
            for number, table in enumerate(page.tables, 1):
                if poor_table(table):
                    self._add(page, "poor_table_recognition", table=number)
                if len({len(row) for row in table.rows}) > 1:
                    self._add(page, "unequal_columns", table=number)
                if (table.box[1] <= .025 * page.coordinate_size[1]
                        or table.box[3] >= .975 * page.coordinate_size[1]):
                    self._add(page, "possible_table_continuation", table=number)
                if len(list(safe_merges(table))) != len(table.merges):
                    self._add(page, "unsafe_merge_omitted", table=number)
                if self.requires_tables and not usable_header(table):
                    self._add(page, "unverified_table_header", table=number)
                for r, row in enumerate(table.rows):
                    for c, _ in enumerate(row):
                        for code in sorted(cell_issues(table, r, c)):
                            self._add(page, code, table=number, row=r + 1, column=c + 1,
                                      verified=(r, c) in table.verified)
            yield page

    def finish(self, report_path: Path | None = None) -> str:
        if self.pages != self.expected:
            raise DocumentError("Output page coverage does not match the requested page selection.")
        codes = self.unresolved
        partial = bool(codes & {"text_missing", "unreadable_cell", "table_not_detected", "unreliable_table_grid",
                                "poor_table_recognition"})
        status = "partial" if partial else "needs_review" if codes or self.forensic else "success"
        if report_path is None:
            return status
        report = {"status": status, "file_verified": True, "pages": self.pages,
                  "page_classification": self.classifications, "counts": self.counts, "findings": self.findings,
                  "omitted_finding_details": sum(self.counts.values()) - len(self.findings)}
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return status
