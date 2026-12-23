"""The province data API: menu + facts payload, filtered per viewer."""
from data_viz.database import db
from data_viz.database.models import VisualQuery

from tests.factories import (
    grant_visual,
    make_data_source,
    make_datapoint,
    make_group,
    make_user,
    make_visual,
)


def seed_ontario_visual(name, visibility="public"):
    source = make_data_source()
    visual = make_visual(province="ontario", name=name, visibility=visibility,
                         metric="deaths", geo_type="province", data_source=source,
                         chart_type="bar", menu_parent="Deaths", menu_name=name,
                         level="1")
    make_datapoint(source, geo="ontario", data_metric="deaths", data_value=5.0)
    db.session.add(VisualQuery(filter_type="geo", filter_value="ontario",
                               for_visual_id=visual.id))
    db.session.flush()
    return visual


class TestProvinceDataApi:
    def test_unknown_province_404(self, client, db_session):
        assert client.get("/api/v1/province/atlantis/data").status_code == 404

    def test_known_province_returns_contract_shape(self, client, db_session):
        seed_ontario_visual("api_pub")
        payload = client.get("/api/v1/province/ontario/data").get_json()
        assert set(payload) == {"data", "config", "default", "categories", "landing"}
        assert payload["landing"] is None   # nothing to choose between for an anonymous viewer
        assert "api_pub" in payload["data"]
        assert "api_pub" in payload["config"]
        block = payload["data"]["api_pub"]
        assert block["chart_type"] == "bar"
        assert block["facts"] == [
            {"dt": "counts", "geo": "ontario", "t": "2024", "g": "year", "d": None, "d2": None, "v": 5}]

    def test_a_complete_chart_names_no_incomplete_period(self, client, db_session):
        seed_ontario_visual("api_whole")
        assert "partial" not in client.get("/api/v1/province/ontario/data").get_json()["data"]["api_whole"]

    def test_a_yearly_source_dated_part_way_through_the_year(self, client, db_session):
        """The block names the periods that are not complete yet, from the source's own date."""
        visual = seed_ontario_visual("api_part")
        from data_viz.database.models import DataSources
        source = DataSources.query.get(visual.data_source_id)
        source.data_until_str = "April 01, 2026"
        make_datapoint(source, geo="ontario", data_metric="deaths", time_frame="2026", data_value=2.0)
        db.session.flush()
        block = client.get("/api/v1/province/ontario/data").get_json()["data"]["api_part"]
        assert sorted(f["t"] for f in block["facts"]) == ["2024", "2026"]
        assert block["partial"] == ["2026"]

    def test_a_yearly_chart_reads_how_far_its_source_runs_from_the_sources_months(self, client, db_session):
        """No date on the source, but it has monthly facts (another chart's): August is its newest
        month, so this chart's 2026 is incomplete and 2025 is not."""
        visual = seed_ontario_visual("api_months")
        from data_viz.database.models import DataSources
        source = DataSources.query.get(visual.data_source_id)
        for year in ("2025", "2026"):
            make_datapoint(source, geo="ontario", data_metric="deaths", time_frame=year, data_value=2.0)
        make_datapoint(source, geo="elsewhere", data_metric="something_else", time_frame="2026-08",
                       time_frame_type="month", data_value=1.0)
        db.session.flush()
        block = client.get("/api/v1/province/ontario/data").get_json()["data"]["api_months"]
        assert block["partial"] == ["2026"]

    def test_private_visual_hidden_from_anonymous(self, client, db_session):
        seed_ontario_visual("api_priv", visibility="private")
        payload = client.get("/api/v1/province/ontario/data").get_json()
        assert "api_priv" not in payload["data"]
        assert "api_priv" not in payload["config"]

    def test_group_visual_appears_for_member(self, client, db_session, login_as):
        visual = seed_ontario_visual("api_grp", visibility="group")
        group = make_group()
        grant_visual(group, visual)
        login_as(make_user(group=group, role="Data Viewer"))
        payload = client.get("/api/v1/province/ontario/data").get_json()
        assert "api_grp" in payload["data"]

    def test_national_scope_served_under_province_api(self, client, db_session):
        # "canada" is a data scope (drug-checking dashboard), not an active province.
        response = client.get("/api/v1/province/canada/data")
        assert response.status_code == 200

    def test_empty_province_returns_empty_contract(self, client, db_session):
        payload = client.get("/api/v1/province/nunavut/data").get_json()
        assert payload["data"] == {}
        assert payload["default"] is None

    def test_canada_expected_actual_visual_served(self, client, db_session):
        # The drug-checking expected-vs-actual visual: province geo, month grain, outcome
        # dimension2 -- the full fact tuple must round-trip through the generic serve path.
        source = make_data_source()
        make_visual(province="canada", name="expected_vs_actual_samples",
                    metric="expected_vs_actual_samples", geo_type="sample_province",
                    data_source=source, chart_type="stacked_hbar",
                    vis_type="expected_actual_bar", data_shape="expected_actual_bar",
                    dimension_type="expected_drug",
                    dimension2_type="sample_outcome", menu_parent="Drug Supply",
                    menu_name="Samples vs. Expectations", level="1")
        make_datapoint(source, geo="Alberta", geo_type="sample_province",
                       time_frame="2026-02", time_frame_type="month",
                       data_metric="expected_vs_actual_samples", data_value=7.0,
                       dimension_type="expected_drug", dimension_value="Fentanyl",
                       dimension2_type="sample_outcome", dimension2_value="expected_plus")
        payload = client.get("/api/v1/province/canada/data").get_json()
        assert "expected_vs_actual_samples" in payload["data"]
        block = payload["data"]["expected_vs_actual_samples"]
        assert block["chart_type"] == "stacked_hbar"
        assert block["shape"] == "expected_actual_bar"
        assert {"dt": "counts", "geo": "Alberta", "t": "2026-02", "g": "month", "d": "Fentanyl",
                "d2": "expected_plus", "v": 7} in block["facts"]

    def test_canada_found_substances_visual_served(self, client, db_session):
        # The drug-checking "What's in the Sample?" visual: the composite "<group>|<label>" and
        # "__total__" dimension2 keys, both grains, and the gen-time found_groups option must all
        # reach the client untouched through the generic serve path.
        source = make_data_source()
        make_visual(province="canada", name="substances_found_by_expected_drug",
                    metric="substances_found", geo_type="sample_province", data_source=source,
                    chart_type="found_substance_lines", vis_type="found_substance_series",
                    data_shape="found_substance_series", dimension_type="expected_drug",
                    dimension2_type="found_substance", menu_parent="Drug Supply",
                    menu_name="What's in the Sample?", level="1",
                    visual_options={"time_grains": ["quarter", "month"], "default_grain": "month",
                                    "found_groups": [{"key": "fentanyl_analogues", "label": "Fentanyl & analogues"}]})
        for time_frame, grain, key, value in [("2026-02", "month", "__total__", 39.0),
                                              ("2026-02", "month", "fentanyl_analogues|Fentanyl", 34.0),
                                              ("2026-Q1", "quarter", "fentanyl_analogues|__any__", 85.0)]:
            make_datapoint(source, geo="Alberta", geo_type="sample_province", time_frame=time_frame,
                           time_frame_type=grain, data_metric="substances_found", data_value=value,
                           dimension_type="expected_drug", dimension_value="Fentanyl",
                           dimension2_type="found_substance", dimension2_value=key)
        payload = client.get("/api/v1/province/canada/data").get_json()
        block = payload["data"]["substances_found_by_expected_drug"]
        assert block["chart_type"] == "found_substance_lines"
        assert block["shape"] == "found_substance_series"
        assert block["visual_options"]["default_grain"] == "month"
        assert block["visual_options"]["found_groups"][0]["key"] == "fentanyl_analogues"
        facts = block["facts"]
        assert {"dt": "counts", "geo": "Alberta", "t": "2026-02", "g": "month", "d": "Fentanyl",
                "d2": "__total__", "v": 39} in facts
        assert {"dt": "counts", "geo": "Alberta", "t": "2026-02", "g": "month", "d": "Fentanyl",
                "d2": "fentanyl_analogues|Fentanyl", "v": 34} in facts
        assert {"dt": "counts", "geo": "Alberta", "t": "2026-Q1", "g": "quarter", "d": "Fentanyl",
                "d2": "fentanyl_analogues|__any__", "v": 85} in facts
