"""Ottawa's municipal report end to end against a real database: the cleaner writes DataPoints
from the three scraped files, and data_viz.municipal turns them into the page's payload."""
import datetime
import json
from types import SimpleNamespace

import pytest

from data_scraping import orchestrator, registry
from data_scraping import storage as storage_mod
from data_viz import generate_visuals as gv
from data_viz import municipal
from data_viz.database.models import DataPoints, DataSources, Visuals, db
from tests.factories import (add_membership, grant_data_source, grant_visual, make_das_drug, make_das_sample,
                             make_data_source, make_group, make_user, make_visual)
from tests.ottawa_files import OPEN_DATA, PARAMEDIC, WEEKLY, write_ottawa_files

CITY = municipal.OTTAWA_CITY


def report_row(visibility="public"):
    """The report's one access row, as define-visuals creates it from onOttawa.json."""
    return make_visual(province="ottawa", name="municipal_report", visibility=visibility, metric=None,
                       vis_type="municipal_report", data_shape="municipal_report", level="1")


def das_gate(visibility="public"):
    return make_visual(province="canada-das", name="das_explorer", visibility=visibility,
                       vis_type="das_table", data_shape="das_table", metric=None)


def build(folder):
    with gv.use_output_dir(str(folder)):
        gv.export_data_to_db(only=["ottawa"], strict=True)


def facts(metric, geo_type=municipal.CITY_GEO_TYPE, grain=None, data_type="counts"):
    query = DataPoints.query.filter_by(data_metric=metric, geo_type=geo_type, data_type=data_type)
    if grain:
        query = query.filter_by(time_frame_type=grain)
    return {(p.geo, p.time_frame): (p.data_value_text if p.data_value_text is not None else p.data_value)
            for p in query}


@pytest.fixture()
def built(db_session, tmp_path):
    """The report row plus the facts of all three files."""
    row = report_row()
    build(write_ottawa_files(tmp_path))
    return row


