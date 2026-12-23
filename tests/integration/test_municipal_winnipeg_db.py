"""Winnipeg's municipal report: data_viz.municipal_cleaners counts PATIENTS from the paramedic
row tables and reads Manitoba Health's quarterly figures, and data_viz.municipal adds the
neighbourhood counts and the age-and-gender tables up per period before anything is sent."""
import pytest

from data_scraping import registry
from data_viz import generate_visuals as gv
from data_viz import municipal
from data_viz.database.models import DataPoints, DataSources
from data_viz.municipal_spec import (AGE_DIMENSION, GENDER_DIMENSION, HEALTH_REGION_GEO_TYPE, MANITOBA_HEALTH_SOURCE,
                                     PROVINCE_GEO_TYPE, WFPS_SOURCE, WINNIPEG_NEIGHBOURHOOD_GEO_TYPE)
from tests.factories import make_user, make_visual
from tests.winnipeg_files import PARAMEDIC, REPORT, REPORT_ROWS, write_winnipeg_files

CITY = municipal.WINNIPEG_CITY
OPIOIDS, METH, NALOXONE = "paramedic_patients_opioids", "paramedic_patients_crystal_meth", "paramedic_naloxone_patients"


def report_row(visibility="public"):
    return make_visual(province="winnipeg", name="municipal_report", visibility=visibility, metric=None,
                       vis_type="municipal_report", data_shape="municipal_report", level="1")


def build(folder):
    with gv.use_output_dir(str(folder)):
        gv.export_data_to_db(only=["winnipeg"], strict=True)


def counts(metric, geo_type="city", grain="month", split=False):
    """{period (and geo for a neighbourhood, or age and gender for a split): value}, zeros left out."""
    query = DataPoints.query.filter_by(data_metric=metric, geo_type=geo_type, time_frame_type=grain)
    query = query.filter(DataPoints.dimension_type.isnot(None) if split else DataPoints.dimension_type.is_(None))
    found = {}
    for p in query:
        key = (p.time_frame, p.dimension_value, p.dimension2_value) if split else (
            p.time_frame if geo_type in ("city", PROVINCE_GEO_TYPE, HEALTH_REGION_GEO_TYPE) else (p.geo, p.time_frame))
        if p.data_value:
            found[key] = p.data_value
    return found


@pytest.fixture()
def built(db_session, tmp_path):
    row = report_row()
    build(write_winnipeg_files(tmp_path))
    return row


