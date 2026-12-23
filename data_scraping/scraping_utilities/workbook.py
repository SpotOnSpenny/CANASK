# A plain multi-sheet .xlsx writer whose output is byte-for-byte reproducible, plus the matching
# reader. The pipeline decides "nothing changed" by file hash (checks.tier2), and a normal xlsx save
# stamps the current time into the zip entries and the document properties -- so the same data would
# hash differently on every run. Here both are pinned.
#
# Layout: one header row, then data rows; None is an empty cell. openpyxl is imported lazily (the
# scraper and test images have it; the web image only ever reads workbooks, through calamine).

import datetime
import io
import re
import zipfile

_FIXED_TIME = datetime.datetime(2000, 1, 1)
_FIXED_STAMP = b"2000-01-01T00:00:00Z"
_FIXED_ZIP_TIME = (2000, 1, 1, 0, 0, 0)
_CORE_PROPERTIES = "docProps/core.xml"
_MODIFIED = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")


def write_workbook(path, sheets):
    """Write {sheet name: (columns, rows)} to `path`. Same sheets in, same bytes out."""
    from openpyxl import Workbook

    book = Workbook()
    book.remove(book.active)
    for name, (columns, rows) in sheets.items():
        sheet = book.create_sheet(title=name)
        sheet.append(list(columns))
        for row in rows:
            sheet.append(list(row))
    book.properties.created = _FIXED_TIME
    raw = io.BytesIO()
    book.save(raw)
    # Re-pack with fixed entry timestamps, keeping openpyxl's entry order. openpyxl overwrites the
    # "modified" property with the current time as it saves, so that one is pinned here.
    with zipfile.ZipFile(raw) as source, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as target:
        for name in source.namelist():
            content = source.read(name)
            if name == _CORE_PROPERTIES:
                content, pinned = _MODIFIED.subn(rb"\g<1>" + _FIXED_STAMP + rb"\g<2>", content)
                if pinned != 1:
                    raise RuntimeError("could not pin the workbook's modified time (openpyxl layout changed?)")
            entry = zipfile.ZipInfo(name, date_time=_FIXED_ZIP_TIME)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o600 << 16
            target.writestr(entry, content)


def read_workbook(path):
    """{sheet name: (columns, rows)} as write_workbook() wrote it: cell values come back with the
    types they were written with (int, float, str, None), rows as tuples."""
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = {}
        for sheet in book.worksheets:
            rows = [tuple(row) for row in sheet.iter_rows(values_only=True)]
            rows = [row for row in rows if any(cell is not None for cell in row)]
            sheets[sheet.title] = (tuple(rows[0]), rows[1:]) if rows else ((), [])
        return sheets
    finally:
        book.close()
