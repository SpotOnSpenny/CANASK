"""Only a UserFacingError's text is ever shown to the person who caused it. The helpers behind
these routes refuse with messages written for the user ("Visual not found."); any OTHER
ValueError is a bug whose text belongs in the log, with its traceback, not on the page."""
import pytest
from flask import get_flashed_messages

from data_viz.auth import auth_helpers
from data_viz.auth.auth_helpers import assign_group
from data_viz.database import db
from data_viz.errors import UserFacingError

from tests.confluence_data import das_gate
from tests.factories import make_data_source, make_group, make_user, make_visual, unique

HX = {"HX-Request": "true"}
WORDED = "Worded for the person looking at the page."
INTERNAL = "invalid literal for int() with base 10: 'zz-internal-detail'"


def _survive_a_rollback():
    """The routes answer a failure with db.session.rollback(), which must land on a SAVEPOINT and
    not on the db_session fixture's outer transaction (that would take the signed-in user with
    it): commit the fixture rows, then open a savepoint on every bound connection."""
    db.session.commit()
    for connection in db.engines.values():
        connection.begin_nested()


def _raiser(error):
    def helper(*args, **kwargs):
        raise error
    return helper


def _group_landing(client, login_as):
    group = make_group()
    login_as(make_user(group=group, role="Data Owner"))
    return lambda: client.post(f"/v1/groups/{group.id}/landing", headers=HX, data={"landing__yukon": "1"})


def _landing_choice(client, login_as):
    login_as(make_user())
    return lambda: client.post("/v1/landing-choice/yukon", headers=HX, data={"visual_id": "1"})


def _starting_view(client, login_as):
    das_gate()
    login_as(make_user())
    return lambda: client.post("/v1/starting-view/das-explorer", headers=HX, data={"link": "ds=id_all"})


def _visual_visibility(client, login_as):
    visual = make_visual(data_source=make_data_source(), level="1")
    login_as(make_user(site_admin=True))
    return lambda: client.post(f"/v1/visuals/{visual.id}/visibility", headers=HX, data={"visibility": "public"})


def _source_visibility(client, login_as):
    source = make_data_source()
    make_visual(data_source=source, level="1")
    login_as(make_user(site_admin=True))
    return lambda: client.post(f"/v1/sources/{source.id}/visibility", headers=HX, data={"visibility": "public"})


def _default_visual(client, login_as):
    visual = make_visual(data_source=make_data_source(), level="1")
    login_as(make_user(site_admin=True))
    return lambda: client.post(f"/v1/visuals/{visual.id}/default", headers=HX)


ROUTES = [
    ("set_group_landing", _group_landing),
    ("set_user_landing_choice", _landing_choice),
    ("set_user_starting_view", _starting_view),
    ("set_visual_visibility", _visual_visibility),
    ("set_source_visibility", _source_visibility),
    ("set_province_default_visual", _default_visual),
]


@pytest.mark.parametrize("helper, setup", ROUTES, ids=[name for name, _ in ROUTES])
class TestOnlyWordedRefusalsReachThePage:
    def test_a_worded_refusal_is_shown(self, client, db_session, login_as, monkeypatch, helper, setup):
        post = setup(client, login_as)
        monkeypatch.setattr(f"data_viz.auth.auth.{helper}", _raiser(UserFacingError(WORDED)))
        response = post()
        assert response.status_code == 200
        assert WORDED in response.get_data(as_text=True)

    def test_any_other_value_error_is_logged_not_shown(self, client, db_session, login_as,
                                                       monkeypatch, caplog, helper, setup):
        post = setup(client, login_as)
        _survive_a_rollback()
        monkeypatch.setattr(f"data_viz.auth.auth.{helper}", _raiser(ValueError(INTERNAL)))
        with caplog.at_level("ERROR"):
            response = post()
        body = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "zz-internal-detail" not in body and "invalid literal" not in body
        assert "try again" in body.lower()
        # ...and the bug is not lost: it is in the log with its traceback.
        assert any(record.exc_info and "zz-internal-detail" in str(record.exc_info[1])
                   for record in caplog.records)


class TestTheNoticesFetchGetsNoInternalTextEither:
    def test_json_caller(self, client, db_session, login_as, monkeypatch):
        login_as(make_user())
        _survive_a_rollback()
        monkeypatch.setattr("data_viz.auth.auth.set_user_landing_choice", _raiser(ValueError(INTERNAL)))
        response = client.post("/v1/landing-choice/yukon", data={"visual_id": "1"})
        assert response.status_code == 500
        assert response.get_json() == {"error": "Could not save your choice. Please try again."}


class TestTheHelpersRefuseInWords:
    """Each deliberate refusal is the user-facing type (and still a ValueError for older callers)."""

    def test_refusals_are_user_facing(self, db_session, invented_provinces_are_pages):
        user, group = make_user(), make_group()
        visual = make_visual(province=unique("prov"), level="2", data_source=make_data_source())
        refusals = [
            lambda: auth_helpers.set_visual_visibility(visual.id, "nonsense"),
            lambda: auth_helpers.set_visual_visibility(999999, "public"),
            lambda: auth_helpers.set_source_visibility(visual.data_source_id, "nonsense"),
            lambda: auth_helpers.set_source_visibility(999999, "public"),
            lambda: auth_helpers.set_province_default_visual(999999),
            lambda: auth_helpers.set_province_default_visual(visual.id),          # a drill-down
            lambda: auth_helpers.set_group_landing(999999, {}),
            lambda: auth_helpers.set_group_landing(group.id, {visual.province: visual.id}),
            lambda: auth_helpers.set_user_landing_choice(user, "canada-das", None),
            lambda: auth_helpers.set_user_landing_choice(user, visual.province, "banana"),
            lambda: auth_helpers.set_user_landing_choice(user, visual.province, visual.id),
            lambda: auth_helpers.set_user_starting_view(user, "das-explorer", "utm_source=mail"),
            lambda: auth_helpers.clean_view_query("nowhere", "a=b"),
        ]
        for index, refuse in enumerate(refusals):
            with pytest.raises(UserFacingError) as caught:
                refuse()
            assert isinstance(caught.value, ValueError), index
            assert str(caught.value), index


class TestAssignGroupSaysWhyOnlyWhenItRefused:
    def test_its_own_refusal_is_explained(self, app, db_session):
        user, group = make_user(), make_group()
        with app.test_request_context():
            assign_group(user.id, group.id, "Data Viewer")
            with pytest.raises(UserFacingError):
                assign_group(user.id, group.id, "Data Viewer")
            (message,) = get_flashed_messages()
        assert message == ("An error occurred while assigning group access: "
                           "User already has the specified role in this group.")

    def test_removing_a_membership_that_is_not_there_is_explained(self, app, db_session):
        user, group = make_user(), make_group()
        with app.test_request_context():
            with pytest.raises(UserFacingError):
                assign_group(user.id, group.id, None, remove=True)
            (message,) = get_flashed_messages()
        assert "User does not belong to the specified group" in message

    def test_any_other_failure_keeps_its_text_out_of_the_page(self, app, db_session, monkeypatch):
        user, group = make_user(), make_group()
        monkeypatch.setattr(auth_helpers, "UserActivity", _raiser(RuntimeError("zz-internal-detail")))
        with app.test_request_context():
            with pytest.raises(RuntimeError):
                assign_group(user.id, group.id, "Data Viewer")
            (message,) = get_flashed_messages()
        assert message == "An error occurred while assigning group access. Please try again."
