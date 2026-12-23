import time

from data_scraping import checks
from data_scraping.scraping_utilities import workbook

SHEETS = {
    "weekly": (("week_start", "calls"), [("2026-11-09", 125), ("2026-11-16", 119)]),
    "neighbourhoods": (("id", "name", "calls", "rate"), [(3001, "Airport", 9, None), (3002, "Alta Vista", None, 12.5)]),
}


def test_same_sheets_write_identical_bytes(tmp_path):
    # the pipeline calls a re-scrape "no new data" by file hash; a normal xlsx save stamps the time
    first, second = tmp_path / "1.xlsx", tmp_path / "2.xlsx"
    workbook.write_workbook(first, SHEETS)
    time.sleep(2.1)   # zip timestamps have 2-second resolution
    workbook.write_workbook(second, SHEETS)
    assert checks.file_hash(first) == checks.file_hash(second)


def test_different_data_writes_different_bytes(tmp_path):
    first, second = tmp_path / "1.xlsx", tmp_path / "2.xlsx"
    workbook.write_workbook(first, SHEETS)
    changed = dict(SHEETS, weekly=(("week_start", "calls"), [("2026-11-09", 125), ("2026-11-16", 120)]))
    workbook.write_workbook(second, changed)
    assert checks.file_hash(first) != checks.file_hash(second)


def test_round_trip_keeps_values_types_and_blanks(tmp_path):
    path = tmp_path / "book.xlsx"
    workbook.write_workbook(path, SHEETS)
    found = workbook.read_workbook(path)
    assert list(found) == ["weekly", "neighbourhoods"]
    assert found["weekly"] == (("week_start", "calls"), [("2026-11-09", 125), ("2026-11-16", 119)])
    columns, rows = found["neighbourhoods"]
    assert rows == [(3001, "Airport", 9, None), (3002, "Alta Vista", None, 12.5)]
    assert isinstance(rows[0][0], int) and isinstance(rows[1][3], float)


def test_a_rewritten_read_is_byte_identical(tmp_path):
    # the paramedic scraper merges onto the live workbook: read -> write must not drift
    first, second = tmp_path / "1.xlsx", tmp_path / "2.xlsx"
    workbook.write_workbook(first, SHEETS)
    workbook.write_workbook(second, workbook.read_workbook(first))
    assert checks.file_hash(first) == checks.file_hash(second)


def test_written_workbook_is_readable_the_way_the_pipeline_reads_it(tmp_path):
    import pandas
    path = tmp_path / "book.xlsx"
    workbook.write_workbook(path, SHEETS)
    frame = pandas.read_excel(path, engine="calamine", sheet_name="neighbourhoods")
    assert list(frame.columns) == ["id", "name", "calls", "rate"] and len(frame) == 2
    assert pandas.isna(frame["rate"][0]) and frame["calls"][0] == 9
