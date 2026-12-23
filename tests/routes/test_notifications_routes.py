"""My account > Notifications, and the morning "new data" email behind it (data_scraping/notify.py).

Every signed-in user can follow the data sources they have access to; the nightly pipeline report
is a separate switch only site admins have."""
import datetime as dt

import pytest

from data_scraping import notify, registry
from data_viz.database import db
from data_viz.database.models import ScrapeRun, SourceNotifications, User, UserActivity
from tests.factories import (add_membership, grant_data_source, grant_visual, make_data_source, make_group,
                             make_restricted_source, make_user, make_visual)

TAB = "/v1/account/notifications"
HX = {"HX-Request": "true"}
BC, ON, DC = "bcDrugSense", "onODPRN", "drugChecking"


def source_for(key, province="british-columbia", visibility="public", restricted=False):
    if restricted:
        source, group = make_restricted_source(name=registry.get_source(key).data_source_name)
    else:
        source, group = make_data_source(name=registry.get_source(key).data_source_name), None
    visual = make_visual(province=province, data_source=source, visibility=visibility)
    return source, visual, group


def publish(key, trigger="schedule", until=dt.date(2026, 6, 1), was=None, status="published"):
    """Make a new version of `key` the live one."""
    ScrapeRun.query.filter_by(source_key=key, is_active=True).update({"is_active": False})
    db.session.flush()
    run = ScrapeRun(source_key=key, trigger=trigger, status=status, data_until=until, previous_data_until=was,
                    is_active=True)
    db.session.add(run)
    db.session.flush()
    return run


def following(user):
    return {row.source_key: row.notified_run_id for row in SourceNotifications.query.filter_by(user_id=user.id)}


@pytest.fixture()
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send_ses_email", lambda to, subject, html: sent.append((to, subject, html)) or True)
    return sent


class TestWhichSourcesAUserMayFollow:
    def test_a_viewer_is_offered_only_sources_with_a_chart_they_can_see(self, client, login_as):
        source_for(BC)                                            # public chart
        source_for(ON, province="ontario", visibility="private")  # nothing they can see
        user = login_as(make_user())
        assert [s["key"] for s in notify.followable_sources(user)] == [BC]
        body = client.get(TAB, headers=HX).get_data(as_text=True)
        assert 'id="account-tab-notifications"' in body
        assert f'id="notify-{BC}"' in body and f'id="notify-{ON}"' not in body
        assert "Pipeline report" not in body and "notify-pipeline-report" not in body

    def test_a_chart_shared_with_their_group_counts(self, client, login_as):
        source, visual, _ = source_for(ON, province="ontario", visibility="group")
        group = make_group()
        grant_data_source(group, source)
        grant_visual(group, visual)
        member, outsider = make_user(), make_user()
        add_membership(member, group)
        assert [s["key"] for s in notify.followable_sources(member)] == [ON]
        assert notify.followable_sources(outsider) == []

    def test_nothing_to_follow_is_said_plainly(self, client, login_as):
        login_as(make_user())
        body = client.get(TAB, headers=HX).get_data(as_text=True)
        assert "nothing to follow" in body and "notify-table" not in body

    def test_a_site_admin_is_offered_every_source_even_one_with_no_chart_yet(self, client, login_as):
        admin = login_as(make_user(site_admin=True))
        assert {s["key"] for s in notify.followable_sources(admin)} == set(registry.SOURCES)
        body = client.get(TAB, headers=HX).get_data(as_text=True)
        assert "No page yet" in body and 'id="notify-pipeline-report"' in body

    def test_a_restricted_source_is_offered_only_inside_its_agreement(self, client, login_as):
        _, _, group = source_for(DC, province="canada", visibility="group", restricted=True)
        outside_admin, member_admin, viewer = make_user(site_admin=True), make_user(site_admin=True), make_user()
        add_membership(member_admin, group)
        assert DC not in {s["key"] for s in notify.followable_sources(outside_admin)}
        assert DC in {s["key"] for s in notify.followable_sources(member_admin)}
        assert notify.followable_sources(viewer) == []
        login_as(outside_admin)
        body = client.get(TAB, headers=HX).get_data(as_text=True)
        assert registry.get_source(DC).label not in body

    def test_the_tab_is_on_the_account_page_for_everyone(self, client, login_as):
        login_as(make_user())
        body = client.get("/v1/account", headers=HX).get_data(as_text=True)
        assert f'hx-get="{TAB}"' in body and ">Notifications<" in body.replace("\n", "").replace("  ", "")

    def test_signed_out_is_sent_to_sign_in(self, client):
        assert client.get(TAB).status_code == 302
        assert client.post(TAB, data={"source": BC, "on": "1"}).status_code == 302


