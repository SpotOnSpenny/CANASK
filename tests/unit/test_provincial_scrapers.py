"""The scrapers onboarded on 2026-12-08: StatCan population, Nova Scotia fatalities, BC DrugSense,
Saskatchewan Coroners, and the ODPRN upload converter. No network: every request is replaced."""
import dataclasses
import datetime as dt
import importlib
import io
import json
import logging
import os
import zipfile

import pandas
import pytest

from data_scraping import checks, registry
from data_scraping.context import ActiveMeta, ScrapeContext
from data_scraping.contracts import FileContract
from data_scraping.scraping_utilities import workbook
from data_scraping.sources import bcDrugSense as ds
from data_scraping.sources import nationalPopulationData as pop
from data_scraping.sources import nsRatesFatalities as ns
from data_scraping.sources import onODPRN as odprn
from data_scraping.sources import skPubCentre as sk

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")


def _active(scraped_on, data_until=dt.date(2020, 1, 1)):
    return ActiveMeta(data_until=data_until, scraped_on=scraped_on, s3_key="k")


def _ctx(tmp_path, active=None):
    return ScrapeContext(str(tmp_path), active, None)


def _small(contract):
    """The registry contract without its row minimum, for a file of a few invented rows."""
    return FileContract(ext=contract.ext, sheets={
        name: dataclasses.replace(sheet, min_rows=1) for name, sheet in contract.sheets.items()})


def _refuse(*args, **kwargs):
    raise AssertionError("no data request is expected here")


class TestRegistry:
    ONBOARDED = ("nationalPopulationData", "nsRatesFatalities", "onODPRN", "bcDrugSense", "skPubCentre")

    @pytest.mark.parametrize("key", ONBOARDED)
    def test_every_source_has_a_file_check(self, key):
        assert registry.get_source(key).contract is not None

    @pytest.mark.parametrize("key", [k for k in ONBOARDED if k != "onODPRN"])
    def test_the_scraper_loads_without_a_browser(self, key):
        """These four are plain HTTP: the module has to import on an image with no Selenium."""
        module, function = registry.get_source(key).scrape.split(":")
        assert callable(getattr(importlib.import_module(module), function))

    def test_odprn_is_upload_only(self):
        assert registry.get_source("onODPRN").scrape is None


# ---------------------------------------------------------------------------------------------
# StatCan population estimates
# ---------------------------------------------------------------------------------------------

POP_HEADER = "REF_DATE,GEO,DGUID,Gender,Age group,UOM,VALUE,DECIMALS"


def _pop_line(year, geo, value, gender="Total - gender", age="All ages"):
    return f"{year},{geo},x,{gender},{age},Persons,{value},0"


def _pop_lines():
    lines = [_pop_line(year, geo, 1000 + year + len(geo)) for year in (2024, 2025) for geo in ("Canada", "Alberta")]
    return lines + [_pop_line(2025, "Alberta", 5, gender="Men+"), _pop_line(2025, "Alberta", 7, age="0 to 4 years"),
                    _pop_line(1999, "Alberta", 9)]


def _pop_zip(lines):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        archive.writestr("17100005.csv", "﻿" + "\n".join([POP_HEADER] + lines) + "\n")
        archive.writestr("17100005_MetaData.csv", "ignored")
    return raw.getvalue()


def _pop_web(monkeypatch, lines, released="2026-09-23T08:30"):
    monkeypatch.setattr(pop.web, "post_json", lambda url, payload: [{"status": "SUCCESS", "object": {"releaseTime": released}}])
    monkeypatch.setattr(pop.web, "get_json", lambda url: {"status": "SUCCESS", "object": "https://example.org/t.zip"})
    monkeypatch.setattr(pop.web, "get", lambda url: _pop_zip(lines))