class TestTheCleaner:
    def test_patients_are_counted_once_whatever_the_number_of_rows(self, built):
        # January: six patients, one of them on two rows of the source and at an incident with
        # two patients.
        assert counts(OPIOIDS) == {"2025-12": 1, "2026-01": 6, "2026-02": 3}

    def test_a_patient_with_two_substances_is_counted_under_each(self, built):
        assert counts(METH) == {"2026-01": 1}
        assert counts("paramedic_patients_alcohol") == {"2026-02": 1}
        assert counts("paramedic_patients_cocaine") == {"2026-02": 1}
        assert counts("paramedic_patients_cannabis") == {"2026-02": 1}

    def test_only_whole_months_and_weeks_are_written_and_an_empty_one_is_a_zero(self, built):
        months = DataPoints.query.filter_by(data_metric=OPIOIDS, geo_type="city", time_frame_type="month").filter(
            DataPoints.dimension_type.is_(None))
        by_month = {p.time_frame: p.data_value for p in months}
        assert min(by_month) == "2023-01" and max(by_month) == "2026-02"     # the file ends March 15
        assert len(by_month) == 38 and by_month["2024-06"] == 0
        weeks = counts(OPIOIDS, grain="week")
        assert weeks == {"2025-12-08": 1, "2026-01-05": 6, "2026-02-09": 3, "2026-03-09": 1}   # Mar 9 to 15 is whole
        every = DataPoints.query.filter_by(data_metric=OPIOIDS, geo_type="city", time_frame_type="week").count()
        assert every == 167                                                   # Jan 2, 2023 to Mar 9, 2026

    def test_naloxone_counts_patients_not_doses(self, built):
        assert counts(NALOXONE) == {"2026-01": 5, "2026-02": 1}

    def test_neighbourhoods_are_keyed_by_the_maps_own_id(self, built):
        assert counts(OPIOIDS, WINNIPEG_NEIGHBOURHOOD_GEO_TYPE) == {
            ("spence", "2025-12"): 1, ("spence", "2026-01"): 6, ("west-broadway", "2026-02"): 2}   # one unplaced

    def test_age_and_gender_ride_the_two_dimensions(self, built):
        split = counts(OPIOIDS, split=True)
        assert split[("2026-01", "25 to 29", "Male")] == 3 and split[("2026-01", "30 to 34", "Female")] == 2
        assert split[("2026-02", "Unknown", "Male")] == 1 and split[("2025-12", "25 to 29", "Unknown")] == 1
        assert sum(split.values()) == 10
        one = DataPoints.query.filter_by(data_metric=OPIOIDS, dimension_value="30 to 34").first()
        assert (one.dimension_type, one.dimension2_type) == (AGE_DIMENSION, GENDER_DIMENSION)

    def test_the_provincial_figures_keep_their_own_geography(self, built):
        assert counts("take_home_naloxone_kits", HEALTH_REGION_GEO_TYPE, "quarter") == {"2026-Q2": 30100, "2026-Q3": 34258}
        assert counts("substance_related_deaths", PROVINCE_GEO_TYPE, "quarter") == {"2025-Q4": 110, "2026-Q1": 99}
        assert counts("overdose_ed_visits", PROVINCE_GEO_TYPE, "quarter") == {"2026-Q2": 1400, "2026-Q3": 1467}
        geos = {p.geo for p in DataPoints.query.filter(DataPoints.geo_type.in_((HEALTH_REGION_GEO_TYPE, PROVINCE_GEO_TYPE)))}
        assert geos == {"Winnipeg", "Manitoba"}
        assert DataPoints.query.filter_by(data_metric="hospitalizations").count() == 0   # collected, not read

    def test_each_publisher_is_its_own_data_source(self, built):
        wfps = DataSources.query.filter_by(name=WFPS_SOURCE).one()
        province = DataSources.query.filter_by(name=MANITOBA_HEALTH_SOURCE).one()
        assert {p.data_source_id for p in DataPoints.query.filter_by(data_metric=OPIOIDS)} == {wfps.id}
        assert {p.data_source_id for p in DataPoints.query.filter_by(data_metric="overdose_ed_visits")} == {province.id}
        assert built.visual_options["files"] == {
            "mbWinnipegOpenData": {"scraped": "2026-03-16", "until": "2026-03-15"},
            "mbHarmsReport": {"scraped": "2026-10-14", "until": "2026-09-30"}}

    def test_a_neighbourhood_the_map_lacks_is_reported_and_stays_in_the_citys_count(self, db_session, tmp_path,
                                                                                     monkeypatch, capsys):
        import tests.winnipeg_files as files
        rows = [dict(row) for row in files.SUBSTANCE_ROWS]
        rows[7]["neighbourhood"] = "Nowhere Park"
        monkeypatch.setattr(files, "SUBSTANCE_ROWS", rows)
        report_row()
        build(write_winnipeg_files(tmp_path))
        assert "the map does not have: Nowhere Park" in capsys.readouterr().out
        assert counts(OPIOIDS)["2026-02"] == 3

    def test_a_report_file_without_a_figure_the_page_draws_is_refused(self, db_session, tmp_path):
        report_row()
        rows = [row for row in REPORT_ROWS if row[:2] != ("take_home_naloxone_kits", "Winnipeg")]
        with pytest.raises(ValueError, match="take_home_naloxone_kits / Winnipeg"):
            build(write_winnipeg_files(tmp_path, report_rows=rows))
        assert DataPoints.query.count() == 0

    def test_one_file_alone_can_be_built(self, db_session, tmp_path):
        row = report_row()
        build(write_winnipeg_files(tmp_path, paramedic=False))
        assert set(row.visual_options["files"]) == {"mbHarmsReport"}
        report = municipal.build_report(CITY, make_user())
        assert report == {"city": "winnipeg", "name": "Winnipeg", "ready": False,
                          "waiting": [registry.SOURCES["mbWinnipegOpenData"].label]}

    def test_file_names_in_these_tests_match_the_registry_keys(self):
        assert "_mbWinnipegOpenData." in PARAMEDIC and "_mbHarmsReport." in REPORT


