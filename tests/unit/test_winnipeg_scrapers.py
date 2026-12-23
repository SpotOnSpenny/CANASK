"""The two scrapers behind Winnipeg's municipal report, with the network replaced: the open data
portal's paramedic tables (kept row by row) and Manitoba Health's quarterly report (the numbers
embedded in its charts). Every row and figure here is invented."""
import dataclasses
import datetime as dt
import json
import logging

import pandas
import pytest

from data_scraping import checks, registry
from data_scraping.context import ActiveMeta, ScrapeContext
from data_scraping.scraping_utilities import web
from data_scraping.sources import mbHarmsReport as report
from data_scraping.sources import mbWinnipegOpenData as wpg

D = dt.date
TABLE = {table.sheet: table for table in wpg.TABLES}


def _ctx(tmp_path, active_scraped_on=None):
    active = ActiveMeta(D(2026, 11, 30), active_scraped_on, "scrapes/k") if active_scraped_on else None
    return ScrapeContext(str(tmp_path), active, None)


def _with_fewer_rows(key, rows):
    """The source's real contract, asking for only as many rows as a test file has."""
    contract = registry.SOURCES[key].contract
    return dataclasses.replace(contract, sheets={
        name: dataclasses.replace(sheet, min_rows=rows) for name, sheet in contract.sheets.items()})


def _stamp(year, month, day):
    return int(dt.datetime(year, month, day, 9, tzinfo=dt.timezone.utc).timestamp())


# ---- Winnipeg open data ----

def _record(incident, patient=1, day="2026-12-01T10:15:00.000", **fields):
    row = {"incident_number": str(incident), "patient_number": str(patient), "dispatch_date": day,
           "age": "25 to 29", "gender": "Male", "ward": "Daniel McIntyre", "neighbourhood_id": "NE000",
           "neighbourhood": "Spence"}
    row.update(fields)
    return {key: value for key, value in row.items() if value is not None}


def _view(table, stamp=_stamp(2026, 12, 8), without=()):
    fields = ["incident_number", "patient_number", "dispatch_date", *(field for field, _, _ in table.fields)]
    return {"name": table.sheet, "rowsUpdatedAt": stamp,
            "columns": [{"fieldName": field} for field in fields if field not in without]}


def _portal(monkeypatch, rows, views=None):
    """Answer the portal's metadata, row and count requests from `rows` ({sheet: [record, ...]})."""
    asked = []
    by_dataset = {table.dataset: table for table in wpg.TABLES}

    def get_json(url, fields=None):
        asked.append((url, fields))
        dataset = url.rsplit("/", 1)[1].removesuffix(".json")
        table = by_dataset[dataset]
        if "/api/views/" in url:
            return (views or {}).get(table.sheet) or _view(table)
        if "$select" in fields:
            return [{"n": str(len(rows[table.sheet]))}]
        assert fields["$order"] == ":id" and "2023-01-01" in fields["$where"]
        return rows[table.sheet][fields["$offset"]:fields["$offset"] + fields["$limit"]]
    monkeypatch.setattr(web, "get_json", get_json)
    return asked


def _rows(substance=40, naloxone=12):
    return {
        "substance_use": [_record(26000000 + i, substance="Opioids") for i in range(substance)],
        "naloxone": [_record(26000000 + i, naxolone_administrations=str(1 + i % 3)) for i in range(naloxone)],
    }


class TestWinnipegChangeCheck:
    def test_unchanged_tables_pull_no_rows(self, tmp_path, monkeypatch):
        asked = _portal(monkeypatch, _rows())
        result = wpg.scrape(_ctx(tmp_path, active_scraped_on=D(2026, 12, 8)))
        assert result.kind == "no_new_data" and "2026-12-08" in result.reason
        assert all("/api/views/" in url for url, _ in asked) and len(asked) == 2

    def test_the_later_of_the_two_tables_decides(self, tmp_path, monkeypatch):
        views = {"naloxone": _view(TABLE["naloxone"], _stamp(2026, 12, 9))}
        _portal(monkeypatch, _rows(), views)
        result = wpg.scrape(_ctx(tmp_path, active_scraped_on=D(2026, 12, 8)))
        assert result.kind == "new_data" and result.scraped_on == D(2026, 12, 9)

    def test_a_table_with_no_update_time_is_an_error_not_unchanged(self, tmp_path, monkeypatch):
        view = _view(TABLE["naloxone"])
        del view["rowsUpdatedAt"]
        _portal(monkeypatch, _rows(), {"naloxone": view})
        with pytest.raises(RuntimeError, match="rows updated"):
            wpg.scrape(_ctx(tmp_path, active_scraped_on=D(2026, 12, 8)))


