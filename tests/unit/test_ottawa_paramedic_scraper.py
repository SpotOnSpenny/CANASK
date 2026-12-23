import datetime as dt
import logging
import shutil

import pytest

from data_scraping import checks, registry
from data_scraping.context import ActiveMeta, ScrapeContext
from data_scraping.scraping_utilities import powerbi, workbook
from data_scraping.sources import onOttawaParamedic as pm

D = dt.date
TITLE = "Rate of Ottawa Paramedic Service calls for suspected overdose by ONS neighborhood, November 2025 to October 2026"


def _ms(day):
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp() * 1000)


def _weeks(start, values):
    return [{pm.WEEK: _ms(start + dt.timedelta(days=7 * n)), pm.CALLS: value} for n, value in enumerate(values)]


def _months(pairs):
    return [{pm.YEAR: year, pm.MONTH: name, pm.CALLS: calls, "Min(LocalDateTable.Date)": 0} for year, name, calls in pairs]


def _hood(ons_id, name, calls, rate):
    return {pm.ONS_ID: ons_id, pm.ONS_NAME: name, pm.ONS_CALLS: calls, pm.ONS_RATE: rate, "Sum(other)": 1142}


WEEKLY = _weeks(D(2026, 11, 2), [105, 125, 119])
MONTHLY = _months([(2026, "September", 530), (2026, "October", 496)])
HOODS = [_hood(None, None, "''", "''"), _hood(3001, "Airport", "9L", "''"),
         _hood(3061, "Katimavik - Hazeldean", "14L", "114.94252873563218D"), _hood(3031, "Constance Bay", "''", "''")]


def _dashboard(monkeypatch, weekly=WEEKLY, monthly=MONTHLY, hoods=HOODS, refreshed=D(2026, 11, 23), title=TITLE):
    """Stand in for the report: returns the list of chart queries the scraper replays."""
    charts = {id(pm.WEEKLY_CHART): ("weekly", weekly), id(pm.MONTHLY_CHART): ("monthly", monthly),
              id(pm.NEIGHBOURHOOD_CHART): ("neighbourhoods", hoods)}
    replayed = []
    monkeypatch.setattr(powerbi, "open_report", lambda url: "report")
    monkeypatch.setattr(powerbi, "last_refresh_date", lambda report: refreshed)
    monkeypatch.setattr(powerbi, "find_visual", lambda report, page, projections: charts[id(projections)])
    monkeypatch.setattr(powerbi, "visual_title", lambda chart: title if chart[0] == "neighbourhoods" else None)
    monkeypatch.setattr(powerbi, "query_visual", lambda report, chart: replayed.append(chart[0]) or list(chart[1]))
    return replayed


def _ctx(tmp_path, seen_on=None, live=None):
    active = ActiveMeta(D(2026, 11, 16), seen_on, str(live) if live else "scrapes/k") if (seen_on or live) else None
    return ScrapeContext(str(tmp_path), active, None, fetch_active=lambda key, dest: shutil.copyfile(key, dest))


def test_no_refresh_since_the_last_look_replays_nothing(tmp_path, monkeypatch):
    replayed = _dashboard(monkeypatch)
    result = pm.scrape(_ctx(tmp_path, seen_on=D(2026, 11, 23)))
    assert result.kind == "no_new_data" and "2026-11-23" in result.reason
    assert replayed == [] and list(tmp_path.iterdir()) == []


def test_new_data_is_one_workbook_with_three_sheets(tmp_path, monkeypatch, caplog):
    replayed = _dashboard(monkeypatch)
    with caplog.at_level(logging.WARNING):
        result = pm.scrape(_ctx(tmp_path))
    assert replayed == ["weekly", "monthly", "neighbourhoods"]
    assert result.scraped_on == D(2026, 11, 23)             # the dashboard's refresh date, not today
    assert result.data_until == D(2026, 11, 23)             # newest week (11-16) + 7 days
    assert result.path.endswith("20261123_20261123_onOttawaParamedic.xlsx")
    sheets = workbook.read_workbook(result.path)
    assert sheets["weekly"] == (("week_start", "calls"), [("2026-11-02", 105), ("2026-11-09", 125), ("2026-11-16", 119)])
    assert sheets["monthly"] == (("month", "calls"), [("2026-09", 530), ("2026-10", 496)])
    assert sheets["neighbourhoods"][0] == pm.SHEETS["neighbourhoods"][0]
    assert sheets["neighbourhoods"][1] == [
        ("2025-11", "2026-10", 3001, "Airport", 9, None, "2026-11-23"),                       # rate suppressed
        ("2025-11", "2026-10", 3031, "Constance Bay", None, None, "2026-11-23"),              # count suppressed too
        ("2025-11", "2026-10", 3061, "Katimavik - Hazeldean", 14, 114.942529, "2026-11-23")]   # rate rounded to 6 dp
    assert "1 chart row(s) with no neighbourhood were left out" in caplog.text
    assert [p.name for p in tmp_path.iterdir()] == ["20261123_20261123_onOttawaParamedic.xlsx"]


