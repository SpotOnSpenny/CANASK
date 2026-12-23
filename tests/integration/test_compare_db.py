"""compare.site_effect: what publishing a version would change on the site, chart by chart -- a dry
run of the real cleaners that must leave the database exactly as it found it."""
import datetime
import glob
import os

import pandas
import pytest

from data_scraping import compare, orchestrator, registry
from data_scraping import storage as storage_mod
from data_viz import generate_visuals as gv
from data_viz.database import db
from data_viz.database.models import DataPoints, DataSources, ScrapeRun, VisualQuery
from tests import scrape_fixtures as fx
from tests.factories import make_data_source, make_datapoint, make_visual

D = datetime.date
TARGET = "fakeland"


def fake_cleaner(writer, province):
    """A cleaner in the shape of the real ones: reads its source file from the output directory,
    refreshes the source's metadata and the chart's options, emits one fact per row."""
    (path,) = glob.glob(os.path.join(gv.output_dir(), "*_fakeSource.csv"))
    visual = writer.visual(province, "deaths_by_year")
    visual.use_source({"name": "Fake Source", "about": "ABOUT FROM THE DRY RUN", "last_updated": "x", "data_until": "y"})
    visual.options({"title": "TITLE FROM THE DRY RUN"})
    for row in pandas.read_csv(path).to_dict("records"):
        if row["Region"] == "Ontario":
            visual.fact("Ontario", str(row["Year"]), row["Value"])


@pytest.fixture()
def env(db_session, tmp_path, monkeypatch):
    spec = fx.fake_spec()
    monkeypatch.setitem(registry.SOURCES, spec.key, spec)
    monkeypatch.setitem(gv.V1_DIRECT, TARGET, fake_cleaner)
    monkeypatch.setitem(gv.TARGET_SOURCES, TARGET, (spec.key,))
    store = storage_mod.LocalStorage(tmp_path / "bucket")
    # site_effect ends with db.session.rollback(); nest under a SAVEPOINT so that only undoes the dry
    # run, not the rows this test committed (same harness note as fake_env in the orchestrator tests).
    for conn in db.engines.values():
        conn.begin_nested()
    source = make_data_source(name="Fake Source", about="the real about")
    visual = make_visual(province=TARGET, name="deaths_by_year", data_source=source, metric="deaths",
                         geo_type="province", menu_name="Deaths by year", visual_options={"note": "kept"})
    for year, value in (("2019", 9.0), ("2023", 1.0), ("2024", 2.0)):
        make_datapoint(source, geo="Ontario", time_frame=year, data_value=value)

    def run_with(rows, **fields):
        path = fx.write_csv(tmp_path / f"{len(os.listdir(tmp_path))}.csv", rows)
        run = ScrapeRun(source_key=spec.key, trigger="manual", status="held", data_until=D(2025, 12, 31),
                        scraped_on=D(2026, 1, 5), **fields)
        db.session.add(run)
        db.session.flush()
        run.s3_key = storage_mod.object_key("scrapes", spec.key, run.id, run.scraped_on, run.data_until, "csv")
        store.put(path, run.s3_key)
        db.session.commit()
        return run

    db.session.commit()
    return type("Env", (), {"spec": spec, "store": store, "source": source, "visual": visual, "run_with": staticmethod(run_with)})


def candidate_rows():
    return [{"Region": "Ontario", "Year": "2023", "Value": 1.0},     # as it is on the site
            {"Region": "Ontario", "Year": "2024", "Value": 5.0},     # revised (2 -> 5)
            {"Region": "Ontario", "Year": "2025", "Value": 7.0},     # new
            {"Region": "Alberta", "Year": "2024", "Value": 3.0}]     # not this page's


def snapshot():
    points = sorted((p.geo, p.time_frame, p.data_value) for p in DataPoints.query.all())
    return points, VisualQuery.query.count(), DataSources.query.count()


def test_reports_revised_new_and_removed_values_by_chart(env):
    effect = compare.site_effect(env.spec, env.run_with(candidate_rows()), env.store, orchestrator.active_run)
    (page,) = effect["pages"]
    assert (page["label"], page["url"]) == ("Fakeland", None)        # not a switched-on province: no link
    assert (page["changed"], page["added"], page["removed"]) == (1, 1, 1)
    (chart,) = page["charts"]
    assert (chart["name"], chart["changed"], chart["added"]) == ("Deaths by year", 1, 1)
    assert chart["examples"] == [{"what": "Ontario · 2024", "old": "2", "new": "5", "difference": "+3 (+150.0%)"}]
    assert effect["removed_examples"] == [{"what": "Ontario · 2019", "old": "9", "new": ""}]
    assert effect["note"] is None


