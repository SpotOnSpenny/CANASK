"""Municipal Reports: the page, its data API and its menu links. Access is the report's one
Visuals row under the city's scope (like the DAS Explorer's), checked on the page and the API."""
import pytest

from data_viz import municipal
from tests.factories import add_membership, grant_visual, make_group, make_user, make_visual
from tests.ottawa_files import write_ottawa_files

HX = {"HX-Request": "true"}


def report_row(visibility="public"):
    return make_visual(province="ottawa", name="municipal_report", visibility=visibility, metric=None,
                       vis_type="municipal_report", data_shape="municipal_report", level="1")


@pytest.fixture()
def members_only(db_session):
    """A report shared with one group: (member, stranger)."""
    group = make_group()
    grant_visual(group, report_row(visibility="group"))
    member, stranger = make_user(), make_user()
    add_membership(member, group)
    return member, stranger


class TestThePage:
    def test_without_a_report_to_open_the_page_sends_the_visitor_home(self, client, db_session):
        response = client.get("/v1/municipal")
        assert response.status_code == 302 and response.headers["Location"] == "/"
        via_menu = client.get("/v1/municipal/ottawa", headers=HX)
        assert via_menu.status_code == 204 and via_menu.headers["HX-Redirect"] == "/"

    def test_a_public_report_opens_for_anyone(self, client, db_session):
        report_row()
        response = client.get("/v1/municipal")
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert 'id="municipal-page"' in page and "<title>CANASK | Municipal Reports</title>" in page
        assert '"place": null' in page and '"base": "/v1/municipal"' in page
        assert '"ottawa": "/api/v1/municipal/ottawa/data"' in page
        assert "assets/municipal_geo.json" in page

    @pytest.mark.parametrize("place", ["ottawa", "ontario", "manitoba"])
    def test_the_address_names_the_place_the_map_opens_on(self, client, db_session, place):
        report_row()
        page = client.get(f"/v1/municipal/{place}").get_data(as_text=True)
        assert f'"place": "{place}"' in page

    def test_an_unknown_place_goes_back_to_the_map(self, client, db_session):
        report_row()
        response = client.get("/v1/municipal/atlantis")
        assert response.status_code == 302 and response.headers["Location"] == "/v1/municipal"

    def test_arriving_through_the_menu_gets_the_page_alone(self, client, db_session):
        report_row()
        partial = client.get("/v1/municipal/ottawa", headers=HX).get_data(as_text=True)
        assert 'id="municipal-page"' in partial and "<html" not in partial
        assert "initMunicipal(" in partial

    def test_a_group_report_opens_for_its_members_only(self, client, login_as, members_only):
        member, stranger = members_only
        login_as(stranger)
        assert client.get("/v1/municipal/ottawa").status_code == 302
        login_as(member)
        assert client.get("/v1/municipal/ottawa").status_code == 200

    def test_the_page_script_is_in_the_bundle(self, app):
        bundle = app.jinja_env.assets_environment["js_all"]
        assert "js/municipal.js" in bundle.contents


class TestTheDataApi:
    def test_unknown_city_404(self, client, db_session):
        report_row()
        assert client.get("/api/v1/municipal/atlantis/data").status_code == 404

    def test_no_report_row_403(self, client, db_session):
        assert client.get("/api/v1/municipal/ottawa/data").status_code == 403

    def test_a_group_report_answers_its_members_only(self, client, login_as, members_only):
        member, stranger = members_only
        assert client.get("/api/v1/municipal/ottawa/data").status_code == 403      # signed out
        login_as(stranger)
        assert client.get("/api/v1/municipal/ottawa/data").status_code == 403
        login_as(member)
        assert client.get("/api/v1/municipal/ottawa/data").status_code == 200

    def test_before_the_sources_are_published_it_says_what_it_is_waiting_for(self, client, db_session):
        report_row()
        body = client.get("/api/v1/municipal/ottawa/data").get_json()
        assert body["ready"] is False and len(body["waiting"]) == 3 and "series" not in body

    def test_a_report_withheld_under_an_agreement_answers_with_nothing_of_it(self, client, login_as, db_session,
                                                                            tmp_path):
        # A source of the report is under a data sharing agreement this site admin is outside of:
        # the whole report is withheld, and the answer holds no figure, no source name and no reason.
        from data_viz import generate_visuals as gv
        from data_viz.database.models import DataSources, db
        from tests.factories import grant_data_source
        report_row()
        with gv.use_output_dir(write_ottawa_files(tmp_path)):
            gv.export_data_to_db(only=["ottawa"], strict=True)
        oph = DataSources.query.filter_by(name=municipal.OPH_SOURCE).one()
        oph.restricted = True
        grant_data_source(make_group(), oph)
        db.session.flush()
        login_as(make_user(site_admin=True))
        response = client.get("/api/v1/municipal/ottawa/data")
        assert response.status_code == 200
        assert response.get_json() == {"city": "ottawa", "name": "Ottawa", "ready": False, "waiting": []}

    def test_the_built_report_is_served(self, client, db_session, tmp_path):
        from data_viz import generate_visuals as gv
        report_row()
        with gv.use_output_dir(write_ottawa_files(tmp_path)):
            gv.export_data_to_db(only=["ottawa"], strict=True)
        body = client.get("/api/v1/municipal/ottawa/data").get_json()
        assert body["ready"] is True
        assert set(body["series"]) == set(municipal.OTTAWA_CITY.series)   # no seized-drug series: no DAS access
        assert body["das"] is None
        assert [layer["key"] for layer in body["layers"]] == ["paramedic", "ed", "deaths", "needles"]


class TestTheMenu:
    def test_no_municipal_links_without_a_report_to_open(self, client, db_session):
        assert "/v1/municipal" not in client.get("/").get_data(as_text=True)

    def test_links_to_the_map_and_the_city_once_a_report_is_open_to_the_reader(self, client, db_session):
        report_row()
        page = client.get("/").get_data(as_text=True)
        assert page.count('hx-get="/v1/municipal"') == 2            # side menu and phone menu
        assert page.count('hx-get="/v1/municipal/ottawa"') == 2
        # The city sits in its province's collapsible group, in both menus.
        assert 'data-bs-target="#muni-nav-ontario"' in page and 'id="muni-nav-ontario"' in page
        assert 'data-bs-target="#muni-mnav-ontario"' in page and 'id="muni-mnav-ontario"' in page
        assert "Municipal Reports" in page

    def test_a_group_report_is_linked_for_its_members_only(self, client, login_as, members_only):
        member, stranger = members_only
        login_as(stranger)
        assert "/v1/municipal" not in client.get("/").get_data(as_text=True)
        login_as(member)
        assert 'hx-get="/v1/municipal/ottawa"' in client.get("/").get_data(as_text=True)
