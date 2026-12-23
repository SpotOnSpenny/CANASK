import datetime as dt
import logging
import random

import pytest

from data_scraping import checks, registry
from data_scraping.context import ActiveMeta, ScrapeContext
from data_scraping.scraping_utilities import arcgis
from data_scraping.sources import onOttawaPolice as police
from data_scraping.sources import onOttawaPublicHealth as oph

D = dt.date
ED_FIELD, DEATHS_FIELD = oph.MEASURES[0][2], oph.MEASURES[1][2]
EDITED = D(2026, 11, 23)
EDITED_MS = 1795453299697   # 2026-11-23T17:01:39Z


def _ctx(tmp_path, active_scraped_on=None):
    active = ActiveMeta(D(2026, 11, 16), active_scraped_on, "scrapes/k") if active_scraped_on else None
    return ScrapeContext(str(tmp_path), active, None)


def _info(monkeypatch, stamp=EDITED_MS):
    requested = []
    monkeypatch.setattr(arcgis, "layer_info",
                        lambda layer: requested.append(layer) or {"editingInfo": {"dataLastEditDate": stamp}})
    return requested


def _no_rows_allowed(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("rows were requested although nothing changed")
    monkeypatch.setattr(arcgis, "query_all", refuse)


# --- Ottawa Public Health ------------------------------------------------------------------------

def _weeks(field, start, values):
    return [{oph.WEEK_FIELD: (start + dt.timedelta(days=7 * n)).isoformat(), field: value, "ObjectId": 900 - n}
            for n, value in enumerate(values) if value is not None]


def _oph_tables(monkeypatch, ed, deaths):
    by_layer = {oph.MEASURES[0][1]: ed, oph.MEASURES[1][1]: deaths}
    monkeypatch.setattr(arcgis, "query_all", lambda layer, order_by, out_fields="*": list(by_layer[layer]))


def _read(path):
    return open(path, encoding="utf-8", newline="").read()


class TestOttawaPublicHealth:
    def test_unchanged_tables_pull_no_rows(self, tmp_path, monkeypatch):
        requested = _info(monkeypatch)
        _no_rows_allowed(monkeypatch)
        result = oph.scrape(_ctx(tmp_path, active_scraped_on=EDITED))
        assert result.kind == "no_new_data" and "2026-11-23" in result.reason
        assert len(requested) == 2          # one metadata request per table, nothing else
        assert list(tmp_path.iterdir()) == []

    def test_an_edit_after_the_active_version_is_pulled(self, tmp_path, monkeypatch):
        _info(monkeypatch)
        _oph_tables(monkeypatch, _weeks(ED_FIELD, D(2026, 11, 2), [76, 68, 61]),
                    _weeks(DEATHS_FIELD, D(2026, 11, 2), [4, 8]))
        result = oph.scrape(_ctx(tmp_path, active_scraped_on=D(2026, 11, 16)))
        assert result.kind == "new_data"
        assert result.scraped_on == EDITED                 # the source's edit date, not today
        assert result.data_until == D(2026, 11, 23)        # newest week (11-16, ED) + 7 days
        assert result.path.endswith("20261123_20261123_onOttawaPublicHealth.csv")
        assert _read(result.path) == ("week_start,measure,count\n"
                                      "2026-11-02,deaths,4\n2026-11-09,deaths,8\n"
                                      "2026-11-02,ed_visits,76\n2026-11-09,ed_visits,68\n2026-11-16,ed_visits,61\n")

    def test_first_run_has_no_active_version_and_pulls(self, tmp_path, monkeypatch):
        _info(monkeypatch)
        _oph_tables(monkeypatch, _weeks(ED_FIELD, D(2026, 11, 2), [76]), _weeks(DEATHS_FIELD, D(2026, 11, 2), [4]))
        assert oph.scrape(_ctx(tmp_path)).kind == "new_data"

    def test_the_later_of_the_two_edit_dates_decides(self, tmp_path, monkeypatch):
        stamps = iter([EDITED_MS - 7 * 86400000, EDITED_MS])   # ED untouched, deaths edited
        monkeypatch.setattr(arcgis, "layer_info", lambda layer: {"editingInfo": {"dataLastEditDate": next(stamps)}})
        _oph_tables(monkeypatch, _weeks(ED_FIELD, D(2026, 11, 2), [76]), _weeks(DEATHS_FIELD, D(2026, 11, 2), [4]))
        assert oph.scrape(_ctx(tmp_path, active_scraped_on=D(2026, 11, 16))).scraped_on == EDITED

    def test_a_missing_week_stays_a_gap_and_is_logged(self, tmp_path, monkeypatch, caplog):
        _info(monkeypatch)
        _oph_tables(monkeypatch, _weeks(ED_FIELD, D(2025, 3, 3), [50, 51, 52, 53]),
                    _weeks(DEATHS_FIELD, D(2025, 3, 3), [3, None, 5, None, 2]))   # 03-10 and 03-24 absent
        with caplog.at_level(logging.WARNING):
            result = oph.scrape(_ctx(tmp_path))
        text = _read(result.path)
        assert "2025-03-10,deaths" not in text and "2025-03-24,deaths" not in text
        assert ",deaths,0" not in text                       # never written as zero
        assert "2025-03-10, 2025-03-24" in caplog.text and "deaths" in caplog.text

    def test_missing_weeks_reports_only_gaps_inside_the_range(self):
        rows = [(D(2025, 3, 3), "deaths", 3), (D(2025, 3, 17), "deaths", 5), (D(2025, 3, 3), "ed_visits", 50)]
        assert oph.missing_weeks(rows) == {"deaths": [D(2025, 3, 10)]}

    def test_identical_data_writes_identical_bytes_whatever_the_row_order(self, tmp_path, monkeypatch):
        _info(monkeypatch)
        ed, deaths = _weeks(ED_FIELD, D(2022, 1, 3), range(40, 80)), _weeks(DEATHS_FIELD, D(2022, 1, 3), range(1, 30))
        outputs = []
        for seed in (1, 2):
            shuffled_ed, shuffled_deaths = list(ed), list(deaths)
            random.Random(seed).shuffle(shuffled_ed)
            random.Random(seed).shuffle(shuffled_deaths)
            _oph_tables(monkeypatch, shuffled_ed, shuffled_deaths)
            work = tmp_path / str(seed)
            work.mkdir()
            outputs.append(_read(oph.scrape(_ctx(work)).path))
        assert outputs[0] == outputs[1]

    @pytest.mark.parametrize("bad_row, message", [
        ({oph.WEEK_FIELD: "2026-11-03", DEATHS_FIELD: 4}, "2026-11-03 is not a Monday"),
        ({oph.WEEK_FIELD: "2026-11-02", DEATHS_FIELD: 9}, "2026-11-02 appears more than once"),
        ({oph.WEEK_FIELD: "Nov 9, 2026", DEATHS_FIELD: 4}, "is not a YYYY-MM-DD date"),
        ({oph.WEEK_FIELD: 1795453299697, DEATHS_FIELD: 4}, "is not a YYYY-MM-DD date"),
        ({oph.WEEK_FIELD: "2026-11-09", DEATHS_FIELD: None}, "has count None"),
        ({oph.WEEK_FIELD: "2026-11-09", DEATHS_FIELD: -1}, "has count -1"),
        ({oph.WEEK_FIELD: "2026-11-09", DEATHS_FIELD: "<5"}, "has count '<5'"),
        ({oph.WEEK_FIELD: "2026-11-09", DEATHS_FIELD: 2.5}, "has count 2.5"),
    ])
    def test_a_malformed_row_refuses_the_whole_file(self, tmp_path, monkeypatch, bad_row, message):
        _info(monkeypatch)
        _oph_tables(monkeypatch, _weeks(ED_FIELD, D(2026, 11, 2), [76]),
                    _weeks(DEATHS_FIELD, D(2026, 11, 2), [4]) + [bad_row])
        with pytest.raises(ValueError, match=message):
            oph.scrape(_ctx(tmp_path))
        assert list(tmp_path.iterdir()) == []

    def test_a_renamed_count_field_is_named_once(self, tmp_path, monkeypatch):
        _info(monkeypatch)
        _oph_tables(monkeypatch, _weeks(ED_FIELD, D(2026, 11, 2), [76, 68]),
                    _weeks("Deaths_renamed", D(2026, 11, 2), [4, 8]))
        with pytest.raises(ValueError) as error:
            oph.scrape(_ctx(tmp_path))
        assert str(error.value).count(DEATHS_FIELD) == 1 and "Deaths_renamed" in str(error.value)

    def test_an_empty_table_is_refused(self, tmp_path, monkeypatch):
        _info(monkeypatch)
        _oph_tables(monkeypatch, _weeks(ED_FIELD, D(2026, 11, 2), [76]), [])
        with pytest.raises(ValueError, match="deaths: the table returned no rows"):
            oph.scrape(_ctx(tmp_path))

    def test_many_problems_are_capped_in_the_message(self):
        features = [{oph.WEEK_FIELD: f"bad-{n}", DEATHS_FIELD: 1} for n in range(30)]
        rows, problems = oph.tidy("deaths", features, DEATHS_FIELD)
        assert rows == [] and len(problems) == 30

    def test_written_file_passes_the_registry_contract(self, tmp_path, monkeypatch):
        _info(monkeypatch)
        _oph_tables(monkeypatch, _weeks(ED_FIELD, D(2022, 1, 3), [50] * 255),
                    _weeks(DEATHS_FIELD, D(2022, 1, 3), [4] * 252))
        result = oph.scrape(_ctx(tmp_path))
        outcome = checks.tier1(result.path, registry.get_source("onOttawaPublicHealth").contract)
        assert outcome.ok, [r.message for r in outcome.results]
        assert not any(r.level == "notice" for r in outcome.results)


# --- Ottawa Police -------------------------------------------------------------------------------

def _ms(year, month, day, hour=5):
    return int(dt.datetime(year, month, day, hour, tzinfo=dt.timezone.utc).timestamp() * 1000)


def _call(oid, year, month, day, narcan="N/A", hour=5, **overrides):
    weekday = police._WEEKDAYS[D(year, month, day).weekday()]
    row = {"OBJECTID": oid, "REP_DATE": _ms(year, month, day, hour), "DOW": weekday, "YEAR": year,
           "NARCAN_ADM": narcan}
    row.update(overrides)
    return row


def _police_table(monkeypatch, rows):
    asked = []
    monkeypatch.setattr(arcgis, "query_all",
                        lambda layer, order_by, out_fields="*": asked.append((layer, order_by)) or list(rows))
    return asked


POLICE_EDITED_MS = _ms(2026, 4, 30, hour=13)


class TestOttawaPolice:
    def test_unchanged_table_pulls_no_rows(self, tmp_path, monkeypatch):
        requested = _info(monkeypatch, POLICE_EDITED_MS)
        _no_rows_allowed(monkeypatch)
        result = police.scrape(_ctx(tmp_path, active_scraped_on=D(2026, 4, 30)))
        assert result.kind == "no_new_data" and requested == [police.LAYER]
        assert list(tmp_path.iterdir()) == []

    def test_new_data_is_a_sorted_line_list_without_object_ids(self, tmp_path, monkeypatch):
        _info(monkeypatch, POLICE_EDITED_MS)
        asked = _police_table(monkeypatch, [
            _call(1, 2025, 12, 31, "Yes"), _call(2, 2024, 10, 29, "Yes"),
            _call(3, 2024, 7, 17, hour=4), _call(4, 2024, 10, 29, "No"), _call(5, 2024, 10, 29, "Yes")])
        result = police.scrape(_ctx(tmp_path, active_scraped_on=D(2025, 5, 1)))
        assert asked == [(police.LAYER, "OBJECTID")]
        assert result.scraped_on == D(2026, 4, 30) and result.data_until == D(2026, 1, 1)
        assert result.path.endswith("20260430_20260101_onOttawaPolice.csv")
        assert _read(result.path) == ("reported_date,day_of_week,year,narcan_administered\n"
                                      "2024-07-17,Wednesday,2024,N/A\n"       # 04:00Z = summer midnight
                                      "2024-10-29,Tuesday,2024,No\n"
                                      "2024-10-29,Tuesday,2024,Yes\n2024-10-29,Tuesday,2024,Yes\n"   # two calls stay two rows
                                      "2025-12-31,Wednesday,2025,Yes\n")

    def test_identical_data_writes_identical_bytes_whatever_the_row_order(self, tmp_path, monkeypatch):
        _info(monkeypatch, POLICE_EDITED_MS)
        calls = [_call(n, 2024, 1 + n % 12, 1 + n % 28, ("Yes", "No", "N/A")[n % 3]) for n in range(200)]
        outputs = []
        for seed in (1, 2):
            shuffled = [dict(row, OBJECTID=5000 - row["OBJECTID"]) for row in calls]   # ids change too
            random.Random(seed).shuffle(shuffled)
            _police_table(monkeypatch, shuffled)
            work = tmp_path / str(seed)
            work.mkdir()
            outputs.append(_read(police.scrape(_ctx(work)).path))
        assert outputs[0] == outputs[1]

    @pytest.mark.parametrize("bad_row, message", [
        (_call(9, 2024, 10, 29, DOW="Monday"), "2024-10-29 is a Tuesday but the source says 'Monday'"),
        (_call(9, 2024, 10, 29, YEAR=2023), "2024-10-29 is listed under year 2023"),
        (_call(9, 2024, 10, 29, REP_DATE="2024-10-29"), "is not a timestamp"),
        (_call(9, 2024, 10, 29, REP_DATE=None), "is not a timestamp"),
        # a source that starts storing true UTC midnight for a late-evening call lands a day off
        (_call(9, 2024, 10, 29, REP_DATE=_ms(2024, 10, 30, hour=1)), "2024-10-30 is a Wednesday but the source says 'Tuesday'"),
    ])
    def test_a_row_that_disagrees_with_the_source_refuses_the_whole_file(self, tmp_path, monkeypatch, bad_row, message):
        _info(monkeypatch, POLICE_EDITED_MS)
        _police_table(monkeypatch, [_call(1, 2024, 7, 17), bad_row])
        with pytest.raises(ValueError, match=message):
            police.scrape(_ctx(tmp_path))
        assert list(tmp_path.iterdir()) == []

    def test_a_dropped_field_is_refused(self, tmp_path, monkeypatch):
        _info(monkeypatch, POLICE_EDITED_MS)
        row = _call(1, 2024, 7, 17)
        del row["NARCAN_ADM"]
        _police_table(monkeypatch, [row])
        with pytest.raises(ValueError, match="NARCAN_ADM missing"):
            police.scrape(_ctx(tmp_path))

    def test_a_blank_naloxone_value_is_kept_blank(self):
        rows, problems = police.tidy([_call(1, 2024, 7, 17, NARCAN_ADM=None)])
        assert problems == [] and rows == [(D(2024, 7, 17), "Wednesday", 2024, "")]

    def test_written_file_passes_the_registry_contract(self, tmp_path, monkeypatch):
        _info(monkeypatch, POLICE_EDITED_MS)
        start = D(2017, 3, 2)
        calls = []
        for n in range(6100):
            day = start + dt.timedelta(days=n % 3000)
            calls.append(_call(n, day.year, day.month, day.day, ("Yes", "No", "N/A")[n % 3]))
        _police_table(monkeypatch, calls)
        result = police.scrape(_ctx(tmp_path))
        outcome = checks.tier1(result.path, registry.get_source("onOttawaPolice").contract)
        assert outcome.ok, [r.message for r in outcome.results]
        assert not any(r.level == "notice" for r in outcome.results)   # "N/A" must not read as a new value


# --- Registry ------------------------------------------------------------------------------------

@pytest.mark.parametrize("key, module", [("onOttawaPublicHealth", oph), ("onOttawaPolice", police)])
def test_ottawa_sources_are_registered_as_automated(key, module):
    spec = registry.get_source(key)
    assert module.KEY == key and spec in registry.automated_sources()
    assert registry.resolve_scrape(spec) is module.scrape


def test_police_calls_have_no_rebuild_target_yet():
    # Collected ahead of being shown: publishing must not rebuild anything (orchestrator._rebuild_v1).
    # When a cleaner starts reading it, add it to TARGET_SOURCES and delete this test.
    assert registry.rebuild_targets(registry.get_source("onOttawaPolice")) == []


@pytest.mark.parametrize("key", ["onOttawaPublicHealth", "onOttawaOpenData", "onOttawaParamedic"])
def test_the_shown_ottawa_sources_rebuild_the_municipal_report(key):
    assert registry.rebuild_targets(registry.get_source(key)) == ["ottawa"]


def test_no_source_key_is_contained_in_another():
    # pull_data() finds a source's file by substring, so one key inside another would pick up the
    # wrong file.
    keys = list(registry.SOURCES)
    assert [(a, b) for a in keys for b in keys if a != b and a in b] == []
