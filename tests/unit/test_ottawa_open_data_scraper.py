import datetime as dt
import logging
import random

import pytest

from data_scraping import checks, registry
from data_scraping.context import ActiveMeta, ScrapeContext
from data_scraping.scraping_utilities import arcgis, workbook
from data_scraping.sources import onOttawaOpenData as od

D = dt.date
EDITED_MS = 1795453299697   # 2026-11-23T17:01:39Z
TABLE = {table.sheet: table for table in od.TABLES}


def _ms(year, month, day):
    return int(dt.datetime(year, month, day, 12, tzinfo=dt.timezone.utc).timestamp() * 1000)


def _field(sheet, column):
    return next(field for field, name, _ in TABLE[sheet].columns if name == column)


def _row(sheet, **values):
    """A source row for `sheet`, given by OUR column names; unnamed columns are blank."""
    row = {field: None for field, _, _ in TABLE[sheet].columns}
    row.update({_field(sheet, column): value for column, value in values.items()})
    row["ObjectId"] = random.randrange(10 ** 6)
    return row


def _source(rows=1):
    """A small but complete, valid set of all seven tables as the source would return them."""
    months = [f"2026-{m}" for m in range(1, 7)]   # unpadded, as the drop box table ships them
    return {
        "confirmed_opioid_ed_visits": [_row("confirmed_opioid_ed_visits", month=f"2026-{m:02d}", visits=40 + m)
                                       for m in range(1, 4)],
        "confirmed_opioid_deaths": [_row("confirmed_opioid_deaths", quarter=f"{y} - Q{q}", deaths=10 + q)
                                    for y in (2025, 2026) for q in (1, 2)],
        "ed_visits_by_neighbourhood": [
            _row("ed_visits_by_neighbourhood", years="2021-2025", neighbourhood_id=3001, neighbourhood_name="Airport"),
            _row("ed_visits_by_neighbourhood", years="2021-2025", neighbourhood_id=3002,
                 neighbourhood_name="Alta Vista", visits=9.6, yearly_average=1.9, rate_per_100k=37.8)],
        "opioid_deaths_by_neighbourhood": [
            _row("opioid_deaths_by_neighbourhood", years="2020-2024", neighbourhood_id=3002,
                 neighbourhood_name="Alta Vista", deaths=2, yearly_average=1, rate_per_100k="12.5")],
        "recovered_needles": [
            _row("recovered_needles", source="Needle Hunters", month="2026-06", needles=12, glass_pipes=28,
                 intersection="DALHOUSIE ST, RIDEAU ST", longitude="-75.6897", latitude="45.4271", ward_id="12",
                 ward_name="RIDEAU-VANIER", neighbourhood_id="3068", neighbourhood_name="LOWERTOWN WEST"),
            _row("recovered_needles", source="City Staff", month="2026-05", needles=1, neighbourhood_id="\xa0",
                 longitude="-75.7", latitude="45.4")] * rows,
        "needle_drop_boxes": [_row("needle_drop_boxes", source="Needle Drop Box", month=month, weight_kg=289.4,
                                   estimated_needles="96466.66666668") for month in months],
        "mental_health_ed_rates": [_row("mental_health_ed_rates", year=year, any_condition_rate=1487.7691,
                                        any_condition_rate_05_14="629.2072", self_harm_rate=113.3)
                                   for year in (2023, 2024)],
    }


def _serve(monkeypatch, source, stamps=None):
    """Point the scraper at `source`; returns the lists of metadata and row requests it makes."""
    by_layer = {TABLE[sheet].layer: rows for sheet, rows in source.items()}
    asked_info, asked_rows = [], []

    def layer_info(layer):
        asked_info.append(layer)
        return {"objectIdField": "ObjectId", "editingInfo": {"dataLastEditDate": (stamps or {}).get(layer, EDITED_MS)}}

    def query_all(layer, order_by, out_fields="*"):
        asked_rows.append((layer, order_by))
        return list(by_layer[layer])
    monkeypatch.setattr(arcgis, "layer_info", layer_info)
    monkeypatch.setattr(arcgis, "query_all", query_all)
    return asked_info, asked_rows


def _ctx(tmp_path, seen_on=None):
    return ScrapeContext(str(tmp_path), ActiveMeta(D(2026, 7, 1), seen_on, "scrapes/k") if seen_on else None, None)


