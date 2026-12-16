"""Extract literal matches from locally reviewed page spans."""
import csv
import json
import re
from pathlib import Path

from openpyxl import Workbook

from app.core.models import DocumentError, center_in
from app.engines.table import span_lines
from app.exporters.office import _set_cell, csv_safe
from app.exporters.verification import excel_signature, verify_excel
from app.services.documents import Documents, Output, check_stop


def validate_fields(fields: list[dict]) -> list[dict]:
    if not isinstance(fields, list) or not fields:
        raise DocumentError("Add at least one extraction field.")
    names = set()
    validated = []
    for field in fields:
        if not isinstance(field, dict) or not isinstance(field.get("name"), str) or not isinstance(field.get("pattern", ""), str):
            raise DocumentError("Each field needs a name and an optional regular expression.")
        name, pattern, region = field["name"].strip(), field.get("pattern", ""), field.get("region")
        number = field.get("page")
        if not name or name in names:
            raise DocumentError("Extraction field names must be nonempty and unique.")
        if number is not None and (type(number) is not int or number < 1):
            raise DocumentError("Extraction page must be a positive integer.")
        names.add(name)
        try:
            re.compile(pattern)
        except re.error as error:
            raise DocumentError(f"Invalid regular expression for {name}: {error.msg}") from None
        if region is not None:
            if not isinstance(region, (list, tuple)) or len(region) != 4 or not all(type(x) in (int, float) and 0 <= x <= 1 for x in region):
                raise DocumentError("Extraction regions use four normalized coordinates.")
            if region[0] >= region[2] or region[1] >= region[3]:
                raise DocumentError("Extraction region must have a positive size.")
        validated.append({"name": name, "pattern": pattern, "page": number, "region": region})
    return validated


def extract(documents: Documents, source: Path, directory: Path, fields, kind, options) -> list[Path]:
    fields = validate_fields(fields)
    values = {entry["name"]: None for entry in fields}
    for page in documents.analyze(source, options, tables=False):
        width, height = page.coordinate_size
        for field in fields:
            check_stop(documents.stop)
            name, pattern, number, region = (field[key] for key in ("name", "pattern", "page", "region"))
            if values[name] is not None or (number is not None and page.number != number):
                continue
            words = page.spans
            if region is not None:
                box = tuple(value * (width, height)[i % 2] for i, value in enumerate(region))
                words = [word for word in words if center_in(word.box, box)]
            data = "\n".join(" ".join(word.text for word in line) for line in span_lines(words))
            if pattern:
                match = re.search(pattern, data, re.MULTILINE)
                if match:
                    values[name] = match.group(1) if match.re.groups else match.group()
            elif data.strip():
                values[name] = data
    output = Output(directory)
    with output.staging() as stage:
        path = stage / f"{source.stem}-fields.{kind}"
        if kind == "json":
            path.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
            if json.loads(path.read_text(encoding="utf-8")) != values:
                raise DocumentError("JSON field verification failed.")
        elif kind == "csv":
            rows = [[csv_safe(key) for key in values], [csv_safe(value or "") for value in values.values()]]
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                csv.writer(stream).writerows(rows)
            with path.open(encoding="utf-8-sig", newline="") as stream:
                if list(csv.reader(stream, strict=True)) != rows:
                    raise DocumentError("CSV field verification failed.")
        elif kind == "xlsx":
            book = Workbook()
            for col, (name, value) in enumerate(values.items(), 1):
                _set_cell(book.active.cell(1, col), name)
                _set_cell(book.active.cell(2, col), value)
            expected = excel_signature(book)
            book.save(path)
            verify_excel(path, expected)
        else:
            raise DocumentError("Unsupported extraction format.")
        return output.publish(stage, documents.stop)