class TestPopulation:
    def test_release_date(self):
        assert pop.release_date([{"object": {"releaseTime": "2026-09-23T08:30"}}]) == dt.date(2026, 9, 23)

    @pytest.mark.parametrize("metadata", [[], [{"object": {}}], [{"object": {"releaseTime": "soon"}}], None])
    def test_no_release_date_is_an_error_not_unchanged(self, metadata):
        with pytest.raises(RuntimeError, match="release time"):
            pop.release_date(metadata)

    def test_unchanged_release_asks_for_no_data(self, tmp_path, monkeypatch):
        _pop_web(monkeypatch, _pop_lines())
        monkeypatch.setattr(pop.web, "get_json", _refuse)
        monkeypatch.setattr(pop.web, "get", _refuse)
        result = pop.scrape(_ctx(tmp_path, _active(dt.date(2026, 9, 23))))
        assert result.kind == "no_new_data" and "2026-09-23" in result.reason

    def test_new_release_keeps_all_ages_all_genders_from_2007(self, tmp_path, monkeypatch):
        _pop_web(monkeypatch, _pop_lines())
        result = pop.scrape(_ctx(tmp_path, _active(dt.date(2025, 9, 24))))
        assert result.kind == "new_data"
        assert os.path.basename(result.path) == "20260923_20250701_nationalPopulationData.csv"
        assert (result.scraped_on, result.data_until) == (dt.date(2026, 9, 23), dt.date(2025, 7, 1))
        frame = pandas.read_csv(result.path)
        assert list(frame.columns) == POP_HEADER.split(",")
        assert list(zip(frame["REF_DATE"], frame["GEO"])) == [
            (2024, "Alberta"), (2024, "Canada"), (2025, "Alberta"), (2025, "Canada")]
        assert checks.tier1(result.path, _small(registry.get_source("nationalPopulationData").contract)).ok

    def test_same_data_in_another_order_is_the_same_file(self, tmp_path, monkeypatch):
        lines, files = _pop_lines(), []
        for folder in ("a", "b"):
            (tmp_path / folder).mkdir()
            _pop_web(monkeypatch, lines)
            files.append(open(pop.scrape(_ctx(tmp_path / folder)).path, "rb").read())
            lines = list(reversed(lines))
        assert files[0] == files[1]

    def test_a_year_missing_a_place_refuses_the_file(self, tmp_path, monkeypatch):
        _pop_web(monkeypatch, _pop_lines() + [_pop_line(2026, "Canada", 3)])
        with pytest.raises(RuntimeError, match="2026 has no row for Alberta"):
            pop.scrape(_ctx(tmp_path))
        assert os.listdir(tmp_path) == []

    def test_a_place_counted_twice_refuses_the_file(self):
        header, rows = pop.select_rows([POP_HEADER] + _pop_lines() + [_pop_line(2025, "Canada", 3)])
        assert pop.problems(header, rows) == ["Canada appears twice in 2025"]

    def test_a_table_without_the_columns_we_filter_on_is_an_error(self):
        with pytest.raises(RuntimeError, match="missing column.*Age group"):
            pop.select_rows(["REF_DATE,GEO,Gender,VALUE", "2025,Canada,Total - gender,1"])

    def test_a_failed_download_link_is_an_error(self, tmp_path, monkeypatch):
        _pop_web(monkeypatch, _pop_lines())
        monkeypatch.setattr(pop.web, "get_json", lambda url: {"status": "FAILED", "object": None})
        with pytest.raises(RuntimeError, match="download link"):
            pop.scrape(_ctx(tmp_path))


# ---------------------------------------------------------------------------------------------
# Nova Scotia substance-related fatalities
# ---------------------------------------------------------------------------------------------

NS_COLUMNS = ["year", "health_zone_of_residence", "quarter", "month", "year_month", "drug_type", "manner_of_death",
              "sex", "frequency", ns.REQUIRED[-1], "percent", "living_situation", "place_of_event",
              "others_present_aware", "opioids_stimulants_other"]


def _ns_view(updated=1796688000, columns=NS_COLUMNS):   # 2026-12-08 00:00 UTC
    return {"rowsUpdatedAt": updated, "columns": [{"fieldName": ":id"}] + [{"fieldName": c} for c in columns]}