class TestWinnipegFile:
    def test_both_tables_are_kept_row_by_row(self, tmp_path, monkeypatch):
        _portal(monkeypatch, _rows())
        result = wpg.scrape(_ctx(tmp_path))
        assert result.path.endswith("20261208_20261201_mbWinnipegOpenData.xlsx")
        assert (result.data_until, result.scraped_on) == (D(2026, 12, 1), D(2026, 12, 8))
        sheets = pandas.read_excel(result.path, sheet_name=None, dtype=str)
        assert list(sheets) == ["substance_use", "naloxone"]
        assert list(sheets["substance_use"].columns) == list(TABLE["substance_use"].columns)
        assert len(sheets["substance_use"]) == 40 and len(sheets["naloxone"]) == 12
        first = sheets["naloxone"].iloc[0]
        assert (first["dispatch_date"], first["dispatch_time"]) == ("2026-12-01", "10:15:00")
        assert "naloxone_administrations" in sheets["naloxone"] and "naxolone_administrations" not in sheets["naloxone"]

    def test_rows_are_read_in_pages_and_checked_against_the_portals_count(self, tmp_path, monkeypatch):
        monkeypatch.setattr(wpg, "PAGE", 15)
        asked = _portal(monkeypatch, _rows())
        wpg.scrape(_ctx(tmp_path))
        offsets = [fields["$offset"] for url, fields in asked if "6x82-bz5y" in url and fields and "$offset" in fields]
        assert offsets == [0, 15, 30]

    def test_a_short_read_is_refused(self, tmp_path, monkeypatch):
        rows = _rows()
        _portal(monkeypatch, rows)
        real = web.get_json
        monkeypatch.setattr(web, "get_json", lambda url, fields=None: (
            [{"n": "41"}] if fields and "$select" in fields and "6x82" in url else real(url, fields=fields)))
        with pytest.raises(RuntimeError, match="read 40 rows of 6x82-bz5y but the portal counts 41"):
            wpg.scrape(_ctx(tmp_path))

    def test_the_same_rows_in_another_order_give_the_same_bytes(self, tmp_path, monkeypatch):
        rows = _rows()
        _portal(monkeypatch, rows)
        (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
        first = open(wpg.scrape(_ctx(tmp_path / "a")).path, "rb").read()
        _portal(monkeypatch, {sheet: list(reversed(some)) for sheet, some in rows.items()})
        assert open(wpg.scrape(_ctx(tmp_path / "b")).path, "rb").read() == first

    def test_a_field_the_portal_stops_publishing_refuses_the_file(self, tmp_path, monkeypatch):
        _portal(monkeypatch, _rows(), {"substance_use": _view(TABLE["substance_use"], without=("neighbourhood",))})
        with pytest.raises(RuntimeError, match="substance_use: the portal no longer publishes neighbourhood"):
            wpg.scrape(_ctx(tmp_path))

    def test_the_file_passes_its_contract(self, tmp_path, monkeypatch):
        _portal(monkeypatch, _rows(substance=40, naloxone=12))
        outcome = checks.tier1(wpg.scrape(_ctx(tmp_path)).path, _with_fewer_rows(wpg.KEY, 10))
        assert outcome.ok, [r.message for r in outcome.results if r.level != "ok"]


class TestWinnipegRows:
    def test_a_field_left_out_of_a_row_is_an_empty_cell(self):
        rows, problems, _ = wpg.tidy(TABLE["substance_use"], [_record(1, substance="Alcohol", neighbourhood=None, age=None)])
        row = dict(zip(TABLE["substance_use"].columns, rows[0]))
        assert problems == [] and row["neighbourhood"] is None and row["age"] is None and row["substance"] == "Alcohol"

    def test_the_patient_number_is_a_whole_number_and_the_incident_stays_text(self):
        rows, _, _ = wpg.tidy(TABLE["naloxone"], [_record("0026000123", patient="2", naxolone_administrations="3")])
        row = dict(zip(TABLE["naloxone"].columns, rows[0]))
        assert row["incident_number"] == "0026000123" and row["patient_number"] == 2
        assert row["naloxone_administrations"] == 3

    @pytest.mark.parametrize("change, why", [
        ({"incident_number": None}, "no incident_number"),
        ({"dispatch_date": " "}, "no dispatch_date"),
        ({"dispatch_date": "last Tuesday"}, "Invalid isoformat"),
        ({"patient_number": "1.5"}, "not a whole number"),
        ({"day": "2022-12-31T23:00:00.000"}, "before 2023-01-01"),
    ])
    def test_a_row_that_cannot_be_counted_or_dated_is_a_problem(self, change, why):
        record = _record(7, substance="Opioids", **{k: v for k, v in change.items() if k == "day"})
        record.update({k: v for k, v in change.items() if k != "day"})
        record = {k: v for k, v in record.items() if v is not None}
        rows, problems, _ = wpg.tidy(TABLE["substance_use"], [record])
        assert rows == [] and len(problems) == 1 and why in problems[0]

    def test_a_repeated_row_is_kept_and_counted(self):
        same = _record(5, substance="Opioids")
        rows, problems, repeats = wpg.tidy(TABLE["substance_use"], [same, dict(same), _record(5, substance="Cocaine")])
        assert len(rows) == 3 and problems == [] and repeats == 1

    def test_one_bad_row_refuses_the_whole_file(self, tmp_path, monkeypatch, caplog):
        rows = _rows()
        rows["naloxone"].append(_record(9, naxolone_administrations="two"))
        rows["substance_use"].append(dict(rows["substance_use"][0]))
        _portal(monkeypatch, rows)
        with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError, match="naloxone 9/1"):
            wpg.scrape(_ctx(tmp_path))
        assert "1 row(s) repeat" in caplog.text
        assert list(tmp_path.iterdir()) == []