class TestTheCleaner:
    def test_weekly_counts_are_week_facts_keyed_by_their_monday(self, built):
        assert facts("suspected_overdose_ed_visits", grain="week") == {
            ("Ottawa", "2026-11-02"): 60, ("Ottawa", "2026-11-09"): 58, ("Ottawa", "2026-11-16"): 61}
        assert facts("suspected_overdose_deaths", grain="week") == {
            ("Ottawa", "2026-11-02"): 5, ("Ottawa", "2026-11-09"): 8}

    def test_monthly_and_quarterly_confirmed_counts(self, built):
        assert facts("confirmed_opioid_ed_visits", grain="month") == {
            ("Ottawa", "2026-02"): 40, ("Ottawa", "2026-03"): 45}
        assert facts("confirmed_opioid_deaths", grain="quarter") == {
            ("Ottawa", "2025-Q4"): 12, ("Ottawa", "2026-Q1"): 16}

    def test_a_neighbourhood_table_is_one_window_keyed_by_ons_id(self, built):
        hood = municipal.NEIGHBOURHOOD_GEO_TYPE
        assert facts("confirmed_overdose_ed_visits", hood) == {
            ("3001", "2021/2025"): gv.SUPPRESSED,      # a blank count is one the source holds back
            ("3002", "2021/2025"): 42, ("3003", "2021/2025"): 7}
        assert facts("confirmed_overdose_ed_visits", hood, data_type="rates") == {
            ("3001", "2021/2025"): gv.SUPPRESSED, ("3002", "2021/2025"): 59.2}   # 3003: no rate published
        assert facts("confirmed_opioid_deaths", hood) == {("3001", "2020/2024"): 0.2, ("3002", "2020/2024"): 2}
        assert facts("paramedic_overdose_calls", hood) == {
            ("3001", "2025-11/2026-10"): gv.SUPPRESSED, ("3002", "2025-11/2026-10"): 16}

    def test_needles_are_summed_by_month_and_by_neighbourhood(self, built):
        assert facts("needles_recovered", grain="month") == {("Ottawa", "2026-05"): 18, ("Ottawa", "2026-06"): 20}
        assert facts("glass_pipes_recovered", grain="month") == {("Ottawa", "2026-05"): 3, ("Ottawa", "2026-06"): 4}
        # Two pick-up places in one neighbourhood add up; a zero writes nothing; an unlocated
        # pick-up counts for the city only.
        assert facts("needles_recovered", municipal.NEIGHBOURHOOD_GEO_TYPE) == {
            ("3001", "2026-05"): 15, ("3002", "2026-06"): 20}

    def test_drop_box_weights_are_summed_by_month_in_kilograms(self, built):
        assert facts("needle_drop_box_weight", data_type=municipal.KILOGRAMS) == {
            ("Ottawa", "2026-05"): 150.75, ("Ottawa", "2026-06"): 360.2}

    def test_paramedic_calls_sit_under_their_own_data_source(self, built):
        paramedic = DataSources.query.filter_by(name=municipal.PARAMEDIC_SOURCE).one()
        oph = DataSources.query.filter_by(name=municipal.OPH_SOURCE).one()
        owners = {p.data_source_id for p in DataPoints.query.filter_by(data_metric="paramedic_overdose_calls")}
        assert owners == {paramedic.id}
        assert facts("paramedic_overdose_calls", grain="week") == {
            ("Ottawa", "2026-11-09"): 110, ("Ottawa", "2026-11-16"): 119}
        assert oph.last_updated_str == "November 23, 2026" and paramedic.last_updated_str == "November 21, 2026"

    def test_each_files_dates_are_kept_on_the_report_row(self, built):
        assert built.visual_options["files"] == {
            "onOttawaPublicHealth": {"scraped": "2026-11-23", "until": "2026-11-16"},
            "onOttawaOpenData": {"scraped": "2026-11-22", "until": "2026-07-01"},
            "onOttawaParamedic": {"scraped": "2026-11-21", "until": "2026-11-17"}}

    def test_a_rebuild_replaces_the_facts_instead_of_adding_to_them(self, built, tmp_path):
        before = DataPoints.query.count()
        build(tmp_path)
        assert DataPoints.query.count() == before

    def test_one_file_alone_can_be_built(self, db_session, tmp_path):
        row = report_row()
        build(write_ottawa_files(tmp_path, open_data=False, paramedic=False))
        assert len(facts("suspected_overdose_ed_visits")) == 3
        assert DataSources.query.filter_by(name=municipal.PARAMEDIC_SOURCE).first() is None
        assert set(row.visual_options["files"]) == {"onOttawaPublicHealth"}

    def test_without_the_report_row_the_build_fails_and_says_what_to_run(self, db_session, tmp_path):
        # A publish must not finish as "Published" with nothing written.
        with pytest.raises(LookupError, match="flask define-visuals"):
            build(write_ottawa_files(tmp_path))
        assert DataPoints.query.count() == 0

    def test_no_file_at_all_fails_a_strict_build(self, db_session, tmp_path):
        report_row()
        with pytest.raises(FileNotFoundError, match="onOttawaPublicHealth"):
            build(tmp_path)

    def test_two_windows_in_one_neighbourhood_table_are_refused(self, db_session, tmp_path, monkeypatch):
        import tests.ottawa_files as files
        rows = [dict(row) for row in files.OPEN_DATA_SHEETS["ed_visits_by_neighbourhood"]]
        rows[0]["years"] = "2020-2024"
        monkeypatch.setitem(files.OPEN_DATA_SHEETS, "ed_visits_by_neighbourhood", rows)
        report_row()
        with pytest.raises(ValueError, match="expected one period"):
            build(write_ottawa_files(tmp_path))
        assert DataPoints.query.count() == 0   # nothing of a refused build is kept