def _ns_records():
    yearly = {"year": "2025", "health_zone_of_residence": "Central", "quarter": "All", "drug_type": "Cocaine",
              "manner_of_death": "All manners", "sex": "Total", "frequency": "7", ns.REQUIRED[-1]: "1.7"}
    monthly = [{"year": year, "health_zone_of_residence": "Nova Scotia", "quarter": quarter, "month": month,
                "year_month": f"{year}-{month}-01T00:00:00.000", "drug_type": ns.TOTAL_DRUG_TYPE, "frequency": count}
               for year, quarter, month, count in (("2026", "Q3", "09", "4"), ("2026", "Q4", "10", "6"), ("2026", "Q4", "11", "2"))]
    later_other_drug = dict(monthly[0], month="12", year_month="2026-12-01T00:00:00.000", drug_type="Cocaine")
    return [yearly] + monthly + [later_other_drug]


def _ns_web(monkeypatch, records, view=None, counted=None):
    calls = []

    def get_json(url, fields=None):
        calls.append((url, fields))
        if url.endswith(f"/api/views/{ns.DATASET}.json"):
            return view or _ns_view()
        if fields and "$select" in fields:
            return [{"n": str(len(records) if counted is None else counted)}]
        return records[fields["$offset"]:fields["$offset"] + fields["$limit"]]
    monkeypatch.setattr(ns.web, "get_json", get_json)
    return calls


class TestNovaScotia:
    def test_rows_updated_is_a_utc_date(self):
        assert ns.rows_updated({"rowsUpdatedAt": 1796688000 + 23 * 3600}) == dt.date(2026, 12, 8)

    @pytest.mark.parametrize("view", [{}, {"rowsUpdatedAt": None}, {"rowsUpdatedAt": "yesterday"}, {"rowsUpdatedAt": True}])
    def test_no_update_time_is_an_error_not_unchanged(self, view):
        with pytest.raises(RuntimeError, match="rows updated"):
            ns.rows_updated(view)

    def test_a_missing_column_the_cleaner_reads_is_an_error(self):
        with pytest.raises(RuntimeError, match="missing column.*frequency"):
            ns.columns_of(_ns_view(columns=[c for c in NS_COLUMNS if c != "frequency"]))

    def test_unchanged_table_reads_only_its_description(self, tmp_path, monkeypatch):
        calls = _ns_web(monkeypatch, _ns_records())
        result = ns.scrape(_ctx(tmp_path, _active(dt.date(2026, 12, 8))))
        assert result.kind == "no_new_data" and len(calls) == 1

    def test_new_data_is_every_row_in_the_portals_columns(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ns, "PAGE", 2)   # five rows: three pages
        _ns_web(monkeypatch, _ns_records())
        result = ns.scrape(_ctx(tmp_path, _active(dt.date(2026, 6, 19))))
        assert os.path.basename(result.path) == "20261208_20261101_nsRatesFatalities.csv"
        # dated by the newest month with an all-substances total, not by another drug's December row
        assert (result.scraped_on, result.data_until) == (dt.date(2026, 12, 8), dt.date(2026, 11, 1))
        frame = pandas.read_csv(result.path, dtype=str, keep_default_na=False)
        assert list(frame.columns) == NS_COLUMNS and len(frame) == 5
        assert frame.loc[frame["drug_type"] == "Cocaine", "percent"].tolist() == ["", ""]   # a field left out is empty
        assert checks.tier1(result.path, _small(registry.get_source("nsRatesFatalities").contract)).ok

    def test_same_rows_in_another_order_are_the_same_file(self, tmp_path, monkeypatch):
        records = _ns_records()
        files = []
        for folder in ("a", "b"):
            (tmp_path / folder).mkdir()
            _ns_web(monkeypatch, records)
            files.append(open(ns.scrape(_ctx(tmp_path / folder)).path, "rb").read())
            records = list(reversed(records))
        assert files[0] == files[1]

    def test_a_short_read_is_an_error(self, tmp_path, monkeypatch):
        _ns_web(monkeypatch, _ns_records(), counted=6)
        with pytest.raises(RuntimeError, match="read 5 rows but the portal counts 6"):
            ns.scrape(_ctx(tmp_path))

    def test_a_table_with_no_monthly_totals_cannot_be_dated(self, tmp_path, monkeypatch):
        _ns_web(monkeypatch, _ns_records()[:1])
        with pytest.raises(RuntimeError, match="cannot be dated"):
            ns.scrape(_ctx(tmp_path))