# ---- Manitoba Health's quarterly report ----

QUARTERS = [f"Q{q}-{year}" for year in (2024, 2025, 2026) for q in (1, 2, 3, 4)][:11]     # to Q3-2026

TITLES = {
    "deaths": "Figure 1. Number of Substance-Related Deaths in Manitoba",
    "hospitalizations": "Figure 3. Number of Substance-Related Hospitalizations in Manitoba",
    "ed_visits": "Figure 4. Number of Substance-Related Emergency Department Visits in Manitoba",
    "overdose_ed_visits": "Figure 5. Number of Overdose-Related Emergency Department Visits in Manitoba",
    "wfps_incidents": "Figure 6. Number of Substance-Related Incidents in Winnipeg",
    "wfps_naloxone_patients": "Figure 7. Number of Patients in Winnipeg Received Naloxone",
    "take_home_naloxone_kits": "Figure 9. Number of Take-Home Naloxone Kits Distributed",
}
SERIES = {
    "deaths": {"Confirmed Fatalities": 100, "Suspected Fatalities": 10},
    "hospitalizations": {"Total": 800, "Opioids": 200},
    "ed_visits": {"Total": 3000},
    "overdose_ed_visits": {None: 1400},                     # one unnamed line
    "wfps_incidents": {"Opioids": 900, "Total": 4000},
    "wfps_naloxone_patients": {None: 700},
    "take_home_naloxone_kits": {"Winnipeg": 30000, "Total": 50000},
}


def _widget(title, series, quarters=QUARTERS):
    traces = [{"x": list(quarters), "y": [base + i for i in range(len(quarters))], **({"name": name} if name else {})}
              for name, base in series.items()]
    body = json.dumps({"x": {"data": traces, "layout": {"title": {"text": f"<b>{title}</b>"}}}})
    return f'<script type="application/json" data-for="htmlwidget-{abs(hash(title))}">{body}</script>'


def _page(titles=TITLES, series=SERIES, updated="October 14, 2026", extra=""):
    charts = "".join(_widget(titles[figure], series[figure]) for figure in titles)
    a_map = '<script type="application/json" data-for="htmlwidget-map">{"x": {"calls": []}}</script>'
    return f"<html><body>{charts}{a_map}{extra}<p><strong>Data Updated:</strong> {updated}</p></body></html>"


def _serve(monkeypatch, page):
    asked = []
    monkeypatch.setattr(web, "get", lambda url, **kwargs: asked.append(url) or page.encode("utf-8"))
    return asked