class TestParamedicNeighbourhoodWindows:
    """The paramedic scraper keeps every rolling window the dashboard has shown (each pull adds the
    window of that day), so the file holds several. Every one is stored; the report draws the
    newest and sends nothing of the others."""

    def _with_an_earlier_window(self, monkeypatch, newest=("2025-10", "2026-11")):
        """The file as a second pull leaves it: the first pull's window plus a newer one whose
        start is EARLIER, as the dashboard's own title had it on 2026-12-21."""
        import tests.ottawa_files as files
        earlier = [dict(row) for row in files.PARAMEDIC_SHEETS["neighbourhoods"]]
        newer = [dict(row, period_start=newest[0], period_end=newest[1]) for row in earlier]
        newer[1].update(calls=21, rate_per_100k=250.0)
        monkeypatch.setitem(files.PARAMEDIC_SHEETS, "neighbourhoods", earlier + newer)

    def test_every_window_in_the_file_is_stored(self, db_session, tmp_path, monkeypatch):
        self._with_an_earlier_window(monkeypatch)
        report_row()
        build(write_ottawa_files(tmp_path))
        assert facts("paramedic_overdose_calls", municipal.NEIGHBOURHOOD_GEO_TYPE) == {
            ("3001", "2025-11/2026-10"): gv.SUPPRESSED, ("3002", "2025-11/2026-10"): 16,
            ("3001", "2025-10/2026-11"): gv.SUPPRESSED, ("3002", "2025-10/2026-11"): 21}
        assert facts("paramedic_overdose_calls", municipal.NEIGHBOURHOOD_GEO_TYPE, data_type="rates") == {
            ("3001", "2025-11/2026-10"): gv.SUPPRESSED, ("3002", "2025-11/2026-10"): 203.5,
            ("3001", "2025-10/2026-11"): gv.SUPPRESSED, ("3002", "2025-10/2026-11"): 250}

    def test_the_report_draws_the_newest_window(self, db_session, tmp_path, monkeypatch):
        self._with_an_earlier_window(monkeypatch)
        report_row()
        build(write_ottawa_files(tmp_path))
        report = municipal.build_report(CITY, make_user())
        layer = {l["key"]: l for l in report["layers"]}["paramedic"]
        assert layer["values"] == {"3001": [None, None], "3002": [250, 21]}
        # The earlier window is held for later use: nothing of it reaches the page.
        assert "203.5" not in json.dumps(report) and "2025-11" not in json.dumps(layer)

    def test_a_neighbourhood_left_from_an_older_window_does_not_bring_that_window_back(self, built):
        """A neighbourhood the newer pull no longer lists keeps its old fact (a rebuild replaces
        only the places it writes). The layer must still read the window that ends last, although
        the older one sorts after it as text."""
        paramedic = DataSources.query.filter_by(name=municipal.PARAMEDIC_SOURCE).one()
        DataPoints.query.filter_by(data_source_id=paramedic.id, geo_type=municipal.NEIGHBOURHOOD_GEO_TYPE).update(
            {"time_frame": "2025-10/2026-11"})
        db.session.add(DataPoints(data_source_id=paramedic.id, geo_type=municipal.NEIGHBOURHOOD_GEO_TYPE, geo="3099",
                                  time_frame_type="window", time_frame="2025-11/2026-10",
                                  data_metric="paramedic_overdose_calls", data_type="counts", data_value=9))
        db.session.flush()
        layer = {l["key"]: l for l in municipal.build_report(CITY, make_user())["layers"]}["paramedic"]
        assert set(layer["values"]) == {"3001", "3002"}