# ---------------------------------------------------------------------------------------------
# BC DrugSense
# ---------------------------------------------------------------------------------------------

DS_SHOWN = ["visit_date", "health_authority", "drug", "category", "colour", "texture", "FENTANYL", "BENZO",
            "MEDETOMIDINE", "LSD", "FTIR"]


def _ds_row(date, drug="Cocaine", **overrides):
    row = {"sample_id": f"S-{date}-{drug}", "visit_date": date, "health_authority": "Fraser Health", "drug": drug,
           "category": "Stimulant", "colour": "White", "texture": "Powder", "FENTANYL": "Neg", "BENZO": None,
           "MEDETOMIDINE": None, "LSD": None, "FTIR": "Cocaine hcl, Caffeine"}
    row.update(overrides)
    return row


def _ds_rows():
    return [_ds_row("2026-11-30"), _ds_row("2026-11-30", drug="Alprazolam", category="Depressant", BENZO="Pos"),
            _ds_row("2026-11-29", FENTANYL="Pos, Pos"), _ds_row("2018-01-01", FTIR=None)]


def _records(rows):
    """Rows as read_table hands them on: each row's values in the scraper's field order."""
    return [tuple(row.get(field) for field in ds.FIELDS) for row in rows]


def _ds_layout(rows, shown=DS_SHOWN, extra=None):
    table = {"id": "results", "data": rows, "columns": [{"name": c.upper(), "id": c} for c in shown], "tooltip_data": []}
    document = {"props": {"children": [{"props": {"figure": {"data": [], "layout": {}}}}, {"props": table}] + (extra or [])}}
    return json.dumps(document, separators=(",", ":"))


def _ds_web(monkeypatch, text):
    downloads = []
    monkeypatch.setattr(ds.web, "read_start", lambda url, size: text.encode()[:size])

    def download(url, path):
        downloads.append(path)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    monkeypatch.setattr(ds.web, "download", download)
    return downloads