def test_nothing_edited_since_the_last_look_pulls_no_rows(tmp_path, monkeypatch):
    asked_info, asked_rows = _serve(monkeypatch, _source())
    result = od.scrape(_ctx(tmp_path, seen_on=D(2026, 11, 23)))
    assert result.kind == "no_new_data" and "2026-11-23" in result.reason
    assert len(asked_info) == 7 and asked_rows == [] and list(tmp_path.iterdir()) == []


def test_one_edited_table_is_enough_to_pull(tmp_path, monkeypatch):
    stamps = {table.layer: _ms(2026, 8, 15) for table in od.TABLES}
    stamps[TABLE["confirmed_opioid_deaths"].layer] = _ms(2026, 11, 23)
    _, asked_rows = _serve(monkeypatch, _source(), stamps)
    result = od.scrape(_ctx(tmp_path, seen_on=D(2026, 11, 16)))
    assert result.kind == "new_data" and result.scraped_on == D(2026, 11, 23)
    assert len(asked_rows) == 7 and all(order == "ObjectId" for _, order in asked_rows)


def test_new_data_is_one_workbook_with_a_sheet_per_table(tmp_path, monkeypatch):
    _serve(monkeypatch, _source())
    result = od.scrape(_ctx(tmp_path))
    assert result.path.endswith("20261123_20260701_onOttawaOpenData.xlsx")
    assert result.data_until == D(2026, 7, 1)   # the newest period in any table: needles / drop boxes, June 2026
    sheets = workbook.read_workbook(result.path)
    assert list(sheets) == [table.sheet for table in od.TABLES]
    assert sheets["confirmed_opioid_ed_visits"] == (("month", "visits"), [("2026-01", 41), ("2026-02", 42), ("2026-03", 43)])
    assert sheets["confirmed_opioid_deaths"][1][0] == ("2025-Q1", 11)            # "2025 - Q1" normalised
    assert sheets["needle_drop_boxes"][1][0] == ("Needle Drop Box", "2026-01", 289.4, 96466.66666668)   # "2026-1" padded
    assert sheets["ed_visits_by_neighbourhood"][1] == [("2021-2025", 3001, "Airport", None, None, None),
                                                       ("2021-2025", 3002, "Alta Vista", 9.6, 1.9, 37.8)]
    assert sheets["opioid_deaths_by_neighbourhood"][1] == [("2020-2024", 3002, "Alta Vista", 2, 1, 12.5)]


def test_blanks_stay_blank_and_text_numbers_become_numbers(tmp_path, monkeypatch):
    _serve(monkeypatch, _source())
    columns, rows = workbook.read_workbook(od.scrape(_ctx(tmp_path)).path)["recovered_needles"]
    assert columns == TABLE["recovered_needles"].names
    assert rows == [("City Staff", "2026-05", 1, None, None, -75.7, 45.4, None, None, None, None),   # nbsp id -> blank
                    ("Needle Hunters", "2026-06", 12, 28, "DALHOUSIE ST, RIDEAU ST", -75.6897, 45.4271, 12,
                     "RIDEAU-VANIER", 3068, "LOWERTOWN WEST")]


def test_repeated_needle_rows_are_kept(tmp_path, monkeypatch):
    # the source repeats some (collector, month, intersection) rows; that table has no key
    _serve(monkeypatch, _source(rows=2))
    assert len(workbook.read_workbook(od.scrape(_ctx(tmp_path)).path)["recovered_needles"][1]) == 4


def test_identical_data_writes_identical_bytes_whatever_the_row_order(tmp_path, monkeypatch):
    hashes = []
    for seed in (1, 2):
        random.seed(7)                      # same ObjectIds... which are dropped anyway
        source = _source()
        for rows in source.values():
            random.Random(seed).shuffle(rows)
        _serve(monkeypatch, source)
        work = tmp_path / str(seed)
        work.mkdir()
        hashes.append(checks.file_hash(od.scrape(_ctx(work)).path))
    assert hashes[0] == hashes[1]