def test_history_is_merged_onto_the_live_version(tmp_path, monkeypatch):
    # first version: an older window
    _dashboard(monkeypatch, weekly=_weeks(D(2026, 10, 26), [152, 100, 120]), refreshed=D(2026, 11, 16),
               monthly=_months([(2026, "August", 483), (2026, "September", 529)]),
               hoods=[_hood(3001, "Airport", "8L", "''")],
               title="Rate of ... by ONS neighborhood, October 2025 to September 2026")
    first_dir = tmp_path / "first"
    first_dir.mkdir()
    live = pm.scrape(_ctx(first_dir)).path
    # second version: the window has moved on, and the dashboard revised 11-02 and September
    _dashboard(monkeypatch)
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    sheets = workbook.read_workbook(pm.scrape(_ctx(second_dir, seen_on=D(2026, 11, 16), live=live)).path)
    assert sheets["weekly"][1] == [("2026-10-26", 152),                     # only the previous version has it
                                   ("2026-11-02", 105),                     # fresh wins (was 100)
                                   ("2026-11-09", 125), ("2026-11-16", 119)]
    assert sheets["monthly"][1] == [("2026-08", 483), ("2026-09", 530), ("2026-10", 496)]
    periods = [(row[1], row[2]) for row in sheets["neighbourhoods"][1]]
    assert ("2026-09", 3001) in periods and ("2026-10", 3001) in periods   # one snapshot per window, both kept
    assert [p.name for p in second_dir.iterdir()] == ["20261123_20261123_onOttawaParamedic.xlsx"]   # no leftover copy


def test_merging_unchanged_data_onto_itself_reproduces_the_file(tmp_path, monkeypatch):
    _dashboard(monkeypatch)
    first_dir, second_dir = tmp_path / "1", tmp_path / "2"
    first_dir.mkdir(), second_dir.mkdir()
    live = pm.scrape(_ctx(first_dir)).path
    again = pm.scrape(_ctx(second_dir, seen_on=D(2026, 11, 22), live=live)).path
    assert checks.file_hash(live) == checks.file_hash(again)


def _pull(tmp_path, monkeypatch, name, live=None, seen_on=None, **dashboard):
    """One scrape into its own folder -> the neighbourhood rows it wrote, and the file."""
    _dashboard(monkeypatch, **dashboard)
    folder = tmp_path / name
    folder.mkdir()
    path = pm.scrape(_ctx(folder, seen_on=seen_on, live=live)).path
    return workbook.read_workbook(path)["neighbourhoods"][1], path


def test_each_window_keeps_the_date_it_was_pulled(tmp_path, monkeypatch):
    """The dashboard's title is the only name a window has, and it has been wrong: the date a
    window was read is what tells two of them apart later."""
    _, live = _pull(tmp_path, monkeypatch, "first", refreshed=D(2026, 11, 16), hoods=[_hood(3001, "Airport", "8L", "''")],
                    title="Rate of ... by ONS neighborhood, October 2025 to September 2026")
    rows, _ = _pull(tmp_path, monkeypatch, "second", live=live, seen_on=D(2026, 11, 16))
    assert {(row[0], row[1]): row[6] for row in rows} == {
        ("2025-10", "2026-09"): "2026-11-16", ("2025-11", "2026-10"): "2026-11-23"}