class TestDrugSense:
    def test_newest_visit_is_the_first_row(self):
        assert ds.newest_visit(_ds_layout(_ds_rows())[:2000]) == dt.date(2026, 11, 30)

    def test_no_table_at_the_start_is_an_error_not_unchanged(self):
        with pytest.raises(RuntimeError, match="results table was not found"):
            ds.newest_visit('{"props":{"children":[]}}')

    def test_read_table_returns_the_shown_columns_and_every_row(self):
        shown, rows = ds.read_table(_ds_layout(_ds_rows()))
        assert shown == DS_SHOWN and rows == _records(_ds_rows())
        assert "sample_id" not in ds.FIELDS   # the id the table does not display is dropped on reading

    def test_two_tables_in_the_page_is_an_error(self):
        second = {"props": {"data": [{"a": 1}], "columns": []}}
        with pytest.raises(RuntimeError, match="exactly one results table"):
            ds.read_table(_ds_layout(_ds_rows(), extra=[second]))

    def test_columns_are_matched_by_id_and_the_sample_id_is_never_written(self):
        header, rows, problems, unknown = ds.tidy(DS_SHOWN, _records(_ds_rows()))
        assert problems == [] and unknown == []
        assert header == ["Visit Date", "Health Authority", "Expected Drug", "Category", "Colour", "Texture",
                          "Fentanyl Strip", "Benzo Strip", "Medetomidine Strip", "LSD Strip", "Spectrometer"]
        assert not any("S-" in cell for row in rows for cell in row)
        assert [row[0] for row in rows] == ["2026-11-30", "2026-11-30", "2026-11-29", "2018-01-01"]
        assert rows[-1][-1] == "" and rows[0][7] == "Pos"   # null is an empty cell; Alprazolam sorts first

    def test_a_column_in_a_new_position_is_still_read_by_name(self):
        moved = ["drug", "visit_date"] + [c for c in DS_SHOWN if c not in ("drug", "visit_date")]
        header, rows, problems, _ = ds.tidy(moved, _records(_ds_rows()))
        assert header[:2] == ["Expected Drug", "Visit Date"] and rows[0][1] == "2026-11-30" and not problems

    def test_a_shown_column_we_do_not_know_is_reported_and_left_out(self):
        header, rows, problems, unknown = ds.tidy(DS_SHOWN + ["XYLAZINE"], _records(_ds_rows()))
        assert unknown == ["XYLAZINE"] and len(header) == len(DS_SHOWN) and not problems

    def test_a_missing_column_the_cleaner_reads_refuses_the_file(self):
        _, _, problems, _ = ds.tidy([c for c in DS_SHOWN if c != "FTIR"], _records(_ds_rows()))
        assert len(problems) == 1 and "no longer shows Spectrometer" in problems[0]

    def test_a_visit_date_that_is_not_a_date_refuses_the_file(self):
        _, _, problems, _ = ds.tidy(DS_SHOWN, _records(_ds_rows() + [_ds_row("Nov 30")]))
        assert problems == ["visit date 'Nov 30' is not a date"]

    def test_no_newer_visit_reads_only_the_start_of_the_page(self, tmp_path, monkeypatch):
        _ds_web(monkeypatch, _ds_layout(_ds_rows()))
        monkeypatch.setattr(ds.web, "download", _refuse)
        result = ds.scrape(_ctx(tmp_path, _active(dt.date(2026, 12, 1), data_until=dt.date(2026, 11, 30))))
        assert result.kind == "no_new_data" and "2026-11-30" in result.reason

    def test_new_visits_write_the_whole_table_and_remove_the_download(self, tmp_path, monkeypatch, caplog):
        downloads = _ds_web(monkeypatch, _ds_layout([dict(r, XYLAZINE="Neg") for r in _ds_rows()], shown=DS_SHOWN + ["XYLAZINE"]))
        with caplog.at_level(logging.WARNING):
            result = ds.scrape(_ctx(tmp_path, _active(dt.date(2026, 6, 19), data_until=dt.date(2026, 6, 14))))
        assert result.kind == "new_data" and result.data_until == dt.date(2026, 11, 30)
        assert result.scraped_on == dt.date.today()
        assert os.listdir(tmp_path) == [os.path.basename(result.path)] and len(downloads) == 1
        assert result.path.endswith("_20261130_bcDrugSense.csv")
        text = open(result.path, encoding="utf-8").read()
        assert "S-2026" not in text and "XYLAZINE" not in text and "XYLAZINE" in caplog.text
        assert len(pandas.read_csv(result.path)) == 4
        assert checks.tier1(result.path, _small(registry.get_source("bcDrugSense").contract)).ok

    def test_the_file_scraped_before_the_site_added_columns_still_passes(self, tmp_path, monkeypatch):
        old_shown = [c for c in DS_SHOWN if c not in ("health_authority", "LSD")]
        _ds_web(monkeypatch, _ds_layout(_ds_rows(), shown=old_shown))
        result = ds.scrape(_ctx(tmp_path))
        assert checks.tier1(result.path, _small(registry.get_source("bcDrugSense").contract)).ok

    def test_same_rows_in_another_order_are_the_same_file(self, tmp_path, monkeypatch):
        rows, files = _ds_rows(), []
        for folder in ("a", "b"):
            (tmp_path / folder).mkdir()
            _ds_web(monkeypatch, _ds_layout(rows))
            files.append(open(ds.scrape(_ctx(tmp_path / folder)).path, "rb").read())
            rows = [rows[1], rows[0], rows[3], rows[2]]   # still newest first at the top
        assert files[0] == files[1]

    def test_a_table_that_is_no_longer_newest_first_is_an_error(self, tmp_path, monkeypatch):
        """The cheap check reads the first row only, so it must stay the newest."""
        _ds_web(monkeypatch, _ds_layout(list(reversed(_ds_rows()))))
        with pytest.raises(RuntimeError, match="no longer newest first"):
            ds.scrape(_ctx(tmp_path))
        assert os.listdir(tmp_path) == []

    def test_a_refused_table_leaves_nothing_behind(self, tmp_path, monkeypatch):
        _ds_web(monkeypatch, _ds_layout(_ds_rows(), shown=[c for c in DS_SHOWN if c != "category"]))
        with pytest.raises(RuntimeError, match="no longer shows Category"):
            ds.scrape(_ctx(tmp_path))
        assert os.listdir(tmp_path) == []