class TestManitobaReport:
    def test_the_named_charts_become_one_tidy_file(self, tmp_path, monkeypatch):
        _serve(monkeypatch, _page())
        result = report.scrape(_ctx(tmp_path))
        assert result.path.endswith("20261014_20260930_mbHarmsReport.csv")
        assert (result.scraped_on, result.data_until) == (D(2026, 10, 14), D(2026, 9, 30))
        table = pandas.read_csv(result.path)
        assert list(table.columns) == ["figure", "series", "quarter", "value"]
        assert set(table["figure"]) == set(TITLES) and len(table) == 11 * 11
        kits = table[(table["figure"] == "take_home_naloxone_kits") & (table["series"] == "Winnipeg")]
        assert list(kits["quarter"])[:2] == ["2024-Q1", "2024-Q2"] and list(kits["value"])[-1] == 30010
        assert set(table[table["figure"] == "overdose_ed_visits"]["series"]) == {"Total"}    # the unnamed line
        assert open(result.path, "rb").read().count(b"\r") == 0

    def test_the_file_passes_its_contract(self, tmp_path, monkeypatch):
        _serve(monkeypatch, _page())
        outcome = checks.tier1(report.scrape(_ctx(tmp_path)).path, _with_fewer_rows(report.KEY, 100))
        assert outcome.ok, [r.message for r in outcome.results if r.level != "ok"]

    def test_an_unchanged_report_writes_nothing(self, tmp_path, monkeypatch):
        _serve(monkeypatch, _page())
        result = report.scrape(_ctx(tmp_path, active_scraped_on=D(2026, 10, 14)))
        assert result.kind == "no_new_data" and list(tmp_path.iterdir()) == []

    def test_a_later_update_date_is_new_data(self, tmp_path, monkeypatch):
        _serve(monkeypatch, _page(updated="January 13, 2027"))
        assert report.scrape(_ctx(tmp_path, active_scraped_on=D(2026, 10, 14))).scraped_on == D(2027, 1, 13)

    def test_a_page_with_no_update_date_is_an_error(self, tmp_path, monkeypatch):
        _serve(monkeypatch, _page().replace("Data Updated:", "Refreshed:"))
        with pytest.raises(RuntimeError, match="Data Updated"):
            report.scrape(_ctx(tmp_path))

    def test_a_renumbered_chart_is_still_found_by_its_title(self):
        titles = dict(TITLES, deaths="Figure 12. Number of Substance-Related Deaths in Manitoba, by quarter")
        rows, problems = report.read_figures(_page(titles))
        assert problems == [] and ("deaths", "Confirmed Fatalities", "2026-Q3", 110) in rows

    def test_a_missing_chart_refuses_the_file_and_names_it(self, tmp_path, monkeypatch):
        titles = {figure: title for figure, title in TITLES.items() if figure != "wfps_incidents"}
        _serve(monkeypatch, _page(titles))
        with pytest.raises(RuntimeError, match="wfps_incidents: 0 charts are titled"):
            report.scrape(_ctx(tmp_path))
        assert list(tmp_path.iterdir()) == []

    def test_two_charts_with_the_same_title_are_refused(self):
        extra = _widget(TITLES["ed_visits"], SERIES["ed_visits"])
        _, problems = report.read_figures(_page(extra=extra))
        assert problems == ["ed_visits: 2 charts are titled "
                            "'number of substance-related emergency department visits in manitoba' (expected one)"]

    def test_a_chart_that_lost_a_series_the_page_draws_is_refused(self):
        series = dict(SERIES, take_home_naloxone_kits={"Total": 50000, "Northern": 900})
        _, problems = report.read_figures(_page(series=series))
        assert problems == ["take_home_naloxone_kits: no 'Winnipeg' series (it has: Northern, Total)"]

    def test_an_empty_quarter_stays_out_and_a_wrong_value_is_a_problem(self):
        page = _page()
        widget = _widget(TITLES["ed_visits"], SERIES["ed_visits"])
        holed = widget.replace("3001,", "null,").replace("3002,", '"n/a",')
        rows, problems = report.read_figures(page.replace(widget, holed))
        quarters = [quarter for figure, _, quarter, _ in rows if figure == "ed_visits"]
        assert "2024-Q2" not in quarters and "2024-Q1" in quarters
        assert problems == ["ed_visits / Total: 2024-Q3 cannot be read ('n/a')"]

    def test_a_chart_that_is_not_quarterly_is_refused(self):
        widget = _widget(TITLES["ed_visits"], SERIES["ed_visits"])
        _, problems = report.read_figures(_page().replace(widget, widget.replace("Q1-2024", "2024")))
        assert "ed_visits / Total: not a quarter: '2024'" in problems

    @pytest.mark.parametrize("label, key", [("Q3-2026", "2026-Q3"), (" Q1-2024 ", "2024-Q1")])
    def test_quarter_keys(self, label, key):
        assert report.quarter_key(label) == key

    @pytest.mark.parametrize("key, day", [("2026-Q1", D(2026, 3, 31)), ("2026-Q2", D(2026, 6, 30)),
                                          ("2025-Q4", D(2025, 12, 31))])
    def test_a_quarter_ends_on_its_last_day(self, key, day):
        assert report.quarter_end(key) == day