class TestThePayload:
    def test_ready_with_every_series_the_page_draws(self, built):
        report = municipal.build_report(CITY, make_user())
        assert report["ready"] is True and report["city"] == "ottawa" and report["name"] == "Ottawa"
        assert set(report["series"]) == set(CITY.series)
        assert report["series"]["ed_weekly"] == [["2026-11-02", 60], ["2026-11-09", 58], ["2026-11-16", 61]]
        assert report["series"]["confirmed_deaths_quarterly"] == [["2025-Q4", 12], ["2026-Q1", 16]]
        assert report["series"]["dropbox_monthly"] == [["2026-05", 150.75], ["2026-06", 360.2]]

    def test_last_checked_is_each_files_own_pull_date(self, built):
        sources = municipal.build_report(CITY, make_user())["sources"]
        assert {key: source["checked"] for key, source in sources.items()} == {
            "deaths_weekly": "2026-11-23", "ed_weekly": "2026-11-23", "paramedic": "2026-11-21",
            "confirmed_deaths": "2026-11-22", "confirmed_ed": "2026-11-22", "ed_hood": "2026-11-22",
            "deaths_hood": "2026-11-22", "needles": "2026-11-22", "dropbox": "2026-11-22"}
        assert sources["needles"]["who"] == CITY.sources["needles"].who and sources["needles"]["url"]

    def test_neighbourhood_layers_carry_one_value_per_way_of_reading_them(self, built):
        layers = {layer["key"]: layer for layer in municipal.build_report(CITY, make_user())["layers"]}
        assert list(layers) == ["paramedic", "ed", "deaths", "needles"]
        ed = layers["ed"]
        assert ed["period"] == "2021 to 2025"
        assert [b["key"] for b in ed["bases"]] == ["rate", "count"]
        assert ed["bases"][1]["unit"] == "visits over the 5 years"
        # [rate, count]: held back, published, and a count whose rate is not published
        assert ed["values"] == {"3001": [None, None], "3002": [59.2, 42], "3003": [None, 7]}
        assert layers["deaths"]["values"] == {"3001": [0.2], "3002": [2]}
        # A rolling window is named for what it is: the dashboard's own title has had its months wrong.
        assert layers["paramedic"]["period"] == "latest 12 months"
        assert layers["paramedic"]["values"] == {"3001": [None, None], "3002": [203.5, 16]}

    def test_the_monthly_layer_ships_as_months_of_neighbourhood_counts(self, built):
        report = municipal.build_report(CITY, make_user())
        needles = [layer for layer in report["layers"] if layer["key"] == "needles"][0]
        assert needles["timed"] is True and needles["values"] == {} and needles["period"] is None
        assert "periods" not in needles and "floor" not in needles     # the page adds the months up
        assert report["hood_months"] == {"needles": {"2026-05": [[3001, 15]], "2026-06": [[3002, 20]]}}
        assert report["breakdowns"] == []

    def test_the_page_is_described_with_the_figures(self, built):
        report = municipal.build_report(CITY, make_user())
        assert [tab["key"] for tab in report["tabs"]] == ["surveillance", "harms", "interventions"]
        assert report["lead"] == ["deaths", "ed", "paramedic", "needles"] and report["range_measure"] == "ed"
        assert set(report["measures"]) == {m.key for m in CITY.measures} - {"das"}
        assert report["measures"]["ed"]["series"] == "ed_weekly"
        assert all(layer["domain"] in ("harm", "int") for layer in report["layers"])

    def test_not_ready_names_the_sources_still_missing(self, db_session, tmp_path):
        report_row()
        build(write_ottawa_files(tmp_path, paramedic=False))
        report = municipal.build_report(CITY, make_user())
        assert report == {"city": "ottawa", "name": "Ottawa", "ready": False,
                          "waiting": [registry.SOURCES["onOttawaParamedic"].label]}

    def test_not_ready_before_anything_is_built(self, db_session):
        report_row()
        report = municipal.build_report(CITY, make_user())
        assert report["ready"] is False
        assert report["waiting"] == sorted(registry.SOURCES[key].label for key in CITY.files)

    def test_a_source_under_an_agreement_the_viewer_is_outside_of_is_left_out(self, built):
        oph = DataSources.query.filter_by(name=municipal.OPH_SOURCE).one()
        oph.restricted = True
        holders = make_group()
        grant_data_source(holders, oph)
        db.session.flush()
        outsider, member = make_user(site_admin=True), make_user()
        add_membership(member, holders)
        # The whole report is withheld, and nothing in the answer says which source or why.
        assert municipal.build_report(CITY, outsider) == {"city": "ottawa", "name": "Ottawa", "ready": False,
                                                          "waiting": []}
        assert municipal.build_report(CITY, member)["ready"] is True

    def test_a_part_with_no_facts_is_named_in_the_log_not_on_the_page(self, built, caplog):
        # Every file is published, yet a metric the page draws has no facts (the cleaner stopped
        # writing it): the page can only say "not ready", so the log says which part.
        DataPoints.query.filter_by(data_metric="needles_recovered").delete()
        db.session.flush()
        with caplog.at_level("WARNING", logger="data_viz.municipal"):
            report = municipal.build_report(CITY, make_user())
        assert report == {"city": "ottawa", "name": "Ottawa", "ready": False, "waiting": []}
        assert "no facts for series needles_monthly, layer needles" in caplog.text

    def test_a_withheld_report_is_not_logged_as_a_fault(self, built, caplog):
        oph = DataSources.query.filter_by(name=municipal.OPH_SOURCE).one()
        oph.restricted = True
        grant_data_source(make_group(), oph)
        db.session.flush()
        with caplog.at_level("WARNING", logger="data_viz.municipal"):
            assert municipal.build_report(CITY, make_user(site_admin=True))["ready"] is False
        assert caplog.text == ""