# ---------------------------------------------------------------------------------------------
# Saskatchewan Coroners (PDF report)
# ---------------------------------------------------------------------------------------------

MANNER = "Confirmed&SuspectedDrugToxicityDeathsbyMannerofDeath"
OPIOIDS = "BreakdownofOpioidDrugsIdentifiedinConfirmedDrugToxicityDeathsbyMannerofDeath"
PLACE = "ConfirmedDrugToxicityDeathsbyPlaceofDeath"


@pytest.fixture(scope="module")
def sk_lines():
    """The text of the public December 1, 2026 report, as pypdf reads it (one entry per line)."""
    with open(os.path.join(FIXTURES, "sk_drug_toxicity_report_lines.txt"), encoding="utf-8", newline="") as handle:
        return handle.read().split("\n")


@pytest.fixture(scope="module")
def sk_tables(sk_lines):
    return sk.as_lists(sk.parse_tables(sk_lines))


def _sk_product(changed="2026-12-04T20:53:12Z", formats=None):
    return {"activeTimestamp": changed,
            "productFormats": [{"productFormatId": 153341, "productFormatType": "PDF"}] if formats is None else formats}


def _sk_web(monkeypatch, lines, product=None):
    downloads = []
    monkeypatch.setattr(sk, "_http", lambda: "pool")
    monkeypatch.setattr(sk.web, "get_json", lambda url, http=None: product or _sk_product())

    def download(url, path, http=None):
        downloads.append(url)
        with open(path, "wb") as handle:
            handle.write(b"%PDF")
    monkeypatch.setattr(sk.web, "download", download)
    monkeypatch.setattr(sk, "read_pdf_lines", lambda path: lines)
    return downloads