class TestThePayload:
    @pytest.fixture()
    def report(self, built):
        return municipal.build_report(CITY, make_user())

    def test_ready_with_every_series_the_page_draws(self, report):
        assert report["ready"] is True and report["name"] == "Winnipeg"
        assert set(report["series"]) == set(CITY.series)
        assert report["series"]["opioids_weekly"][-1] == ["2026-03-09", 1]
        assert report["series"]["meth_monthly"][-2:] == [["2026-01", 1], ["2026-02", 0]]
        assert report["series"]["kits_quarterly"] == [["2026-Q2", 30100], ["2026-Q3", 34258]]
        assert report["series"]["mb_deaths_quarterly"] == [["2025-Q4", 110], ["2026-Q1", 99]]

    def test_a_split_fact_is_never_added_into_a_citys_series(self, report):
        # The age and gender facts share the metric, geo and month of the city's count.
        assert dict(report["series"]["cocaine_monthly"])["2026-02"] == 1

    def test_each_source_says_when_its_file_was_last_checked(self, report):
        assert {key: source["checked"] for key, source in report["sources"].items()} == {
            "wfps_substance": "2026-03-16", "wfps_naloxone": "2026-03-16", "mb_report": "2026-10-14"}

    def test_neighbourhood_counts_are_added_up_here_with_small_ones_withheld(self, report):
        layers = {layer["key"]: layer for layer in report["layers"]}
        assert list(layers) == ["opioids", "naloxone", "meth", "alcohol"] and report["hood_months"] == {}
        opioids = layers["opioids"]
        assert opioids["floor"] == 5 and opioids["timed"] is True and opioids["values"] == {}
        periods = {p["key"]: p for p in opioids["periods"]}
        assert list(periods) == ["last12", "2026", "2025", "2024", "2023"]
        assert (periods["last12"]["label"], periods["last12"]["option"]) == ("Mar 2025 to Feb 2026", "Latest 12 months")
        assert (periods["2026"]["label"], periods["2026"]["option"]) == ("Jan 2026 to Feb 2026", "2026 so far")
        # Spence: 1 + 6; West Broadway: 2, under the floor. A place with none is not listed.
        assert periods["last12"]["values"] == {"spence": [7], "west-broadway": [None]}
        assert periods["2026"]["values"] == {"spence": [6], "west-broadway": [None]}
        assert periods["2025"]["values"] == {"spence": [None]} and periods["2024"]["values"] == {}
        assert layers["naloxone"]["periods"][0]["values"] == {"spence": [5], "west-broadway": [None]}

    def test_no_count_under_the_floor_leaves_the_server(self, report):
        for layer in report["layers"]:
            for period in layer["periods"]:
                assert all(value is None or value >= layer["floor"] for [value] in period["values"].values())

    def test_age_groups_and_genders_for_each_period(self, report):
        tables = {table["key"]: table for table in report["breakdowns"]}
        assert list(tables) == [spec.key for spec in CITY.breakdowns]
        opioids = tables["opioids"]
        assert opioids["cols"] == ["Female", "Male"] and opioids["rows"][0] == "Under 15" and len(opioids["rows"]) == 12
        latest = opioids["periods"][0]
        by_age = dict(zip(opioids["rows"], latest["cells"]))
        assert by_age["Under 15"] == [0, 1]            # the source's "10 to 14" band
        assert by_age["25 to 29"] == [1, 3] and by_age["30 to 34"] == [2, 0]
        assert by_age["65 and over"] == [1, 0]         # "70 to 74"
        assert latest["unknown"] == 2                  # one with no age, one with no gender
        assert sum(map(sum, latest["cells"])) + latest["unknown"] == 10
        assert [p["key"] for p in opioids["periods"]] == ["last12", "2026", "2025", "2024", "2023"]
        assert tables["naloxone"]["periods"][1]["cells"][3] == [1, 3]     # 2026, aged 25 to 29

    def test_the_page_is_described_with_the_figures(self, report):
        assert [tab["key"] for tab in report["tabs"]] == [tab.key for tab in CITY.tabs]
        assert report["lead"] == ["opioids", "naloxone", "kits"] and report["range_measure"] == "opioids"
        kinds = {item["type"] for tab in report["tabs"] for section in tab["sections"] for item in section["items"]}
        assert "breakdown" in kinds and "pyramid" not in kinds
        assert report["das"] is None and "das" not in report["measures"]

    def test_not_ready_until_the_report_file_is_in(self, db_session, tmp_path):
        report_row()
        build(write_winnipeg_files(tmp_path, report=False))
        assert municipal.build_report(CITY, make_user()) == {
            "city": "winnipeg", "name": "Winnipeg", "ready": False,
            "waiting": [registry.SOURCES["mbHarmsReport"].label]}

    def test_one_citys_report_holds_nothing_of_anothers(self, built, tmp_path):
        from tests.ottawa_files import write_ottawa_files
        make_visual(province="ottawa", name="municipal_report", visibility="public", metric=None,
                    vis_type="municipal_report", data_shape="municipal_report", level="1")
        folder = tmp_path / "ottawa"
        folder.mkdir()
        with gv.use_output_dir(write_ottawa_files(folder)):
            gv.export_data_to_db(only=["ottawa"], strict=True)
        viewer = make_user()
        winnipeg, ottawa = municipal.build_report(CITY, viewer), municipal.build_report(municipal.OTTAWA_CITY, viewer)
        assert winnipeg["ready"] and ottawa["ready"]
        assert set(winnipeg["series"]) == set(CITY.series) and set(ottawa["series"]) == set(municipal.OTTAWA_CITY.series)
        assert counts(OPIOIDS)["2026-01"] == 6          # the other city's rebuild left these alone
        assert [city.slug for city in municipal.open_cities(viewer)] == ["ottawa", "winnipeg"]