class TestSwitches:
    def test_follow_and_stop_following_one_source(self, client, login_as):
        source_for(BC)
        live = publish(BC)
        user = login_as(make_user())
        body = client.post(TAB, data={"source": BC, "on": "1"}, headers=HX).get_data(as_text=True)
        # The version live now is recorded as known: the first email is about the NEXT one.
        assert following(user) == {BC: live.id}
        assert "Following 1 of 1" in " ".join(body.split())
        assert f'id="notify-{BC}" checked' in " ".join(body.split())
        assert "You will get an email when BC DrugSense has new data." in body
        body = client.post(TAB, data={"source": BC}, headers=HX).get_data(as_text=True)      # switch off: no `on`
        assert following(user) == {}
        assert "You will no longer get emails about BC DrugSense." in body
        rows = UserActivity.query.filter_by(user_id=user.id, activity_type=notify.ACTIVITY_TYPE).all()
        assert sorted(row.details for row in rows) == ["New-data emails off for: BC DrugSense",
                                                       "New-data emails on for: BC DrugSense"]

    def test_flipping_a_switch_twice_is_harmless(self, client, login_as):
        source_for(BC)
        user = login_as(make_user())
        for _ in range(2):
            assert client.post(TAB, data={"source": BC, "on": "1"}, headers=HX).status_code == 200
        assert list(following(user)) == [BC]
        assert UserActivity.query.filter_by(user_id=user.id, activity_type=notify.ACTIVITY_TYPE).count() == 1

    @pytest.mark.parametrize("key", [ON, "nope", ""])
    def test_a_source_they_cannot_see_is_refused_and_nothing_is_saved(self, client, login_as, key):
        source_for(BC)
        source_for(ON, province="ontario", visibility="private")
        user = login_as(make_user())
        r = client.post(TAB, data={"source": key, "on": "1"}, headers=HX)
        assert r.status_code == 200 and "That data source is not available to your account." in r.get_data(as_text=True)
        assert following(user) == {}

    def test_follow_all_and_follow_none(self, client, login_as):
        source_for(BC)
        source_for(ON, province="ontario")
        source_for("skPubCentre", province="saskatchewan", visibility="private")
        user = login_as(make_user())
        body = client.post(TAB, data={"all": "1"}, headers=HX).get_data(as_text=True)
        assert set(following(user)) == {BC, ON}
        assert "any of your 2 data sources" in body
        assert "Nothing to change." in client.post(TAB, data={"all": "1"}, headers=HX).get_data(as_text=True)
        client.post(TAB, data={"all": "0"}, headers=HX)
        assert following(user) == {}

    def test_pipeline_report_switch_is_site_admin_only(self, client, login_as):
        viewer = login_as(make_user())
        body = client.post(TAB, data={"report_form": "1", "report": "1"}, headers=HX).get_data(as_text=True)
        assert "Only site admins receive the pipeline report." in body and viewer.data_report_subscribed is not True
        admin = login_as(make_user(site_admin=True))
        admin.data_report_subscribed = False
        db.session.flush()
        body = client.post(TAB, data={"report_form": "1", "report": "1"}, headers=HX).get_data(as_text=True)
        assert admin.data_report_subscribed is True and "You will get the nightly pipeline report." in body
        client.post(TAB, data={"report_form": "1"}, headers=HX)                              # switched off
        assert admin.data_report_subscribed is False
        assert UserActivity.query.filter_by(user_id=admin.id, activity_type="data_report_subscription").count() == 2

    def test_deleting_the_account_takes_its_subscriptions_with_it(self, client, login_as):
        source_for(BC)
        user = login_as(make_user())
        client.post(TAB, data={"source": BC, "on": "1"}, headers=HX)
        UserActivity.query.filter_by(user_id=user.id).delete()
        db.session.execute(db.text("DELETE FROM users WHERE id = :id"), {"id": user.id})
        assert SourceNotifications.query.count() == 0