@pytest.mark.parametrize("sheet, values, message", [
    ("confirmed_opioid_ed_visits", dict(month="March 2026", visits=4), "confirmed_opioid_ed_visits: month 'March 2026' is not a YYYY-MM month"),
    ("confirmed_opioid_ed_visits", dict(month="2026-13", visits=4), "is not a YYYY-MM month"),
    ("confirmed_opioid_ed_visits", dict(month="2026-04", visits=None), "confirmed_opioid_ed_visits: visits is blank"),
    ("confirmed_opioid_ed_visits", dict(month="2026-04", visits=-2), "is not a whole number"),
    ("confirmed_opioid_ed_visits", dict(month="2026-04", visits="<5"), "'<5' is not a number"),
    ("confirmed_opioid_ed_visits", dict(month="2026-03", visits=9), "2026-03 appears more than once"),
    ("confirmed_opioid_deaths", dict(quarter="2026 - Q5", deaths=4), "is not a 'YYYY - Qn' quarter"),
    ("ed_visits_by_neighbourhood", dict(years="2021 to 2025", neighbourhood_id=3003, neighbourhood_name="X"), "is not a 'YYYY-YYYY' range"),
    ("ed_visits_by_neighbourhood", dict(years="2021-2025", neighbourhood_id=None, neighbourhood_name="X"), "neighbourhood_id is blank"),
    ("ed_visits_by_neighbourhood", dict(years="2021-2025", neighbourhood_id=3002, neighbourhood_name="Dup"), "2021-2025 / 3002 appears more than once"),
    ("mental_health_ed_rates", dict(year=24), "24 is not a year"),
])
def test_a_malformed_row_refuses_the_whole_workbook(tmp_path, monkeypatch, sheet, values, message):
    source = _source()
    source[sheet].append(_row(sheet, **values))
    _serve(monkeypatch, source)
    with pytest.raises(ValueError, match=message):
        od.scrape(_ctx(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_a_renamed_source_field_is_named(tmp_path, monkeypatch):
    source = _source()
    for row in source["needle_drop_boxes"]:
        row["Total_Weight_Kilograms"] = row.pop("Total_Weight__Kg_")
    _serve(monkeypatch, source)
    with pytest.raises(ValueError, match="needle_drop_boxes: field.s. missing: Total_Weight__Kg_"):
        od.scrape(_ctx(tmp_path))


def test_an_empty_table_is_refused(tmp_path, monkeypatch):
    source = _source()
    source["confirmed_opioid_deaths"] = []
    _serve(monkeypatch, source)
    with pytest.raises(ValueError, match="confirmed_opioid_deaths: the table returned no rows"):
        od.scrape(_ctx(tmp_path))


def test_a_field_we_do_not_collect_is_logged_not_fatal(tmp_path, monkeypatch, caplog):
    source = _source()
    for row in source["confirmed_opioid_deaths"]:
        row["Rate_per_100_000"] = 1.5
    _serve(monkeypatch, source)
    with caplog.at_level(logging.WARNING):
        assert od.scrape(_ctx(tmp_path)).kind == "new_data"
    assert "confirmed_opioid_deaths has field(s) not collected yet: Rate_per_100_000" in caplog.text
    assert "ObjectId" not in caplog.text


@pytest.mark.parametrize("function, value, expected", [
    (od._after_month, "2026-06", D(2026, 7, 1)), (od._after_month, "2025-12", D(2026, 1, 1)),
    (od._after_quarter, "2026-Q1", D(2026, 4, 1)), (od._after_quarter, "2025-Q4", D(2026, 1, 1)),
    (od._after_year, 2024, D(2025, 1, 1)), (od._after_year, "2021-2025", D(2026, 1, 1)),
])
def test_first_day_after_a_period(function, value, expected):
    assert function(value) == expected


def test_every_written_column_is_in_the_registry_contract(tmp_path, monkeypatch):
    # tier 1 must pass with no "new column" notice: the contract lists exactly what the scraper writes
    contract = registry.get_source("onOttawaOpenData").contract
    assert set(contract.sheets) == set(TABLE)
    for sheet, table in TABLE.items():
        assert set(contract.sheets[sheet].required) == set(table.names), sheet


def test_written_workbook_passes_the_registry_contract_shape(tmp_path, monkeypatch):
    import dataclasses
    from data_scraping.contracts import FileContract
    _serve(monkeypatch, _source())
    result = od.scrape(_ctx(tmp_path))
    real = registry.get_source("onOttawaOpenData").contract
    small = FileContract(ext="xlsx", sheets={name: dataclasses.replace(sheet, min_rows=1)
                                             for name, sheet in real.sheets.items()})   # tiny fixture tables
    outcome = checks.tier1(result.path, small)
    assert outcome.ok, [r.message for r in outcome.results]
    assert not any(r.level == "notice" for r in outcome.results)


def test_open_data_source_is_registered_with_no_rebuild_target_yet():
    spec = registry.get_source("onOttawaOpenData")
    assert od.KEY == spec.key and registry.resolve_scrape(spec) is od.scrape
    assert spec in registry.automated_sources()