def test_the_dry_run_writes_nothing(env):
    before = snapshot()
    compare.site_effect(env.spec, env.run_with(candidate_rows()), env.store, orchestrator.active_run)
    db.session.expire_all()
    assert snapshot() == before
    assert db.session.get(DataSources, env.source.id).about == "the real about"
    assert env.visual.visual_options == {"note": "kept"}
    assert not db.session.new and not db.session.dirty


def test_a_version_with_the_same_facts_changes_no_page(env):
    same = [{"Region": "Ontario", "Year": year, "Value": value} for year, value in (("2019", 9.0), ("2023", 1.0), ("2024", 2.0))]
    effect = compare.site_effect(env.spec, env.run_with(same), env.store, orchestrator.active_run)
    assert effect["pages"] == [] and effect["unchanged"] == ["Fakeland"]


def test_every_chart_the_file_feeds_is_listed_changed_or_not(env):
    """What the first version of a source is reviewed by: the charts it would fill."""
    same = [{"Region": "Ontario", "Year": year, "Value": value} for year, value in (("2019", 9.0), ("2023", 1.0), ("2024", 2.0))]
    effect = compare.site_effect(env.spec, env.run_with(same), env.store, orchestrator.active_run)
    assert effect["pages"] == []                                     # nothing differs from the site ...
    assert effect["feeds"] == [{"label": "Fakeland", "url": None,    # ... and the chart it feeds is still named
                                "charts": [{"name": "Deaths by year", "values": 3}]}]


def test_a_source_no_chart_reads_says_so(env, monkeypatch):
    monkeypatch.delitem(gv.TARGET_SOURCES, TARGET)
    effect = compare.site_effect(env.spec, env.run_with(candidate_rows()), env.store, orchestrator.active_run)
    assert effect["pages"] == [] and "No chart reads this source yet" in effect["note"]


def test_the_das_workbook_has_no_chart_by_chart_comparison(env):
    das = fx.fake_spec(kind="das")
    effect = compare.site_effect(das, env.run_with(candidate_rows()), env.store, orchestrator.active_run)
    assert effect["pages"] == [] and "row by row" in effect["note"]


def test_another_source_the_cleaner_needs_having_no_live_version_is_explained(env, monkeypatch):
    monkeypatch.setitem(gv.TARGET_SOURCES, TARGET, (env.spec.key, "nationalPopulationData"))
    effect = compare.site_effect(env.spec, env.run_with(candidate_rows()), env.store, orchestrator.active_run)
    assert effect["pages"] == [] and "no active version of nationalPopulationData" in effect["note"]


def test_a_dry_run_can_never_commit(env):
    writer = compare._dry_run_writer()
    with pytest.raises(RuntimeError, match="never writes"):
        writer.finish()


def test_facts_in_a_geo_the_cleaner_retires_are_counted_as_removed(env, monkeypatch):
    """The cleaner stopped keying facts by a family of geos and now claims them only to delete them
    (drug checking's old "Province||Site" facts). It emits nothing there, so no fact names the page;
    publishing still deletes them, and Compare must say so."""
    def cleaner(writer, province):
        fake_cleaner(writer, province)
        writer.visual(province, "deaths_by_year").retire_geos_like("%||%")
    monkeypatch.setitem(gv.V1_DIRECT, TARGET, cleaner)
    for site in ("Ontario||Site A", "Ontario||Site B"):
        make_datapoint(env.source, geo=site, time_frame="2024", data_value=4.0)
    db.session.commit()
    rows = [row for row in candidate_rows() if row["Year"] != "2025"] + [{"Region": "Ontario", "Year": "2019", "Value": 9.0}]
    effect = compare.site_effect(env.spec, env.run_with(rows), env.store, orchestrator.active_run)
    (page,) = effect["pages"]
    assert page["removed"] == 2
    assert sorted(example["what"] for example in effect["removed_examples"]) == ["Ontario||Site A · 2024", "Ontario||Site B · 2024"]