class TestTheSeizedDrugPart:
    @pytest.fixture()
    def exhibits(self, built):
        cocaine = make_das_drug(code="COC", display_name="Cocaine")
        fentanyl = make_das_drug(code="FENT", display_name="Fentanyl")
        unnamed = make_das_drug(code="PFLFENT")   # a code the DAS list gives no name for
        day = datetime.date
        # (received, returned, drugs). Coverage ends with the newest return, 2026-07-29: the last
        # received month that has had time to come back is May 2026 (two months of lag).
        for number, (received, returned, drugs) in enumerate([
                (day(2026, 3, 3), day(2026, 4, 2), [cocaine]),
                (day(2026, 5, 4), day(2026, 6, 1), [cocaine, fentanyl]),
                (day(2026, 5, 20), day(2026, 6, 25), [unnamed]),
                (day(2026, 6, 15), day(2026, 7, 29), [cocaine]),          # still filling in
        ]):
            make_das_sample(sample_number=f"OTT-{number}", city="Ottawa", province="ON", drugs=drugs,
                            date_received=received, date_returned=returned)
        make_das_sample(sample_number="TOR-1", city="Toronto", province="ON", drugs=[fentanyl],
                        date_received=day(2026, 5, 5), date_returned=day(2026, 6, 5))
        make_das_sample(sample_number="OTT-KS", city="Ottawa", province="KS", drugs=[fentanyl],
                        date_received=day(2026, 5, 5), date_returned=day(2026, 6, 5))
        db.session.flush()

    def test_shown_only_to_someone_who_may_open_the_das_explorer(self, exhibits):
        das_gate(visibility="private")
        viewer, admin = make_user(), make_user(site_admin=True)
        without = municipal.build_report(CITY, viewer)
        assert without["ready"] is True and without["das"] is None
        assert "das_monthly" not in without["series"] and "das" not in without["sources"]
        assert "das" not in without["measures"] and "das" not in without["lead"]
        assert not any(item.get("measure") == "das" for tab in without["tabs"] for section in tab["sections"]
                       for item in section["items"])
        told = municipal.build_report(CITY, admin)
        assert told["das"] is not None and "das" in told["measures"] and "das" in told["sources"]
        assert told["lead"] == list(CITY.lead)

    def test_months_run_to_the_last_complete_one_with_gaps_as_zero(self, exhibits):
        das_gate()
        report = municipal.build_report(CITY, make_user())
        # Ottawa, Ontario only; April had no exhibits; June is still filling in and is left out.
        assert report["series"]["das_monthly"] == [["2026-03", 1], ["2026-04", 0], ["2026-05", 2]]
        assert report["das"]["window"] == ["2026-03-01", "2026-05-31"]
        assert report["das"]["samples"] == 3

    def test_the_most_identified_substances_count_exhibits_and_name_unnamed_codes(self, exhibits):
        das_gate()
        top = municipal.build_report(CITY, make_user())["das"]["top"]
        assert top == [["Cocaine", 2], ["Fentanyl", 1], ["para-Fluorofentanyl", 1]]

    def test_a_city_with_no_exhibits_has_no_seized_drug_part(self, built):
        das_gate()
        report = municipal.build_report(CITY, make_user())
        assert report["ready"] is True and report["das"] is None


class TestAccess:
    def test_the_report_row_decides_who_may_open_it(self, db_session):
        row = report_row(visibility="group")
        group = make_group()
        grant_visual(group, row)
        member, stranger = make_user(), make_user()
        add_membership(member, group)
        assert municipal.report_access_allowed(member, CITY)
        assert not municipal.report_access_allowed(stranger, CITY)
        assert municipal.open_cities(member) == [CITY] and municipal.open_cities(stranger) == []

    def test_no_row_no_report(self, db_session):
        assert municipal.open_cities(make_user(site_admin=True)) == []

    def test_the_city_scope_reaches_the_menu_gate(self, db_session):
        from data_viz.visual_query import accessible_provinces
        report_row()
        assert "ottawa" in accessible_provinces(make_user())