class TestMorningEmail:
    def _follower(self, *keys):
        user = make_user()
        notify.set_following(user, list(keys), True)
        return user

    def test_one_email_listing_every_followed_source_with_a_new_version(self, db_session, outbox, monkeypatch):
        monkeypatch.setattr("data_viz.visual_query.accessible_provinces", lambda user: {"british-columbia", "ontario"})
        source_for(BC); source_for(ON, province="ontario")
        publish(BC, until=dt.date(2026, 5, 1)); publish(ON)
        user = self._follower(BC, ON)
        assert notify.send_source_notifications() == "sent 0"       # nothing newer than when they subscribed
        new_bc = publish(BC, until=dt.date(2026, 6, 14), was=dt.date(2026, 5, 1))
        new_on = publish(ON, trigger="upload")
        assert notify.send_source_notifications() == "sent 1"
        ((to, subject, html),) = outbox
        assert to == [user.email] and subject == "CANASK: new data for 2 sources"
        assert "BC DrugSense" in html and "Ontario ODPRN" in html
        assert "June 14, 2026" in html and "(it was May 1, 2026)" in html
        assert 'href="http://localhost/v1/province/british-columbia"' in html
        assert 'href="http://localhost/v1/account/notifications"' in html
        assert following(user) == {BC: new_bc.id, ON: new_on.id}
        assert notify.send_source_notifications() == "sent 0" and len(outbox) == 1   # never twice for one version

    def test_one_source_is_named_in_the_subject(self, db_session, outbox):
        source_for(BC)
        self._follower(BC)
        publish(BC)
        notify.send_source_notifications()
        assert outbox[0][1] == "CANASK: new data for BC DrugSense"

    def test_only_followers_are_emailed(self, db_session, outbox):
        source_for(BC); source_for(ON, province="ontario")
        follower = self._follower(BC)
        self._follower(ON)
        make_user()
        publish(BC)
        notify.send_source_notifications()
        assert [to for to, _, _ in outbox] == [[follower.email]]

    @pytest.mark.parametrize("trigger, status", [("rollback", "published"), ("bootstrap", "published"),
                                                 ("schedule", "held")])
    def test_a_rollback_a_bootstrap_or_an_unpublished_run_is_not_new_data(self, db_session, outbox, trigger, status):
        source_for(BC)
        self._follower(BC)
        publish(BC, trigger=trigger, status=status)
        assert notify.send_source_notifications() == "sent 0" and outbox == []

    def test_going_back_to_an_older_version_is_not_news(self, db_session, outbox):
        source_for(BC)
        old = publish(BC)
        newer = publish(BC)
        user = self._follower(BC)
        assert following(user) == {BC: newer.id}
        newer.is_active = False
        db.session.flush()
        old.is_active = True
        db.session.flush()
        assert notify.send_source_notifications() == "sent 0" and outbox == []

    def test_access_is_checked_again_when_the_email_is_built(self, db_session, outbox):
        source, visual, _ = source_for(ON, province="ontario", visibility="group")
        group = make_group()
        grant_data_source(group, source); grant_visual(group, visual)
        user = make_user()
        membership = add_membership(user, group)
        notify.set_following(user, [ON], True)
        publish(ON)
        db.session.delete(membership)
        db.session.flush()
        assert notify.send_source_notifications() == "sent 0" and outbox == []
        # The row is an interest, not a grant: it is kept, and nothing was marked as told.
        assert following(user) == {ON: None}

    def test_an_account_that_is_not_active_gets_nothing(self, db_session, outbox):
        source_for(BC)
        user = self._follower(BC)
        publish(BC)
        user.status = User.STATUS_DEACTIVATED
        db.session.flush()
        assert notify.send_source_notifications() == "sent 0" and outbox == []

    def test_a_failed_send_is_retried_the_next_morning(self, db_session, monkeypatch):
        source_for(BC)
        user = self._follower(BC)
        run = publish(BC)
        monkeypatch.setattr(notify, "send_ses_email", lambda *a: False)
        assert notify.send_source_notifications() == "sent 0, 1 failed (see logs)"
        assert following(user) == {BC: None}
        monkeypatch.setattr(notify, "send_ses_email", lambda *a: True)
        assert notify.send_source_notifications() == "sent 1"
        assert following(user) == {BC: run.id}

    def test_without_a_public_address_nothing_is_sent_and_the_log_says_why(self, db_session, outbox, app,
                                                                           monkeypatch, caplog):
        source_for(BC)
        self._follower(BC)
        publish(BC)
        monkeypatch.setitem(app.config, "PUBLIC_BASE_URL", None)
        with caplog.at_level("ERROR", logger="data_scraping.notify"):
            assert "nothing sent" in notify.send_source_notifications() and outbox == []
        assert [record.levelname for record in caplog.records] == ["ERROR"]
        assert "PUBLIC_BASE_URL is not set" in caplog.text

    def test_the_email_escapes_what_it_quotes(self, db_session, app):
        run = ScrapeRun(source_key=BC, trigger="schedule", status="published", data_until=dt.date(2026, 6, 1))
        source = {"label": "<b>Label</b>", "provider": "A & B <script>", "pages": [("Page <1>", "/v1/province/x")]}
        _, html = notify.render_notification([(None, run, source)], "http://localhost")
        assert "<script>" not in html and "&lt;b&gt;Label&lt;/b&gt;" in html and "Page &lt;1&gt;" in html