class TestSaskatchewan:
    def test_listing_gives_the_pdf_and_the_utc_date_it_changed(self):
        assert sk.listing(_sk_product()) == (153341, dt.date(2026, 12, 4))
        assert sk.listing(_sk_product(changed="2026-12-04T23:30:00-06:00"))[1] == dt.date(2026, 12, 5)

    @pytest.mark.parametrize("product, message", [
        (_sk_product(formats=[]), "expected one PDF"),
        (_sk_product(formats=[{"productFormatId": 1, "productFormatType": "PDF"}] * 2), "expected one PDF"),
        ({"productFormats": [{"productFormatId": 1, "productFormatType": "PDF"}]}, "last changed"),
        (_sk_product(changed="recently"), "last changed"),
    ])
    def test_a_listing_we_cannot_read_is_an_error_not_unchanged(self, product, message):
        with pytest.raises(RuntimeError, match=message):
            sk.listing(product)

    def test_the_shipped_certificate_loads(self):
        """The one public intermediate the Publications Centre's server leaves out of its chain."""
        assert os.path.isfile(sk.INTERMEDIATE_CERT)
        assert sk._http() is not None

    def test_report_date_is_read_from_the_cover(self, sk_lines):
        assert sk.report_date(sk_lines) == dt.date(2026, 12, 1)
        with pytest.raises(RuntimeError, match="date was not found"):
            sk.report_date(["Saskatchewan Coroners Service", "DRUG TOXICITY DEATHS"])

    def test_the_parser_rebuilds_the_tables_the_cleaner_reads(self, sk_tables):
        assert set(sk.NEEDED_TABLES) <= set(sk_tables) and sk.table_problems(sk_tables) == []
        header, rows = sk_tables[MANNER]
        assert header == ["Year", "2021", "2022", "2023", "2024", "2025", "2026"]
        assert rows[0] == ["Accident-Confirmed", "388", "339", "425", "315", "306", "161"]
        assert rows[-2] == ["Suspected", "0", "0", "2*", "3*", "7*", "64*"]
        header, rows = sk_tables[OPIOIDS]
        assert header[:4] == ["Year", "MannerOfDeath", "Codeine", "Fentanyl"] and len(rows) == 24
        assert rows[20][:4] == ["2026", "Accident", "2", "56"]
        header, rows = sk_tables[PLACE]
        assert rows[0] == ["Saskatoon", "118", "83", "99", "92", "119", "55"]
        assert rows[-1] == ["Total", "412", "368", "451", "342", "332", "170"] and len(rows) == 206

    def test_a_report_missing_a_table_is_refused(self, sk_tables):
        without = {key: table for key, table in sk_tables.items() if key != PLACE}
        assert any(PLACE in problem and "not found" in problem for problem in sk.table_problems(without))

    def test_a_short_ragged_or_misheaded_table_is_refused(self, sk_tables):
        header, rows = sk_tables[PLACE]
        assert "has 3 rows" in sk.table_problems({**sk_tables, PLACE: (header, rows[:3])})[0]
        ragged = rows[:-1] + [rows[-1][:-1] + [None]]
        assert "fewer cells" in sk.table_problems({**sk_tables, PLACE: (header, ragged)})[0]
        assert "starts with column 'Place'" in sk.table_problems({**sk_tables, PLACE: (["Place"] + header[1:], rows)})[0]
        assert "wider than its heading" in sk.table_problems({**sk_tables, PLACE: (header + [None], rows)})[0]

    def test_unchanged_listing_downloads_nothing(self, tmp_path, monkeypatch, sk_lines):
        downloads = _sk_web(monkeypatch, sk_lines)
        result = sk.scrape(_ctx(tmp_path, _active(dt.date(2026, 12, 4))))
        assert result.kind == "no_new_data" and downloads == []

    def test_a_new_report_becomes_a_workbook_the_checks_and_the_cleaner_can_read(self, tmp_path, monkeypatch, sk_lines, sk_tables):
        downloads = _sk_web(monkeypatch, sk_lines)
        result = sk.scrape(_ctx(tmp_path, _active(dt.date(2026, 6, 19))))
        assert downloads == [f"{sk.API}/{sk.PRODUCT_ID}/formats/153341/download"]
        assert os.listdir(tmp_path) == ["20261204_20261201_skPubCentre.xlsx"]   # the PDF is gone
        assert (result.scraped_on, result.data_until) == (dt.date(2026, 12, 4), dt.date(2026, 12, 1))
        assert sk.read_tables(result.path) == sk_tables
        assert checks.tier1(result.path, registry.get_source("skPubCentre").contract).ok
        # the layout generate_visuals.pull_data reads: title in B1, column names in row 2, an empty
        # row, then the rows behind a running number
        raw = pandas.read_excel(result.path, engine="calamine", sheet_name="Table 1", header=None)
        assert raw.iat[0, 1] == MANNER and raw.iat[1, 1] == "Year" and raw.iloc[2].isna().all()
        assert (raw.iat[3, 0], raw.iat[3, 1], raw.iat[3, 2]) == (0, "Accident-Confirmed", "388")

    def test_the_same_report_is_the_same_bytes(self, tmp_path, monkeypatch, sk_lines):
        files = []
        for folder in ("a", "b"):
            (tmp_path / folder).mkdir()
            _sk_web(monkeypatch, sk_lines)
            files.append(open(sk.scrape(_ctx(tmp_path / folder)).path, "rb").read())
        assert files[0] == files[1]

    def test_a_report_whose_tables_changed_is_refused_and_leaves_nothing(self, tmp_path, monkeypatch, sk_lines):
        renamed = [line.replace("Place of Death", "Location of Death") for line in sk_lines]
        _sk_web(monkeypatch, renamed)
        with pytest.raises(RuntimeError, match="Saskatchewan report refused.*PlaceofDeath"):
            sk.scrape(_ctx(tmp_path))
        assert os.listdir(tmp_path) == []

    def test_an_uploaded_workbook_gets_the_same_test(self, tmp_path, sk_tables):
        path = str(tmp_path / "20261204_20261201_skPubCentre.xlsx")
        header, rows = sk_tables[PLACE]
        workbook.write_workbook(path, sk.sheets_of({**sk_tables, PLACE: (header, rows[:3])}))
        outcome = checks.tier1(path, registry.get_source("skPubCentre").contract)
        assert not outcome.ok and any("has 3 rows" in r.message for r in outcome.results)

    def test_cells_for_the_compare_page(self, tmp_path, sk_tables):
        path = str(tmp_path / "20261204_20261201_skPubCentre.xlsx")
        workbook.write_workbook(path, sk.sheets_of(sk_tables))
        cells = registry.get_source("skPubCentre").contract.cells(path)
        assert set(cells) == set(sk.NEEDED_TABLES)
        assert cells[MANNER][("Accident-Confirmed", "2026")] == "161"
        assert cells[OPIOIDS][("2026 Accident", "Fentanyl")] == "56"   # year and manner together name a row
        assert cells[PLACE][("Regina", "2021")] == "198"