def test_a_pull_date_moves_only_when_the_figures_do(tmp_path, monkeypatch):
    _, live = _pull(tmp_path, monkeypatch, "first", refreshed=D(2026, 11, 23))
    revised = [_hood(3001, "Airport", "10L", "''"), *HOODS[2:]]            # Airport: 9 -> 10 calls
    rows, _ = _pull(tmp_path, monkeypatch, "second", live=live, seen_on=D(2026, 11, 23), refreshed=D(2026, 11, 30),
                    hoods=revised)
    assert {row[3]: (row[4], row[6]) for row in rows} == {
        "Airport": (10, "2026-11-30"),                         # read again with a new figure
        "Constance Bay": (None, "2026-11-23"), "Katimavik - Hazeldean": (14, "2026-11-23")}


def test_a_refresh_that_changes_no_figure_reproduces_the_file(tmp_path, monkeypatch):
    """Otherwise every refresh of the dashboard would be a new version, figures changed or not."""
    _, live = _pull(tmp_path, monkeypatch, "first", refreshed=D(2026, 11, 23))
    _, again = _pull(tmp_path, monkeypatch, "second", live=live, seen_on=D(2026, 11, 23), refreshed=D(2026, 11, 24))
    assert checks.file_hash(live) == checks.file_hash(again)


def test_a_live_version_from_before_pull_dates_is_given_what_is_known(tmp_path, monkeypatch):
    """Its newest window was read on that version's own date (in its file name); when an earlier
    window was read is not known, and stays blank."""
    live = tmp_path / "38_20261116_20261116_onOttawaParamedic.xlsx"
    before = pm.SHEETS["neighbourhoods"][0][:-1]
    workbook.write_workbook(live, {"neighbourhoods": (before, [
        ("2025-09", "2026-08", 3001, "Airport", 7, None), ("2025-10", "2026-09", 3001, "Airport", 8, None)])})
    rows, _ = _pull(tmp_path, monkeypatch, "work", live=live, seen_on=D(2026, 11, 16))
    assert sorted({(row[1], row[6]) for row in rows}, key=str) == sorted(
        {("2026-08", None), ("2026-09", "2026-11-16"), ("2026-10", "2026-11-23")}, key=str)


def test_a_live_version_with_other_columns_is_refused(tmp_path, monkeypatch):
    _dashboard(monkeypatch)
    live = tmp_path / "live.xlsx"
    workbook.write_workbook(live, {"weekly": (("week", "paramedic_calls"), [("2026-10-26", 152)])})
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ValueError, match="live version's 'weekly' sheet has columns"):
        pm.scrape(_ctx(work, seen_on=D(2026, 11, 16), live=live))
    assert list(work.iterdir()) == []


def test_merge_keeps_one_row_per_key_and_sorts():
    previous = [("2026-10-26", 152), ("2026-11-02", 100)]
    fresh = [("2026-11-09", 125), ("2026-11-02", 105)]
    assert pm.merge(previous, fresh, 1) == [("2026-10-26", 152), ("2026-11-02", 105), ("2026-11-09", 125)]
    hoods = pm.merge([("2025-10", "2026-09", 3001, "Airport", None, None)],
                     [("2025-11", "2026-10", 3001, "Airport", 9, None)], 3)
    assert len(hoods) == 2