class TestRebuildWithOneSourcePublished:
    """Publishing the first Ottawa source must not wait for the other two to have a version."""

    @pytest.fixture()
    def stored(self, db_session, tmp_path):
        folder = tmp_path / "made"
        folder.mkdir()
        write_ottawa_files(folder, open_data=False, paramedic=False)
        store = storage_mod.LocalStorage(tmp_path / "bucket")
        key = f"scrapes/onOttawaPublicHealth/7_{WEEKLY}"
        store.put(f"{folder}/{WEEKLY}", key)
        return SimpleNamespace(store=store, run=SimpleNamespace(id=7, s3_key=key))

    def test_the_real_rebuild_writes_the_one_files_facts(self, stored):
        report_row()
        orchestrator._rebuild_v1(registry.SOURCES["onOttawaPublicHealth"], stored.run, stored.store)
        assert len(facts("suspected_overdose_ed_visits")) == 3
        assert municipal.build_report(CITY, make_user())["ready"] is False

    def test_compare_puts_only_the_files_that_exist_in_its_work_folder(self, stored, tmp_path):
        import os
        from data_scraping import compare
        work = tmp_path / "work"
        work.mkdir()
        targets = compare.materialize_for(registry.SOURCES["onOttawaPublicHealth"], stored.run, stored.store,
                                          str(work), orchestrator.active_run)
        assert targets == ["ottawa"] and os.listdir(work) == [WEEKLY]

    def test_file_names_in_these_tests_match_the_registry_keys(self):
        assert "_onOttawaPublicHealth." in WEEKLY and "_onOttawaOpenData." in OPEN_DATA
        assert "_onOttawaParamedic." in PARAMEDIC


class TestCompareBeforePublishing:
    """Data Updates > Compare runs the same cleaner without writing: for an Ottawa file it must
    name the report's page and say WHICH measure a changed value belongs to (one entry draws
    them all, so the chart's name does not)."""

    @pytest.fixture()
    def held_run(self, db_session, tmp_path):
        import pandas
        from data_scraping import compare
        from data_viz.database.models import ScrapeRun
        # site_effect ends with db.session.rollback(): nest under a SAVEPOINT so that only undoes
        # the dry run (the same harness note as fake_env in the orchestrator tests).
        for conn in db.engines.values():
            conn.begin_nested()
        report_row()
        made = tmp_path / "live"
        made.mkdir()
        build(write_ottawa_files(made, open_data=False, paramedic=False))
        db.session.commit()

        revised = pandas.read_csv(made / WEEKLY, dtype=str)
        revised.loc[(revised.week_start == "2026-11-09") & (revised.measure == "deaths"), "count"] = "9"
        revised.to_csv(made / WEEKLY, index=False)
        day = datetime.date
        run = ScrapeRun(source_key="onOttawaPublicHealth", trigger="manual", status="held",
                        data_until=day(2026, 11, 16), scraped_on=day(2026, 11, 23))
        db.session.add(run)
        db.session.flush()
        store = storage_mod.LocalStorage(tmp_path / "bucket")
        run.s3_key = storage_mod.object_key("scrapes", run.source_key, run.id, run.scraped_on, run.data_until, "csv")
        store.put(str(made / WEEKLY), run.s3_key)
        db.session.commit()
        return compare.site_effect(registry.SOURCES["onOttawaPublicHealth"], run, store, orchestrator.active_run)

    def test_the_change_is_reported_on_the_reports_page(self, held_run):
        (page,) = held_run["pages"]
        assert (page["label"], page["url"]) == ("Ottawa municipal report", "/v1/municipal/ottawa")
        assert (page["changed"], page["added"], page["removed"]) == (1, 0, 0)

    def test_the_example_says_which_measure_changed(self, held_run):
        (chart,) = held_run["pages"][0]["charts"]
        assert chart["examples"] == [{"what": "Ottawa · 2026-11-09 · suspected overdose deaths",
                                      "old": "8", "new": "9", "difference": "+1 (+12.5%)"}]

    def test_nothing_was_written(self, held_run):
        db.session.expire_all()
        assert facts("suspected_overdose_deaths")[("Ottawa", "2026-11-09")] == 8