# ---------------------------------------------------------------------------------------------
# ODPRN (upload-only: the converter)
# ---------------------------------------------------------------------------------------------

def _odprn_sheets():
    units = [c for c in registry.get_source("onODPRN").contract.sheets[odprn.PHU].required if c not in ("date", "All")]
    months = ["202601", "202602"]
    phu = pandas.DataFrame({"date": months, **{unit: [1, 2] for unit in units}, "All": [68, "*"]})
    provincial = pandas.DataFrame([[2026, 1, 132, 8, "*", "*"], [2026.0, 2, 93, 25, 14.0, "3"]], columns=odprn.PROVINCIAL_COLUMNS)
    return {odprn.PROVINCIAL: provincial, odprn.PHU: phu}


class TestOdprn:
    def test_newest_month(self):
        assert odprn.newest_month(_odprn_sheets()) == dt.date(2026, 2, 1)

    def test_the_cleaned_workbook_is_named_for_upload_and_passes_its_check(self, tmp_path, monkeypatch):
        monkeypatch.setattr(odprn, "clean_workbook", lambda path: _odprn_sheets())
        path = odprn.convert("downloaded.xlsx", str(tmp_path), scraped_on=dt.date(2026, 12, 8))
        assert os.path.basename(path) == "20261208_20260201_onODPRN.xlsx"
        assert checks.tier1(path, _small(registry.get_source("onODPRN").contract)).ok
        provincial = pandas.read_excel(path, engine="calamine", sheet_name=odprn.PROVINCIAL)
        assert provincial["stimulant"].tolist() == ["*", 14] and provincial["other drug"].tolist() == ["*", 3]
        phu = pandas.read_excel(path, engine="calamine", sheet_name=odprn.PHU)
        assert phu["date"].tolist() == [202601, 202602] and phu["All"].tolist() == [68, "*"]

    def test_a_typed_date_wins_and_the_same_data_is_the_same_bytes(self, tmp_path, monkeypatch):
        monkeypatch.setattr(odprn, "clean_workbook", lambda path: _odprn_sheets())
        files = []
        for folder in ("a", "b"):
            (tmp_path / folder).mkdir()
            path = odprn.convert("downloaded.xlsx", str(tmp_path / folder), until=dt.date(2026, 2, 28), scraped_on=dt.date(2026, 12, 8))
            assert os.path.basename(path) == "20261208_20260228_onODPRN.xlsx"
            files.append(open(path, "rb").read())
        assert files[0] == files[1]

    def test_a_workbook_without_both_sheets_is_refused(self, tmp_path):
        path = str(tmp_path / "other.xlsx")
        workbook.write_workbook(path, {"Something else": (["a"], [[1]])})
        with pytest.raises(ValueError, match="no sheet named Provincial Substance Toxicity, PHU Confirmed & Probable"):
            odprn.clean_workbook(path)

    def test_a_renamed_health_unit_stops_at_the_check_with_a_hint(self, tmp_path, monkeypatch):
        sheets = _odprn_sheets()
        sheets[odprn.PHU] = sheets[odprn.PHU].rename(columns={"Peel Public Health": "Peel Region Public Health"})
        monkeypatch.setattr(odprn, "clean_workbook", lambda path: sheets)
        outcome = checks.tier1(odprn.convert("downloaded.xlsx", str(tmp_path)), _small(registry.get_source("onODPRN").contract))
        assert not outcome.ok
        assert any("missing column 'Peel Public Health'" in r.message and "Peel Region Public Health" in r.message
                   for r in outcome.results)