@pytest.mark.parametrize("override, message", [
    (dict(weekly=_weeks(D(2026, 11, 3), [5])), "weekly: 2026-11-03 is not a Monday"),
    (dict(weekly=WEEKLY + _weeks(D(2026, 11, 2), [1])), "weekly: week 2026-11-02 appears more than once"),
    (dict(weekly=[{pm.WEEK: "2026-11-02", pm.CALLS: 5}]), "weekly: week '2026-11-02' is not a date"),
    (dict(weekly=_weeks(D(2026, 11, 2), [None])), "weekly: week 2026-11-02 has no count"),
    (dict(weekly=_weeks(D(2026, 11, 2), [-4])), "-4 is not a count"),
    (dict(weekly=_weeks(D(2026, 11, 2), [2.5])), "2.5 is not a count"),
    (dict(weekly=[]), "weekly: the chart returned no rows"),
    (dict(weekly=[{pm.WEEK: 0}]), "weekly: field.s. missing: " + pm.CALLS),
    (dict(monthly=_months([(2026, "Octobre", 496)])), "monthly: 'Octobre' 2026 is not a month"),
    (dict(monthly=_months([(2026, "October", 496), (2026, "October", 1)])), "monthly: 2026-10 appears more than once"),
    (dict(hoods=[_hood(3001, "Airport", "9L", "''"), _hood(3001, "Airport", "9L", "''")]), "neighbourhoods: 3001 appears more than once"),
    (dict(hoods=[_hood(3001, "", "9L", "''")]), "is not a neighbourhood"),
    (dict(hoods=[_hood(3001, "Airport", "'<5'", "''")]), "neighbourhoods: Airport: '<5' is not a count"),
    (dict(title="Rate of calls by ONS neighborhood"), "no 'Month YYYY to Month YYYY' window in the chart title"),
    (dict(title=None), "no 'Month YYYY to Month YYYY' window in the chart title"),
])
def test_anything_malformed_refuses_the_whole_workbook(tmp_path, monkeypatch, override, message):
    _dashboard(monkeypatch, **override)
    with pytest.raises(ValueError, match=message):
        pm.scrape(_ctx(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_window_from_title():
    assert pm.window_from_title(TITLE) == ("2025-11", "2026-10")
    assert pm.window_from_title("x, January 2026 to December 2026") == ("2026-01", "2026-12")


def test_the_charts_are_found_by_the_fields_they_show(monkeypatch):
    # the real find_visual, against a report shaped like the dashboard's
    import json

    def chart(name, projections):
        single = {"projections": {role: [{"queryRef": ref} for ref in refs] for role, refs in projections.items()}}
        return {"config": json.dumps({"name": name, "singleVisual": single})}
    visuals = [chart("weekly", {"Category": [pm.WEEK], "Y": [pm.CALLS]}),
               chart("monthly", {"Y": [pm.CALLS], "Category": [pm.YEAR, pm.MONTH]}),
               chart("count map", {"Category": [pm.ONS_ID], "Tooltips": [pm.ONS_NAME], "Value": [pm.ONS_CALLS]}),
               chart("rate map", {"Category": [pm.ONS_ID], "Tooltips": [pm.ONS_NAME, pm.ONS_CALLS], "Value": [pm.ONS_RATE]}),
               chart("ed visits", {"Category": ["ED.Start of Week"], "Y": ["ED.Visits"]})]
    report = powerbi.Report("api", "key", {"models": [{}], "exploration": {"sections": [
        {"name": pm.PAGE, "visualContainers": visuals}, {"name": "french page", "visualContainers": visuals}]}})
    found = [json.loads(powerbi.find_visual(report, pm.PAGE, wanted)["config"])["name"]
             for wanted in (pm.WEEKLY_CHART, pm.MONTHLY_CHART, pm.NEIGHBOURHOOD_CHART)]
    assert found == ["weekly", "monthly", "rate map"]


def test_embed_link_is_a_publish_to_web_link():
    assert powerbi.resource_key(pm.EMBED_URL) == "1dbe7311-1220-4a2b-b67e-1b79baf3ddb8"


def test_every_written_column_is_in_the_registry_contract():
    contract = registry.get_source("onOttawaParamedic").contract
    assert set(contract.sheets) == set(pm.SHEETS)
    for sheet, (columns, _) in pm.SHEETS.items():
        assert set(contract.sheets[sheet].required) == set(columns), sheet


def test_written_workbook_passes_the_registry_contract_shape(tmp_path, monkeypatch):
    import dataclasses
    from data_scraping.contracts import FileContract
    _dashboard(monkeypatch)
    result = pm.scrape(_ctx(tmp_path))
    real = registry.get_source("onOttawaParamedic").contract
    small = FileContract(ext="xlsx", sheets={name: dataclasses.replace(sheet, min_rows=1)
                                             for name, sheet in real.sheets.items()})   # tiny fixture tables
    outcome = checks.tier1(result.path, small)
    assert outcome.ok, [r.message for r in outcome.results]
    assert not any(r.level == "notice" for r in outcome.results)


def test_paramedic_source_is_registered():
    spec = registry.get_source("onOttawaParamedic")
    assert pm.KEY == spec.key and registry.resolve_scrape(spec) is pm.scrape
    assert spec in registry.automated_sources()
