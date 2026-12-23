import datetime as dt
import io
import re

import pytest

from data_scraping import orchestrator, registry
from data_viz.database import db
from data_viz.database.models import ScrapeRun, UserActivity
from tests.factories import (make_user, make_group, add_membership, make_data_source, grant_data_source,
                             make_restricted_source, make_visual)

PAGE = "/v1/admin/data-updates"
HX = {"HX-Request": "true"}


def _run(key="bcDrugSense", status="failed", error="Traceback: secret"):
    run = ScrapeRun(source_key=key, trigger="schedule", status=status, error=error)
    db.session.add(run); db.session.flush()
    return run


@pytest.fixture()
def owner(db_session):
    source = make_data_source(name=registry.get_source("bcDrugSense").data_source_name)
    make_visual(province="british-columbia", data_source=source)
    group = make_group()
    grant_data_source(group, source)
    user = make_user()
    add_membership(user, group, role="Data Owner")
    return user


class TestAccess:
    def test_anonymous_redirected_to_login(self, client):
        assert client.get(PAGE).status_code == 302

    def test_viewer_bounced(self, client, login_as):
        login_as(make_user())
        response = client.get(PAGE)
        assert response.status_code == 302 and response.location.endswith("/")

    def test_site_admin_sees_all_sources_and_controls(self, client, login_as):
        login_as(make_user(site_admin=True))
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        for spec in registry.SOURCES.values():
            assert spec.label in html
        assert 'name="field" value="auto_publish"' in html

    def test_data_owner_sees_only_owned_sources_readonly(self, client, login_as, owner):
        _run()
        login_as(owner)
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        assert registry.get_source("bcDrugSense").label in html
        assert registry.get_source("onODPRN").label not in html
        assert 'name="field"' not in html
        assert "Traceback: secret" not in client.get(f"{PAGE}/runs", headers=HX).get_data(as_text=True)

    def test_an_owner_sees_every_source_filed_under_the_name_they_hold(self, client, login_as):
        """Two Ottawa files are filed under "Ottawa Public Health". The owner of that name sees both,
        in the table and row by row (the watcher re-fetches each row by its key)."""
        keys = ["onOttawaPublicHealth", "onOttawaOpenData"]
        name = registry.get_source(keys[0]).data_source_name
        assert all(registry.get_source(key).data_source_name == name for key in keys)
        source = make_data_source(name=name)
        make_visual(province="ottawa", data_source=source)
        group = make_group()
        grant_data_source(group, source)
        user = make_user()
        add_membership(user, group, role="Data Owner")
        login_as(user)
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        for key in keys:
            assert registry.get_source(key).label in html
            assert client.get(f"{PAGE}/sources/{key}/row", headers=HX).status_code == 200
        assert registry.get_source("onOttawaPolice").label not in html          # filed under another name
        assert client.get(f"{PAGE}/sources/onOttawaPolice/row", headers=HX).status_code == 403

    def test_data_owner_cannot_toggle(self, client, login_as, owner):
        login_as(owner)
        r = client.post(f"{PAGE}/sources/bcDrugSense/settings", data={"field": "auto_publish", "value": "1"}, headers=HX)
        assert r.status_code == 403


class TestToggles:
    def test_toggle_updates_setting_and_logs(self, client, login_as):
        admin = login_as(make_user(site_admin=True))
        r = client.post(f"{PAGE}/sources/drugChecking/settings", data={"field": "auto_publish", "value": "1"}, headers=HX)
        assert r.status_code == 200
        assert orchestrator.settings_for("drugChecking").auto_publish is True
        assert UserActivity.query.filter_by(user_id=admin.id, activity_type="source_setting_changed").count() == 1

    def test_unknown_field_400(self, client, login_as):
        login_as(make_user(site_admin=True))
        r = client.post(f"{PAGE}/sources/drugChecking/settings", data={"field": "is_active", "value": "1"}, headers=HX)
        assert r.status_code == 400

    def test_unknown_source_404(self, client, login_as):
        login_as(make_user(site_admin=True))
        assert client.post(f"{PAGE}/sources/nope/settings", data={"field": "auto_publish", "value": "1"}).status_code == 404


class TestThePage:
    """The page is built from the site's own parts and says what its run log is showing."""

    def test_the_nightly_report_switch_is_gone_and_notifications_are_linked(self, client, login_as):
        admin = login_as(make_user(site_admin=True))
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        assert "nightly report" not in html.lower()
        assert 'href="/v1/account/notifications"' in html
        # The old route is gone with it (the switch now lives on My account > Notifications): the
        # site's not-found handler redirects, and nothing is changed.
        before = admin.data_report_subscribed
        assert client.post(f"{PAGE}/subscription", data={"subscribed": "0" if before else "1"}, headers=HX).status_code == 302
        assert admin.data_report_subscribed == before
        assert UserActivity.query.filter_by(activity_type="data_report_subscription").count() == 0

    def test_no_bootstrap_info_blue_and_no_raw_status_values(self, client, login_as):
        login_as(make_user(site_admin=True))
        _run(status="held", error=None)
        _run(status="no_new_data", error=None)
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        assert "text-bg-" not in html and "bg-info" not in html
        assert "Held for review" in html and "No new data" in html
        assert ">no_new_data<" not in html and "no new data ·" not in html

    def test_history_button_names_its_source_and_the_filter_offers_all_sources(self, client, login_as):
        login_as(make_user(site_admin=True))
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        assert 'data-run-history="bcDrugSense"' in html
        assert '<option value="">All sources</option>' in html
        assert 'id="run-filter-clear"' in html and "data-run-filter-clear" in html

    def test_the_log_says_which_runs_it_shows(self, client, login_as):
        login_as(make_user(site_admin=True))
        _run(key="bcDrugSense", status="published", error=None)
        _run(key="onODPRN", status="held", error=None)
        everything = client.get(f"{PAGE}/runs", headers=HX).get_data(as_text=True)
        assert "2 runs" in everything and "across all sources" in everything
        one = client.get(f"{PAGE}/runs?source=bcDrugSense", headers=HX).get_data(as_text=True)
        assert "1 run" in one and "<strong>BC DrugSense</strong>" in one and "Ontario ODPRN" not in one
        none = client.get(f"{PAGE}/runs?source=bcDrugSense&status=failed", headers=HX).get_data(as_text=True)
        assert "No runs" in none and "<strong>Failed</strong>" in none

    def test_a_link_with_a_source_opens_the_page_filtered_with_a_way_back(self, client, login_as):
        login_as(make_user(site_admin=True))
        _run(key="bcDrugSense", status="published", error=None)
        _run(key="onODPRN", status="published", error=None)
        html = client.get(f"{PAGE}?source=bcDrugSense", headers=HX).get_data(as_text=True)
        assert '<option value="bcDrugSense" selected>' in html
        assert re.search(r'id="run-filter-clear"[^>]*>', html) and not re.search(r'id="run-filter-clear"[^>]*hidden', html)
        assert "of <strong>BC DrugSense</strong>" in html

    def test_an_unknown_filter_value_is_ignored_not_an_error(self, client, login_as):
        login_as(make_user(site_admin=True))
        _run(status="published", error=None)
        html = client.get(f"{PAGE}/runs?source=nope&status=nope", headers=HX).get_data(as_text=True)
        assert "across all sources" in html

    def test_discarded_is_red_and_a_version_waiting_for_a_decision_is_tinted(self, client, login_as):
        login_as(make_user(site_admin=True))
        held = _run(status="held", error=None)
        thrown = _run(key="onODPRN", status="discarded", error=None)
        done = _run(key="onODPRN", status="published", error=None)
        row = lambda run: client.get(f"{PAGE}/runs/{run.id}", headers=HX).get_data(as_text=True)
        assert '<span class="badge bg-danger">Discarded</span>' in row(thrown)
        assert f'<tbody id="run-{held.id}" class="du-attention"' in row(held)
        assert "du-attention" not in row(thrown) and "du-attention" not in row(done)
        # ... and so is its source in the table above, until it is published or discarded.
        source = lambda key: client.get(f"{PAGE}/sources/{key}/row", headers=HX).get_data(as_text=True)
        assert '<tr id="source-row-bcDrugSense" class="du-attention"' in source("bcDrugSense")
        assert "du-attention" not in source("onODPRN")
        held.status = "discarded"; db.session.flush()
        assert "du-attention" not in source("bcDrugSense")

    def test_run_row_is_its_own_tbody_with_a_details_row(self, client, login_as):
        login_as(make_user(site_admin=True))
        run = _run(status="rejected", error=None)
        run.check_results = [{"check": "columns", "level": "fail", "message": "missing column 'Value'"},
                             {"check": "rows", "level": "warn", "message": "fewer rows"}]
        db.session.flush()
        html = client.get(f"{PAGE}/runs/{run.id}", headers=HX).get_data(as_text=True)
        assert html.lstrip().startswith(f'<tbody id="run-{run.id}"')
        assert f'aria-controls="run-detail-{run.id}"' in html and f'id="run-detail-{run.id}"' in html
        assert "1 failed check, 1 warning" in " ".join(html.split())
        assert "missing column &#39;Value&#39;" in html and "[fail]" not in html

    def test_switch_off_posts_no_value_and_turns_the_setting_off(self, client, login_as):
        login_as(make_user(site_admin=True))
        url = f"{PAGE}/sources/drugChecking/settings"
        client.post(url, data={"field": "auto_publish", "value": "1"}, headers=HX)
        assert orchestrator.settings_for("drugChecking").auto_publish is True
        html = client.post(url, data={"field": "auto_publish"}, headers=HX).get_data(as_text=True)   # unchecked box
        assert orchestrator.settings_for("drugChecking").auto_publish is False
        assert 'id="du-auto_publish-drugChecking"' in html


def test_running_row_polls_and_finished_row_does_not(client, login_as):
    login_as(make_user(site_admin=True))
    running = _run(status="running", error=None)
    done = _run(status="published", error=None)
    assert 'hx-trigger="every 5s"' in client.get(f"{PAGE}/runs/{running.id}", headers=HX).get_data(as_text=True)
    assert 'hx-trigger="every 5s"' not in client.get(f"{PAGE}/runs/{done.id}", headers=HX).get_data(as_text=True)


class TestLiveUpdates:
    """The page keeps itself current: #du-watch polls /watch with what it last saw, and a change
    comes back as the names of the rows to re-fetch (HX-Trigger)."""

    def _state(self, client):
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        tag = re.search(r'<div id="du-watch"[^>]*>', html).group(0)
        # It asks only when main.js tells it to ("du-check"), not on a timer of its own.
        assert "hx-disinherit" in tag and 'hx-trigger="du-check"' in tag and "every" not in tag
        assert 'data-fast="4"' in tag and 'data-idle="60"' in tag
        return re.search(r'hx-vals=\'\{"state": "([^"]*)"\}\'', tag).group(1)

    def test_nothing_changed_is_an_empty_204(self, client, login_as):
        _run(status="published")
        login_as(make_user(site_admin=True))
        state = self._state(client)
        assert "bcDrugSense:" in state
        r = client.get(f"{PAGE}/watch", query_string={"state": state}, headers=HX)
        assert r.status_code == 204 and r.get_data() == b"" and "HX-Trigger" not in r.headers

    def test_a_new_run_names_its_source_row_and_the_log(self, client, login_as):
        _run(status="published")
        login_as(make_user(site_admin=True))
        state = self._state(client)
        _run(key="onODPRN", status="running", error=None)
        r = client.get(f"{PAGE}/watch", query_string={"state": state}, headers=HX)
        assert r.status_code == 200
        import json
        assert json.loads(r.headers["HX-Trigger"]) == {"du-runs": None, "du-source-onODPRN": None}
        html = r.get_data(as_text=True)
        assert 'id="du-watch"' in html and "onODPRN:" in html
        # ... and asking again with the state it handed back is quiet.
        again = re.search(r'"state": "([^"]*)"', html).group(1)
        assert client.get(f"{PAGE}/watch", query_string={"state": again}, headers=HX).status_code == 204

    @pytest.mark.parametrize("change", ["finishes", "is_held", "goes_live"])
    def test_every_change_a_row_shows_changes_the_state(self, client, login_as, change):
        run = _run(status="running", error=None)
        login_as(make_user(site_admin=True))
        state = self._state(client)
        if change == "finishes":
            run.status = "failed"; run.finished_at = dt.datetime(2026, 12, 3, 9, 0)
        elif change == "is_held":
            run.status = "held"
        else:
            run.status = "published"; run.is_active = True
        db.session.flush()
        r = client.get(f"{PAGE}/watch", query_string={"state": state}, headers=HX)
        assert r.status_code == 200 and "du-source-bcDrugSense" in r.headers["HX-Trigger"]

    def test_the_watcher_says_whether_a_run_is_in_flight(self, client, login_as):
        """main.js asks every few seconds only while data-busy is 1 (or the reader has just started
        something), and once a minute otherwise."""
        login_as(make_user(site_admin=True))
        run = _run(status="published", error=None)
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        assert 'data-busy="0"' in re.search(r'<div id="du-watch"[^>]*>', html).group(0)
        state = self._state(client)
        run.status = "running"; db.session.flush()
        r = client.get(f"{PAGE}/watch", query_string={"state": state}, headers=HX)
        assert 'data-busy="1"' in r.get_data(as_text=True)
        state = re.search(r'"state": "([^"]*)"', r.get_data(as_text=True)).group(1)
        run.status = "held"; db.session.flush()
        r = client.get(f"{PAGE}/watch", query_string={"state": state}, headers=HX)
        assert 'data-busy="0"' in r.get_data(as_text=True)

    def test_a_pending_flash_is_not_spent_on_a_quiet_poll(self, client, login_as):
        login_as(make_user(site_admin=True))
        state = self._state(client)
        with client.session_transaction() as session:
            session["_flashes"] = [("success", "Publishing.")]
        assert client.get(f"{PAGE}/watch", query_string={"state": state}, headers=HX).status_code == 204
        with client.session_transaction() as session:
            assert session.get("_flashes") == [("success", "Publishing.")]

    def test_the_source_row_can_be_fetched_by_itself(self, client, login_as, owner, monkeypatch):
        # Every source has a file check today; a source registered ahead of one must still say so.
        import dataclasses
        monkeypatch.setitem(registry.SOURCES, "bcDrugSense",
                            dataclasses.replace(registry.get_source("bcDrugSense"), contract=None, scrape=None))
        _run(status="running", error=None)
        login_as(make_user(site_admin=True))
        html = client.get(f"{PAGE}/sources/bcDrugSense/row", headers=HX).get_data(as_text=True)
        assert '<tr id="source-row-bcDrugSense"' in html
        assert 'hx-trigger="du-source-bcDrugSense from:body"' in html and 'hx-disinherit="*"' in html
        assert "du-inflight" in html and "Not onboarded yet" in html
        admin_row = client.get(f"{PAGE}/sources/nationalHealthInfobase/row", headers=HX).get_data(as_text=True)
        assert 'name="field" value="auto_publish"' in admin_row and "data-run-queued" in admin_row
        assert client.get(f"{PAGE}/sources/nope/row", headers=HX).status_code == 404
        login_as(owner)                                       # read-only: the row, no switches
        html = client.get(f"{PAGE}/sources/bcDrugSense/row", headers=HX).get_data(as_text=True)
        assert "du-inflight" in html and 'name="field"' not in html
        assert client.get(f"{PAGE}/sources/onODPRN/row", headers=HX).status_code == 403

    def test_no_access_no_watch(self, client, login_as):
        login_as(make_user())
        assert client.get(f"{PAGE}/watch", headers=HX).status_code == 403

    def test_the_log_reloads_on_the_watchers_event(self, client, login_as):
        login_as(make_user(site_admin=True))
        html = client.get(PAGE, headers=HX).get_data(as_text=True)
        assert 'hx-trigger="refresh, du-runs from:body"' in html
        assert "data-refresh-run-log" not in html and "data-run-queued" in html


class TestTheSharedModal:
    """The modal must sit at the page root (base.jinja): inside the swapped page it is covered by
    Bootstrap's backdrop, because the page containers are stacking contexts (.fade-me-in)."""

    @pytest.mark.parametrize("path", ["", "/runs/{id}/compare"])
    def test_a_page_partial_never_carries_the_modal(self, client, login_as, path):
        run = _run(status="held", error=None)
        login_as(make_user(site_admin=True))
        html = client.get(PAGE + path.format(id=run.id), headers=HX).get_data(as_text=True)
        assert 'id="dataUpdatesModal"' not in html
        assert 'data-bs-target="#dataUpdatesModal"' in html

    @pytest.mark.parametrize("path", ["", "/runs/{id}/compare"])
    def test_a_full_page_has_it_once_outside_the_swapped_content(self, client, login_as, path):
        run = _run(status="held", error=None)
        login_as(make_user(site_admin=True))
        html = client.get(PAGE + path.format(id=run.id)).get_data(as_text=True)
        assert html.count('id="dataUpdatesModal"') == 1 and html.count('id="data-updates-modal-content"') == 1
        page_root = 'id="data-updates-compare"' if path else 'id="data-updates"'
        # Beside the site's other root-level modals, before the containers a page is swapped into.
        assert (html.index('id="adjustPermissionsModal"') < html.index('id="dataUpdatesModal"')
                < html.index('id="partial-inclusions"') < html.index(page_root))


def test_nav_link_only_for_visible_users(client, login_as, owner):
    login_as(make_user())
    assert PAGE not in client.get("/", headers=HX).get_data(as_text=True)


@pytest.fixture()
def queued(monkeypatch):
    calls = []
    monkeypatch.setattr("data_viz.data_updates.enqueue_scrape",
                        lambda key, trigger, user_id=None: calls.append(("scrape", key, trigger, user_id)))
    monkeypatch.setattr("data_viz.data_updates.enqueue_upload_processing",
                        lambda run_id, key: calls.append(("process_upload_task", run_id)))
    monkeypatch.setattr("data_viz.data_updates.enqueue_publish",
                        lambda run_id, user_id, key: calls.append(("publish_run_task", run_id, user_id)))
    monkeypatch.setattr("data_viz.data_updates.enqueue_rollback",
                        lambda key, run_id, user_id: calls.append(("rollback_task", key, run_id, user_id)))
    return calls


@pytest.fixture()
def local_store(tmp_path, monkeypatch):
    from data_scraping import storage
    store = storage.LocalStorage(tmp_path / "bucket")
    monkeypatch.setattr("data_viz.data_updates.get_storage", lambda: store)
    return store


class TestRunNow:
    def test_enqueues_manual_scrape(self, client, login_as, queued, monkeypatch):
        # No real registry.SOURCES entry is currently both scheduled-scrape-capable AND onboarded
        # (nationalHealthInfobase has a scrape callable but contract=None until its rollout task
        # lands a FileContract) -- use the fake onboarded+scrape spec tests/scrape_fixtures.py and
        # tests/integration/test_scrape_orchestrator_db.py already share for exactly this shape.
        from tests import scrape_fixtures as fx
        spec = fx.fake_spec()
        monkeypatch.setitem(registry.SOURCES, spec.key, spec)
        admin = login_as(make_user(site_admin=True))
        r = client.post(f"{PAGE}/sources/{spec.key}/run", headers=HX)
        assert r.status_code == 200
        assert queued == [("scrape", spec.key, "manual", admin.id)]

    def test_refuses_not_onboarded_or_upload_only(self, client, login_as, queued):
        login_as(make_user(site_admin=True))
        assert client.post(f"{PAGE}/sources/drugChecking/run", headers=HX).status_code == 400
        assert queued == []


class TestUpload:
    def _post(self, client, key="drugChecking", name="20260908_x.xlsx", body=b"PK\x03\x04data", until="2026-08-13"):
        return client.post(f"{PAGE}/sources/{key}/upload", headers=HX, content_type="multipart/form-data",
                           data={"file": (io.BytesIO(body), name), "data_until": until})

    def test_valid_upload_creates_validating_run_and_enqueues(self, client, login_as, queued, local_store):
        login_as(make_user(site_admin=True))
        r = self._post(client)
        assert r.status_code == 200
        # The answer swaps nothing: it tells the log and the source's row to re-fetch themselves.
        assert "<tbody" not in r.get_data(as_text=True)
        assert "du-runs" in r.headers["HX-Trigger"] and "du-source-drugChecking" in r.headers["HX-Trigger"]
        run = ScrapeRun.query.filter_by(source_key="drugChecking").one()
        assert run.status == "validating" and "/incoming/" in run.s3_key and local_store.exists(run.s3_key)
        assert queued == [("process_upload_task", run.id)]

    def test_wrong_extension_rejected_in_modal(self, client, login_as, queued, local_store):
        # 200, not 422: the vendored htmx 1.9.12 doesn't swap non-2xx responses, so a validation
        # error must come back 200 with HX-Retarget/HX-Reswap pointed at the modal body, or the form's
        # own hx-target="#run-log-body" would just... not update, and the error is never seen.
        login_as(make_user(site_admin=True))
        r = self._post(client, name="data.csv")
        assert r.status_code == 200 and ".xlsx" in r.get_data(as_text=True)
        assert r.headers["HX-Retarget"] == "#data-updates-modal-content"
        assert r.headers["HX-Reswap"] == "innerHTML"
        assert ScrapeRun.query.count() == 0 and queued == []

    def test_missing_date_rejected_in_modal(self, client, login_as, queued, local_store):
        login_as(make_user(site_admin=True))
        r = self._post(client, until="")
        assert r.status_code == 200 and r.headers["HX-Retarget"] == "#data-updates-modal-content"

    def test_a_missing_date_is_read_from_a_file_named_the_pipelines_way(self, client, login_as, queued, local_store):
        login_as(make_user(site_admin=True))
        r = self._post(client, name="20260908_20260813_drugChecking.xlsx", until="")
        assert r.status_code == 200 and "HX-Retarget" not in r.headers
        assert ScrapeRun.query.filter_by(source_key="drugChecking").one().data_until == dt.date(2026, 8, 13)

    def test_a_typed_date_wins_over_the_file_name(self, client, login_as, queued, local_store):
        login_as(make_user(site_admin=True))
        self._post(client, name="20260908_20260813_drugChecking.xlsx", until="2026-08-20")
        assert ScrapeRun.query.filter_by(source_key="drugChecking").one().data_until == dt.date(2026, 8, 20)

    @pytest.mark.parametrize("name, expected", [
        ("20260908_20260813_drugChecking.xlsx", dt.date(2026, 8, 13)),
        ("41_20261027_20260901_bcCoronersReport.xlsx", dt.date(2026, 9, 1)),     # downloaded from the archive
        ("C:\\Users\\me\\20260908_20260813_drugChecking.xlsx", dt.date(2026, 8, 13)),
        ("20260908_x.xlsx", None), ("drug checking cycle 9.xlsx", None), ("", None), (None, None),
        ("20260908_20261340_drugChecking.xlsx", None),                             # not a date
        ("1234567890_20260813_drugChecking.xlsx", None),                           # ten digits are not a date
    ])
    def test_reading_data_until_from_a_file_name(self, name, expected):
        from data_viz.data_updates import until_from_filename
        assert until_from_filename(name) == expected

    def test_the_form_has_somewhere_to_say_where_the_date_came_from(self, client, login_as):
        login_as(make_user(site_admin=True))
        html = client.get(f"{PAGE}/sources/drugChecking/upload", headers=HX).get_data(as_text=True)
        assert 'id="upload-until-hint"' in html and 'aria-describedby="upload-until-hint"' in html

    def test_too_large_rejected_in_modal(self, client, login_as, queued, local_store, app, monkeypatch):
        monkeypatch.setitem(app.config, "SCRAPE_UPLOAD_MAX_BYTES", 10)
        login_as(make_user(site_admin=True))
        r = self._post(client, body=b"x" * 100)
        assert r.status_code == 200 and r.headers["HX-Retarget"] == "#data-updates-modal-content"
        assert "MB upload limit" in r.get_data(as_text=True)
        assert ScrapeRun.query.count() == 0 and queued == []

    def test_storage_failure_shown_in_modal_not_swallowed(self, client, login_as, queued, local_store, monkeypatch, caplog):
        # create_upload_run's own store.put() can fail (e.g. a transient S3 error); it must surface
        # as an in-modal error and be logged, never swallowed as a silent 500 or empty response.
        # The route really calls db.session.rollback(). Under db_session's outer transaction that
        # would wipe the fixture user, so nest the test under a SAVEPOINT first (same harness as
        # fake_env in tests/integration/test_scrape_orchestrator_db.py).
        for conn in db.engines.values():
            conn.begin_nested()
        login_as(make_user(site_admin=True))
        db.session.commit()  # factories only flush; commit (= release the savepoint) so the route's rollback keeps the user

        def boom(*a, **kw):
            raise RuntimeError("put failed")
        monkeypatch.setattr("data_viz.data_updates.orchestrator.create_upload_run", boom)
        with caplog.at_level("ERROR"):
            r = self._post(client)
        assert r.status_code == 200 and r.headers["HX-Retarget"] == "#data-updates-modal-content"
        assert "Upload failed" in r.get_data(as_text=True)
        assert ScrapeRun.query.count() == 0 and queued == []
        assert any("upload of" in rec.getMessage() for rec in caplog.records)

    def test_storage_failure_rolls_back_the_session(self, client, login_as, queued, local_store, monkeypatch):
        # The failed upload's flushed ScrapeRun (or a broken transaction, if the failure was a DB
        # error) must be rolled back before the error modal renders -- its context processors query.
        login_as(make_user(site_admin=True))
        rollbacks = []

        def boom(*a, **kw):
            raise RuntimeError("put failed")
        monkeypatch.setattr("data_viz.data_updates.orchestrator.create_upload_run", boom)
        # Recorder only: a real rollback here would unwind the test's own outer transaction.
        monkeypatch.setattr(db.session, "rollback", lambda: rollbacks.append(True))
        r = self._post(client)
        assert r.status_code == 200 and "Upload failed" in r.get_data(as_text=True)
        assert rollbacks == [True]

    def test_an_upload_that_cannot_be_queued_is_closed_and_said(self, client, login_as, local_store, monkeypatch):
        """The broker is down. The run is already saved as waiting for a worker that will never hear
        of it; it must not sit there for good, and the page must not say the checks are running."""
        from data_viz.database import db as real_db
        for conn in real_db.engines.values():
            conn.begin_nested()          # the route rolls back: keep the fixture user (see fake_env)
        admin = make_user(site_admin=True)
        real_db.session.commit()

        def broker_down(run_id, key):
            raise ConnectionError("redis is down")
        monkeypatch.setattr("data_viz.data_updates.enqueue_upload_processing", broker_down)
        login_as(admin)
        r = self._post(client)
        assert r.headers["HX-Retarget"] == "#data-updates-modal-content"
        assert "could not be started" in r.get_data(as_text=True)
        run = ScrapeRun.query.filter_by(source_key="drugChecking").one()
        assert run.status == "failed" and "could not be queued" in run.error

    def test_owner_cannot_upload(self, client, login_as, owner, queued, local_store):
        login_as(owner)
        assert self._post(client, key="bcDrugSense", name="a.csv").status_code == 403


class TestHistoryUpload:
    """Upload's second mode: a file older than the live version, added to the history."""

    def _live(self, until=dt.date(2026, 7, 31)):
        run = ScrapeRun(source_key="nationalDAS", trigger="upload", status="published", is_active=True,
                        data_until=until, scraped_on=dt.date(2026, 9, 8))
        db.session.add(run); db.session.flush()
        return run

    def _post(self, client, key="nationalDAS", until="2023-01-31", mode="history"):
        return client.post(f"{PAGE}/sources/{key}/upload", headers=HX, content_type="multipart/form-data",
                           data={"file": (io.BytesIO(b"PK\x03\x04data"), "DASCL Data SADLC 01-2023.xlsx"),
                                 "data_until": until, "mode": mode})

    def test_the_form_offers_it_only_where_the_source_takes_history(self, client, login_as):
        login_as(make_user(site_admin=True))
        das = client.get(f"{PAGE}/sources/nationalDAS/upload", headers=HX).get_data(as_text=True)
        assert 'name="mode"' in das and 'value="history"' in das and 'value="current" checked' in das
        other = client.get(f"{PAGE}/sources/drugChecking/upload", headers=HX).get_data(as_text=True)
        assert 'name="mode"' not in other

    def test_it_is_recorded_as_a_history_run(self, client, login_as, queued, local_store):
        self._live()
        login_as(make_user(site_admin=True))
        r = self._post(client)
        assert r.status_code == 200 and "HX-Retarget" not in r.headers
        run = ScrapeRun.query.filter_by(source_key="nationalDAS", status="validating").one()
        assert run.trigger == "history" and run.data_until == dt.date(2023, 1, 31)
        assert queued == [("process_upload_task", run.id)]

    def test_the_normal_mode_is_still_a_normal_upload(self, client, login_as, queued, local_store):
        self._live()
        login_as(make_user(site_admin=True))
        self._post(client, until="2026-08-31", mode="current")
        assert ScrapeRun.query.filter_by(source_key="nationalDAS", status="validating").one().trigger == "upload"

    def test_history_must_be_older_than_the_live_version(self, client, login_as, queued, local_store):
        self._live()
        login_as(make_user(site_admin=True))
        r = self._post(client, until="2026-08-31")
        assert r.headers["HX-Retarget"] == "#data-updates-modal-content"
        html = r.get_data(as_text=True)
        assert "not from a month before the live version" in html and "Jul 31, 2026" in html
        assert 'value="history" checked' in html                 # the form keeps the mode that was chosen
        assert ScrapeRun.query.filter_by(status="validating").count() == 0 and queued == []

    def test_a_file_from_the_live_versions_own_month_is_not_older_data(self, client, login_as, queued, local_store):
        """The ingest replaces by month, so a mid-July file would rewrite the live July."""
        self._live()
        login_as(make_user(site_admin=True))
        r = self._post(client, until="2026-07-15")
        assert r.headers["HX-Retarget"] == "#data-updates-modal-content" and queued == []
        assert "HX-Retarget" not in self._post(client, until="2026-06-30").headers

    def test_with_no_live_version_there_is_no_history_to_add_to(self, client, login_as, queued, local_store):
        login_as(make_user(site_admin=True))
        r = self._post(client)
        assert r.headers["HX-Retarget"] == "#data-updates-modal-content" and ScrapeRun.query.count() == 0

    def test_a_source_that_takes_none_refuses_the_mode(self, client, login_as, queued, local_store):
        login_as(make_user(site_admin=True))
        r = self._post(client, key="drugChecking")
        assert r.headers["HX-Retarget"] == "#data-updates-modal-content"
        assert "only takes its newest data" in r.get_data(as_text=True) and ScrapeRun.query.count() == 0

    def test_publish_says_the_live_version_stays(self, client, login_as):
        self._live()
        held = ScrapeRun(source_key="nationalDAS", trigger="history", status="held", data_until=dt.date(2023, 1, 31))
        db.session.add(held); db.session.flush()
        login_as(make_user(site_admin=True))
        html = client.get(f"{PAGE}/runs/{held.id}/confirm/publish", headers=HX).get_data(as_text=True)
        assert "Add this older file to the data" in html and "live version does not change" in html
        assert "Make this version the live one" not in html and "full replay" not in html

    def test_compare_explains_there_is_nothing_to_set_it_against(self, client, login_as):
        self._live()
        held = ScrapeRun(source_key="nationalDAS", trigger="history", status="held", data_until=dt.date(2023, 1, 31),
                         s3_key="dev/scrapes/nationalDAS/9_20261221_20230131_nationalDAS.xlsx")
        db.session.add(held); db.session.flush()
        login_as(make_user(site_admin=True))
        html = " ".join(client.get(f"{PAGE}/runs/{held.id}/compare", headers=HX).get_data(as_text=True).split())
        assert "uploaded as older data" in html and "live version does not change" in html
        assert f"/runs/{held.id}/compare/site" not in html           # no dry run against the live charts

    def test_history_is_never_the_version_before(self, db_session):
        """Compare sets a published version against the one that was live before it, and a history
        upload never was."""
        from data_viz.data_updates import _compare_base
        runs = [ScrapeRun(source_key="nationalDAS", trigger=trigger, status="published", data_until=until,
                          s3_key=f"k{i}", is_active=(i == 2))
                for i, (trigger, until) in enumerate([("upload", dt.date(2026, 6, 30)), ("history", dt.date(2023, 1, 31)),
                                                      ("upload", dt.date(2026, 7, 31))])]
        for run in runs:
            db.session.add(run); db.session.flush()
        assert _compare_base(runs[2]) == (runs[0], False)

    def test_the_log_names_it(self, client, login_as):
        held = ScrapeRun(source_key="nationalDAS", trigger="history", status="held", data_until=dt.date(2023, 1, 31))
        db.session.add(held); db.session.flush()
        login_as(make_user(site_admin=True))
        assert "Upload (older data)" in client.get(PAGE, headers=HX).get_data(as_text=True)


class TestUploadSizeCapWithCsrf:
    """Regression coverage for the upload cap being dead under CSRF: CSRFProtect's own
    before_request reads request.form (looking for the csrf_token field, even though this test sends
    the token via header) BEFORE the view runs, so the per-request cap must already be raised by then.
    See the _raise_upload_content_length hook in data_viz/__init__.py, registered ahead of
    csrf.init_app(app)."""

    def _csrf_token(self, client):
        page = client.get("/").get_data(as_text=True)   # full page carries the meta tag
        return re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)

    def _post(self, client, token, body, name="20260908_x.xlsx", until="2026-08-13"):
        return client.post(f"{PAGE}/sources/drugChecking/upload", headers={**HX, "X-CSRFToken": token},
                           content_type="multipart/form-data",
                           data={"file": (io.BytesIO(body), name), "data_until": until})

    def test_upload_over_2mb_default_cap_but_under_scrape_cap_is_accepted(
            self, client, login_as, queued, local_store, app, monkeypatch):
        monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
        monkeypatch.setitem(app.config, "SCRAPE_UPLOAD_MAX_BYTES", 25 * 1024 * 1024)
        login_as(make_user(site_admin=True))
        token = self._csrf_token(client)
        body = b"x" * (3 * 1024 * 1024)   # > MAX_CONTENT_LENGTH (2 MB), < SCRAPE_UPLOAD_MAX_BYTES (25 MB)
        r = self._post(client, token, body)
        assert r.status_code == 200
        assert ScrapeRun.query.filter_by(source_key="drugChecking").count() == 1

    def test_upload_over_scrape_cap_is_rejected_in_modal_not_500(
            self, client, login_as, queued, local_store, app, monkeypatch):
        monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
        monkeypatch.setitem(app.config, "SCRAPE_UPLOAD_MAX_BYTES", 3 * 1024 * 1024)
        login_as(make_user(site_admin=True))
        token = self._csrf_token(client)
        body = b"x" * (4 * 1024 * 1024)   # > the (lowered) SCRAPE_UPLOAD_MAX_BYTES cap
        r = self._post(client, token, body)
        assert r.status_code == 200 and r.headers["HX-Retarget"] == "#data-updates-modal-content"
        assert "MB upload limit" in r.get_data(as_text=True)
        assert ScrapeRun.query.count() == 0

    # The raised cap is only for site admins: the hook runs before @require_auth, so without the gate
    # any client (anonymous included -- CSRF tokens come from any page) could make the app parse
    # 25 MB bodies, and the 413 handler would render the upload modal to them.
    def test_non_admin_gets_default_cap_and_plain_413(self, client, login_as, queued, local_store, app, monkeypatch):
        monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
        monkeypatch.setitem(app.config, "SCRAPE_UPLOAD_MAX_BYTES", 25 * 1024 * 1024)
        login_as(make_user())
        token = self._csrf_token(client)
        r = self._post(client, token, b"x" * (3 * 1024 * 1024))
        assert r.status_code == 413 and "HX-Retarget" not in r.headers
        assert ScrapeRun.query.count() == 0

    def test_anonymous_gets_default_cap_and_plain_413(self, client, queued, local_store, app, monkeypatch):
        monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
        monkeypatch.setitem(app.config, "SCRAPE_UPLOAD_MAX_BYTES", 25 * 1024 * 1024)
        token = self._csrf_token(client)
        r = self._post(client, token, b"x" * (3 * 1024 * 1024))
        assert r.status_code == 413 and "HX-Retarget" not in r.headers
        assert ScrapeRun.query.count() == 0


class TestDecisions:
    def test_publish_and_discard_enqueue_only_for_held(self, client, login_as, queued):
        admin = login_as(make_user(site_admin=True))
        held = _run(status="held", error=None)
        assert client.post(f"{PAGE}/runs/{held.id}/publish", headers=HX).status_code == 200
        assert queued == [("publish_run_task", held.id, admin.id)]
        done = _run(status="published", error=None)
        assert client.post(f"{PAGE}/runs/{done.id}/publish", headers=HX).status_code == 409

    def test_discard_is_synchronous(self, client, login_as, queued):
        login_as(make_user(site_admin=True))
        held = _run(status="held", error=None)
        client.post(f"{PAGE}/runs/{held.id}/discard", headers=HX)
        assert held.status == "discarded"

    def test_rollback_requires_candidate(self, client, login_as, queued):
        admin = login_as(make_user(site_admin=True))
        old = _run(status="published", error=None)
        _run(status="published", error=None).is_active = True
        db.session.flush()
        assert client.post(f"{PAGE}/runs/{old.id}/rollback", headers=HX).status_code == 200
        assert queued == [("rollback_task", "bcDrugSense", old.id, admin.id)]
        failed = _run(status="failed")
        assert client.post(f"{PAGE}/runs/{failed.id}/rollback", headers=HX).status_code == 409

    def test_confirm_modal_names_targets(self, client, login_as):
        login_as(make_user(site_admin=True))
        held = _run(status="held", error=None)
        html = client.get(f"{PAGE}/runs/{held.id}/confirm/publish", headers=HX).get_data(as_text=True)
        assert "British Columbia" in html and "british-columbia" not in html

    def test_an_older_version_than_the_live_one_is_not_published(self, client, login_as, queued):
        """Two versions were waiting; the newer one was published. The older one's Publish button is
        still there: the page says why it cannot be used and nothing is queued."""
        login_as(make_user(site_admin=True))
        older = _run(status="held", error=None)
        older.data_until = dt.date(2026, 5, 31)
        live = _run(status="published", error=None)
        live.is_active, live.data_until = True, dt.date(2026, 6, 30)
        db.session.flush()
        modal = " ".join(client.get(f"{PAGE}/runs/{older.id}/confirm/publish", headers=HX).get_data(as_text=True).split())
        assert "This version cannot be published." in modal and "is older than the live version" in modal
        assert "Rebuilds the charts on" not in modal and 'type="submit"' not in modal
        r = client.post(f"{PAGE}/runs/{older.id}/publish", headers=HX)
        assert r.status_code == 200 and "Not published" in r.get_data(as_text=True)
        assert queued == [] and older.status == "held"
        # Discard is still offered, and a roll back's own confirmation is unaffected.
        assert 'type="submit"' in client.get(f"{PAGE}/runs/{older.id}/confirm/discard", headers=HX).get_data(as_text=True)

    def test_the_das_confirmations_say_what_each_action_does_to_the_tables(self, client, login_as):
        login_as(make_user(site_admin=True))
        old = _run(key="nationalDAS", status="published", error=None)
        old.data_until = dt.date(2026, 6, 30)
        live = _run(key="nationalDAS", status="published", error=None)
        live.is_active, live.data_until = True, dt.date(2026, 7, 31)
        held = _run(key="nationalDAS", status="held", error=None)
        held.data_until = dt.date(2026, 8, 31)
        db.session.flush()
        publish = client.get(f"{PAGE}/runs/{held.id}/confirm/publish", headers=HX).get_data(as_text=True)
        assert "added to the data already loaded" in publish and "full replay" not in publish
        rollback = client.get(f"{PAGE}/runs/{old.id}/confirm/rollback", headers=HX).get_data(as_text=True)
        assert "emptied and loaded again from the archive" in rollback

    @pytest.mark.parametrize("who", ["owner", "viewer"])
    def test_only_a_site_admin_can_act(self, client, login_as, owner, queued, local_store, who):
        """Every action route, for a Data Owner of the source (who may read its log) and for a
        signed-in user with no role: refused, nothing queued, nothing changed."""
        held = _run(status="held", error=None)
        old = _run(status="published", error=None)
        _run(status="published", error=None).is_active = True
        db.session.flush()
        login_as(owner if who == "owner" else make_user())
        src, runs = f"{PAGE}/sources/bcDrugSense", f"{PAGE}/runs"
        upload = {"file": (io.BytesIO(b"PK\x03\x04data"), "x.xlsx"), "data_until": "2026-08-31"}
        requests = [
            ("post", f"{src}/run", {}),
            ("get", f"{src}/upload", {}),
            ("post", f"{src}/upload", {"data": upload, "content_type": "multipart/form-data"}),
            ("get", f"{runs}/{held.id}/confirm/publish", {}),
            ("get", f"{runs}/{held.id}/confirm/discard", {}),
            ("get", f"{runs}/{old.id}/confirm/rollback", {}),
            ("post", f"{runs}/{held.id}/publish", {}),
            ("post", f"{runs}/{held.id}/discard", {}),
            ("post", f"{runs}/{old.id}/rollback", {}),
        ]
        for method, path, extra in requests:
            assert getattr(client, method)(path, headers=HX, **extra).status_code == 403, path
        assert queued == [] and held.status == "held"
        assert ScrapeRun.query.filter_by(status="validating").count() == 0

    def test_a_decision_made_on_the_compare_page_goes_back_to_that_sources_log(self, client, login_as, queued):
        login_as(make_user(site_admin=True))
        held = _run(status="held", error=None)
        modal = client.get(f"{PAGE}/runs/{held.id}/confirm/publish?from=compare", headers=HX).get_data(as_text=True)
        assert 'name="from" value="compare"' in modal
        r = client.post(f"{PAGE}/runs/{held.id}/publish", data={"from": "compare"}, headers=HX)
        assert r.headers["HX-Redirect"] == f"{PAGE}?source=bcDrugSense"
        # The flash must survive to the page the browser is sent to, not be spent on this response.
        assert "flashed-messages-container" not in r.get_data(as_text=True)
        other = _run(status="held", error=None)
        r = client.post(f"{PAGE}/runs/{other.id}/discard", data={"from": "compare"}, headers=HX)
        assert r.headers["HX-Redirect"] == f"{PAGE}?source=bcDrugSense" and other.status == "discarded"


class TestRestrictedSource:
    """A source under a data sharing agreement (drug checking): a site admin outside the agreement
    must not see its runs or act on it here -- the run log carries row counts, check messages and
    tracebacks about the data. Membership of a group that holds the source is what lets them in."""
    KEY = "drugChecking"

    @pytest.fixture()
    def restricted(self, db_session):
        source, group = make_restricted_source(name=registry.get_source(self.KEY).data_source_name)
        return source, group

    def _member_admin(self, group):
        admin = make_user(site_admin=True)
        add_membership(admin, group)
        return admin

    def test_outside_admin_does_not_see_the_source_or_its_runs(self, client, login_as, restricted):
        _run(key=self.KEY, error="Traceback: 4812 samples")
        _run(key="bcDrugSense", error="Traceback: other source")
        login_as(make_user(site_admin=True))
        page = client.get(PAGE, headers=HX).get_data(as_text=True)
        assert registry.get_source(self.KEY).label not in page
        assert registry.get_source("bcDrugSense").label in page          # everything else is unchanged
        assert 'name="field" value="auto_publish"' in page
        runs = client.get(f"{PAGE}/runs", headers=HX).get_data(as_text=True)
        assert "4812 samples" not in runs and "other source" in runs
        assert f'value="{self.KEY}"' not in page                          # not in the source filter either

    def test_the_watcher_tells_an_outside_admin_nothing_about_it(self, client, login_as, restricted):
        login_as(make_user(site_admin=True))
        page = client.get(PAGE, headers=HX).get_data(as_text=True)
        state = re.search(r'"state": "([^"]*)"', page).group(1)
        _run(key=self.KEY, status="running", error=None)                  # a run of the hidden source starts
        r = client.get(f"{PAGE}/watch", query_string={"state": state}, headers=HX)
        assert r.status_code == 204 and self.KEY not in r.headers.get("HX-Trigger", "")
        assert client.get(f"{PAGE}/sources/{self.KEY}/row", headers=HX).status_code == 403

    def test_outside_admin_cannot_open_one_of_its_runs(self, client, login_as, restricted):
        run = _run(key=self.KEY, error="Traceback: 4812 samples")
        login_as(make_user(site_admin=True))
        assert client.get(f"{PAGE}/runs/{run.id}", headers=HX).status_code == 403

    def test_outside_admin_cannot_act_on_the_source(self, client, login_as, restricted, queued, local_store):
        login_as(make_user(site_admin=True))
        base = f"{PAGE}/sources/{self.KEY}"
        assert client.post(f"{base}/settings", data={"field": "auto_publish", "value": "1"}, headers=HX).status_code == 403
        assert client.post(f"{base}/run", headers=HX).status_code == 403
        assert client.get(f"{base}/upload", headers=HX).status_code == 403
        upload = client.post(f"{base}/upload", headers=HX, content_type="multipart/form-data",
                             data={"data_until": "2026-08-13", "file": (io.BytesIO(b"x"), "f.xlsx")})
        assert upload.status_code == 403
        assert queued == [] and ScrapeRun.query.filter_by(source_key=self.KEY).count() == 0
        assert orchestrator.settings_for(self.KEY).auto_publish is False

    def test_outside_admin_cannot_decide_its_runs(self, client, login_as, restricted, queued):
        held = _run(key=self.KEY, status="held", error=None)
        old = _run(key=self.KEY, status="published", error=None)
        _run(key=self.KEY, status="published", error=None).is_active = True
        db.session.flush()
        login_as(make_user(site_admin=True))
        for action in ("publish", "discard"):
            assert client.post(f"{PAGE}/runs/{held.id}/{action}", headers=HX).status_code == 403
            assert client.get(f"{PAGE}/runs/{held.id}/confirm/{action}", headers=HX).status_code == 403
        assert client.post(f"{PAGE}/runs/{old.id}/rollback", headers=HX).status_code == 403
        assert queued == [] and held.status == "held"

    def test_admin_in_the_holding_group_keeps_everything(self, client, login_as, restricted, queued):
        _, group = restricted
        _run(key=self.KEY, error="Traceback: 4812 samples")
        held = _run(key=self.KEY, status="held", error=None)
        admin = login_as(self._member_admin(group))
        page = client.get(PAGE, headers=HX).get_data(as_text=True)
        assert registry.get_source(self.KEY).label in page
        assert "4812 samples" in client.get(f"{PAGE}/runs", headers=HX).get_data(as_text=True)
        assert client.post(f"{PAGE}/sources/{self.KEY}/settings", data={"field": "auto_publish", "value": "1"},
                           headers=HX).status_code == 200
        assert client.post(f"{PAGE}/runs/{held.id}/publish", headers=HX).status_code == 200
        assert queued == [("publish_run_task", held.id, admin.id)]

    def test_outside_admin_still_has_the_page_and_the_nav_link(self, client, login_as, restricted):
        login_as(make_user(site_admin=True))
        assert PAGE in client.get("/").get_data(as_text=True)            # full page: the menu is rendered
        assert client.get(PAGE, headers=HX).status_code == 200

    def test_an_unrestricted_source_with_the_same_setup_is_untouched(self, client, login_as):
        # no agreement in play: a site admin sees and controls every source, as before
        source = make_data_source(name=registry.get_source(self.KEY).data_source_name)
        grant_data_source(make_group(), source)
        _run(key=self.KEY, error="Traceback: 4812 samples")
        login_as(make_user(site_admin=True))
        assert registry.get_source(self.KEY).label in client.get(PAGE, headers=HX).get_data(as_text=True)
        assert "4812 samples" in client.get(f"{PAGE}/runs", headers=HX).get_data(as_text=True)


# ---------------------------------------------------------------------------------------------
# Compare + download
# ---------------------------------------------------------------------------------------------

from tests import scrape_fixtures as fx


@pytest.fixture()
def versions(db_session, tmp_path, monkeypatch, local_store):
    """A fake source with a live version and a held one whose file revises a settled value, a
    recent one, and adds a period."""
    spec = fx.fake_spec()
    monkeypatch.setitem(registry.SOURCES, spec.key, spec)

    def run_with(name, rows, **fields):
        run = ScrapeRun(source_key=spec.key, trigger="manual", scraped_on=dt.date(2026, 1, 5),
                        data_until=dt.date(2025, 12, 31), **fields)
        db.session.add(run); db.session.flush()
        run.s3_key = f"dev/scrapes/{spec.key}/{run.id}_20260105_20251231_{spec.key}.csv"
        local_store.put(fx.write_csv(tmp_path / name, rows), run.s3_key)
        db.session.flush()
        return run

    live_rows = [{"Region": r, "Year": y, "Value": v} for r, y, v in
                 (("Alberta", "2022", 10), ("Alberta", "2023", 20), ("Alberta", "2024", 30), ("=cmd()", "2022", 1))]
    new_rows = [{"Region": r, "Year": y, "Value": v} for r, y, v in
                (("Alberta", "2022", 12), ("Alberta", "2023", 20), ("Alberta", "2024", 33), ("Alberta", "2025", 40),
                 ("=cmd()", "2022", 2))]
    live = run_with("live.csv", live_rows, status="published", is_active=True)
    held = run_with("held.csv", new_rows, status="held")
    return type("Versions", (), {"spec": spec, "live": live, "held": held, "run_with": staticmethod(run_with)})


class TestCompare:
    def test_lists_what_changed_and_explains_settled(self, client, login_as, versions):
        login_as(make_user(site_admin=True))
        html = " ".join(client.get(f"{PAGE}/runs/{versions.held.id}/compare", headers=HX).get_data(as_text=True).split())
        assert "Compare versions: Fake Source" in html
        assert "The live version" in html and f"Run #{versions.live.id}" in html
        assert "<strong>2</strong> of 3 values (66.7%)" in html           # settled: Alberta 2022 and =cmd() 2022
        assert "A <strong>settled</strong> value is one in a period older than the newest 1" in html
        assert "<strong>1</strong> (2025)" in html                         # the new period, counted not listed
        assert "+2 (+20.0%)" in html and "+3 (+10.0%)" in html
        # Settled and recent changes are listed separately, opening on the settled ones.
        assert 'data-settled="1"' in html and 'data-settled="0"' in html
        assert 'data-show="settled"' in html
        assert "In settled periods · 2" in html and "In recent periods · 1" in html
        assert f'hx-get="{PAGE}/runs/{versions.held.id}/compare/site"' in html   # the site half loads itself
        assert "Publish this version" in html

    def test_with_only_recent_changes_the_list_opens_on_them(self, client, login_as, versions, local_store, tmp_path):
        login_as(make_user(site_admin=True))
        rows = [{"Region": "Alberta", "Year": y, "Value": v} for y, v in (("2022", 10), ("2023", 20), ("2024", 31))]
        rows.append({"Region": "=cmd()", "Year": "2022", "Value": 1})
        run = versions.run_with("recent.csv", rows, status="held")
        html = " ".join(client.get(f"{PAGE}/runs/{run.id}/compare", headers=HX).get_data(as_text=True).split())
        assert 'data-show="recent"' in html
        assert re.search(r'data-changes-show="settled"[^>]*disabled[^>]*>In settled periods · 0<', html)

    def test_a_published_version_is_compared_with_the_one_before_it(self, client, login_as, versions):
        login_as(make_user(site_admin=True))
        # The first version ever published has nothing before it: the page shows the file itself.
        html = client.get(f"{PAGE}/runs/{versions.live.id}/compare", headers=HX).get_data(as_text=True)
        assert "First version: Fake Source" in html and "Nothing earlier" in html and "compare/site" not in html
        versions.held.status, versions.held.is_active, versions.live.is_active = "published", False, False
        db.session.flush(); versions.held.is_active = True; db.session.flush()
        html = client.get(f"{PAGE}/runs/{versions.held.id}/compare", headers=HX).get_data(as_text=True)
        assert "The version published before it" in html and "compare/site" not in html
        assert "Publish this version" not in html

    def test_after_a_roll_back_the_version_before_is_the_one_that_was_live(self, client, login_as, versions):
        """A, then B (withdrawn by a roll back to A), then C. C replaced A: comparing C with B would
        describe changes the site never showed."""
        from data_viz.data_updates import _compare_base
        t = dt.datetime(2026, 10, 1)
        a = versions.live
        a.finished_at, a.is_active = t, False
        b = versions.held
        b.status, b.finished_at = "published", t + dt.timedelta(days=1)
        db.session.add(ScrapeRun(source_key=versions.spec.key, trigger="rollback", status="published",
                                 rollback_of_run_id=a.id, finished_at=t + dt.timedelta(days=2)))
        db.session.flush()
        c = versions.run_with("c.csv", [{"Region": "Alberta", "Year": "2022", "Value": 11}], status="published",
                              is_active=True, finished_at=t + dt.timedelta(days=3))
        assert _compare_base(c) == (a, False)
        assert _compare_base(b) == (a, False) and _compare_base(a) == (None, False)

    def test_an_archive_that_cannot_be_reached_is_not_called_an_unreadable_file(self, client, login_as, versions, local_store, monkeypatch):
        login_as(make_user(site_admin=True))

        def down(key, dest):
            raise ConnectionError("s3 unreachable")
        monkeypatch.setattr(local_store, "get_to", down)
        html = client.get(f"{PAGE}/runs/{versions.held.id}/compare", headers=HX).get_data(as_text=True)
        assert "could not be fetched from the archive" in html and "could not be read side by side" not in html
        r = client.get(f"{PAGE}/runs/{versions.held.id}/compare/changes.csv")
        assert r.status_code == 302                      # a message and the page, not a 500 or an empty file

    def test_a_run_without_a_file_or_a_broken_file_is_explained_not_a_500(self, client, login_as, versions, local_store, tmp_path):
        login_as(make_user(site_admin=True))
        failed = ScrapeRun(source_key=versions.spec.key, trigger="manual", status="failed")
        db.session.add(failed); db.session.flush()
        assert "no file to compare" in client.get(f"{PAGE}/runs/{failed.id}/compare", headers=HX).get_data(as_text=True)
        (tmp_path / "junk.csv").write_bytes(b"\x00\x01 not,a\n\"csv")
        junk = ScrapeRun(source_key=versions.spec.key, trigger="upload", status="rejected", s3_key="dev/rejected/junk.csv")
        db.session.add(junk); db.session.flush()
        local_store.put(str(tmp_path / "junk.csv"), junk.s3_key)
        r = client.get(f"{PAGE}/runs/{junk.id}/compare", headers=HX)
        assert r.status_code == 200 and "could not be read side by side" in r.get_data(as_text=True)

    def test_the_same_file_twice_says_so(self, client, login_as, versions):
        login_as(make_user(site_admin=True))
        versions.held.content_hash = versions.live.content_hash = "abc"
        db.session.flush()
        assert "the same file" in client.get(f"{PAGE}/runs/{versions.held.id}/compare", headers=HX).get_data(as_text=True)

    def test_site_half_renders_the_dry_run(self, client, login_as, versions, monkeypatch):
        login_as(make_user(site_admin=True))
        effect = {"pages": [{"label": "Ontario", "url": "/v1/province/ontario", "changed": 2, "added": 1, "removed": 0,
                             "charts": [{"name": "Deaths <by> year", "changed": 2, "added": 1,
                                         "examples": [{"what": "Ontario · 2024", "old": "2", "new": "5", "difference": "+3"}]}]}],
                  "unchanged": ["Alberta"], "removed_examples": [], "note": None}
        seen = {}
        def fake(spec, run, store, active_run):
            seen["args"] = (spec.key, run.id)
            return effect
        monkeypatch.setattr("data_viz.data_updates.compare_mod.site_effect", fake)
        html = " ".join(client.get(f"{PAGE}/runs/{versions.held.id}/compare/site", headers=HX).get_data(as_text=True).split())
        assert seen["args"] == (versions.spec.key, versions.held.id)
        assert "<strong>1</strong> page would change" in html and "No change on Alberta" in html
        assert "Deaths &lt;by&gt; year" in html and "2 → <strong>5</strong>" in html
        assert 'href="/v1/province/ontario"' in html

    def test_site_half_shows_why_the_charts_could_not_be_built(self, client, login_as, versions, monkeypatch):
        # The route rolls the session back after a failed dry run. Nest under a SAVEPOINT and commit
        # the fixture rows, so that only undoes the dry run (see fake_env in the orchestrator tests).
        for conn in db.engines.values():
            conn.begin_nested()
        login_as(make_user(site_admin=True))
        db.session.commit()
        def boom(*a, **kw):
            raise KeyError("Value")
        monkeypatch.setattr("data_viz.data_updates.compare_mod.site_effect", boom)
        r = client.get(f"{PAGE}/runs/{versions.held.id}/compare/site", headers=HX)
        assert r.status_code == 200 and "Could not be built" in r.get_data(as_text=True)
        assert "KeyError" in r.get_data(as_text=True)

    def test_site_half_is_only_for_a_version_compared_with_the_live_one(self, client, login_as, versions):
        login_as(make_user(site_admin=True))
        assert client.get(f"{PAGE}/runs/{versions.live.id}/compare/site", headers=HX).status_code == 404

    def test_a_first_version_is_reviewed_by_what_the_file_holds(self, client, login_as, versions):
        """Nothing live to compare a held first version with: the page shows its tables and first
        rows, loads the charts it would fill, and still offers Publish and Discard."""
        login_as(make_user(site_admin=True))
        db.session.delete(versions.live); db.session.flush()
        html = " ".join(client.get(f"{PAGE}/runs/{versions.held.id}/compare", headers=HX).get_data(as_text=True).split())
        assert "First version: Fake Source" in html and "nothing to compare it with" in html
        assert "Publish this version" in html and "There is no earlier version" not in html
        assert "What the pipeline reads from this file" in html
        assert "2022 to 2025 <span class=\"text-body-secondary\">(4)</span>" in html      # the periods it covers
        assert "<th scope=\"col\" class=\"text-end\">2025</th>" in html and ">40</td>" in html   # its first rows
        assert "=cmd()" in html                                                        # shown as text, escaped by Jinja
        assert f'hx-get="{PAGE}/runs/{versions.held.id}/compare/site"' in html
        # The row in the log says Review, not Compare, while the source has no live version.
        row = client.get(f"{PAGE}/runs/{versions.held.id}", headers=HX).get_data(as_text=True)
        assert ">Review</a>" in row and "Review this version" in row and "Compare with the live version" not in row

    def test_a_first_versions_site_half_lists_every_chart_it_feeds(self, client, login_as, versions, monkeypatch):
        login_as(make_user(site_admin=True))
        db.session.delete(versions.live); db.session.flush()
        effect = {"pages": [], "unchanged": ["Ontario"], "removed_examples": [], "note": None,
                  "feeds": [{"label": "Ontario", "url": "/v1/province/ontario",
                             "charts": [{"name": "Deaths by year", "values": 12}, {"name": "Deaths by age", "values": 30}]}]}
        monkeypatch.setattr("data_viz.data_updates.compare_mod.site_effect", lambda *a, **kw: effect)
        html = " ".join(client.get(f"{PAGE}/runs/{versions.held.id}/compare/site", headers=HX).get_data(as_text=True).split())
        assert "feeds <strong>2</strong> charts on <strong>1</strong> page" in html
        assert "Deaths by age" in html and ">30</td>" in html and 'href="/v1/province/ontario"' in html
        assert "Against what the site shows now" in html and "No change" in html

    def test_a_first_version_that_cannot_be_read_says_so(self, client, login_as, versions, monkeypatch):
        login_as(make_user(site_admin=True))
        db.session.delete(versions.live); db.session.flush()
        def boom(*a, **kw):
            raise ValueError("bad file")
        monkeypatch.setattr("data_viz.data_updates.compare_mod.file_summary", boom)
        r = client.get(f"{PAGE}/runs/{versions.held.id}/compare", headers=HX)
        assert r.status_code == 200 and "This file could not be read" in r.get_data(as_text=True)

    def test_csv_has_every_change_and_cannot_run_as_a_formula(self, client, login_as, versions):
        login_as(make_user(site_admin=True))
        r = client.get(f"{PAGE}/runs/{versions.held.id}/compare/changes.csv")
        assert r.status_code == 200 and r.mimetype == "text/csv"
        assert "attachment" in r.headers["Content-Disposition"] and f"run{versions.held.id}_vs_run{versions.live.id}" in r.headers["Content-Disposition"]
        lines = r.get_data(as_text=True).lstrip("\ufeff").splitlines()
        assert lines[0].startswith("table,row,period,")
        assert len(lines) == 4                                             # header + three changed values
        assert any(",'=cmd()," in line for line in lines)                  # a label that looks like a formula
        assert any(line.endswith("+2 (+20.0%),changed,settled") for line in lines)

    @pytest.mark.parametrize("path", ["compare", "compare/site", "compare/changes.csv", "download"])
    def test_site_admins_only(self, client, login_as, owner, versions, path):
        login_as(owner)
        assert client.get(f"{PAGE}/runs/{versions.held.id}/{path}", headers=HX).status_code == 403

    @pytest.mark.parametrize("path", ["compare", "compare/site", "compare/changes.csv", "download"])
    def test_unknown_run_is_a_plain_404(self, client, login_as, path):
        login_as(make_user(site_admin=True))
        r = client.get(f"{PAGE}/runs/999999/{path}", headers=HX)
        # Answered directly (the site's not-found handler would redirect). Nothing of the page is
        # in the body; an HTMX response may still carry the out-of-band <title>.
        assert r.status_code == 404 and b"<div" not in r.get_data() and b"<table" not in r.get_data()


class TestDownload:
    def test_admin_gets_the_archived_file_unchanged_and_it_is_logged(self, client, login_as, versions, local_store, tmp_path):
        admin = login_as(make_user(site_admin=True))
        r = client.get(f"{PAGE}/runs/{versions.held.id}/download")
        assert r.status_code == 200
        assert r.get_data() == (tmp_path / "held.csv").read_bytes()
        name = f"{versions.held.id}_20260105_20251231_fakeSource.csv"
        assert r.headers["Content-Disposition"] == f"attachment; filename={name}"
        row = UserActivity.query.filter_by(user_id=admin.id, activity_type="scrape_file_downloaded").one()
        assert row.activity_target_id == versions.held.id and name in row.details

    def test_a_run_of_a_source_no_longer_registered_is_a_404(self, client, login_as, versions, monkeypatch):
        """The restricted-source rule is matched through the registry: a key the registry does not
        know cannot be checked, so its file is not handed out."""
        login_as(make_user(site_admin=True))
        monkeypatch.delitem(registry.SOURCES, versions.spec.key)
        assert client.get(f"{PAGE}/runs/{versions.live.id}/download").status_code == 404

    def test_a_run_with_no_file_is_a_404(self, client, login_as, versions):
        login_as(make_user(site_admin=True))
        run = _run(key=versions.spec.key, status="failed")
        assert client.get(f"{PAGE}/runs/{run.id}/download").status_code == 404

    def test_a_file_missing_from_the_archive_is_a_message_not_a_500(self, client, login_as, versions, caplog):
        login_as(make_user(site_admin=True))
        versions.held.s3_key = "dev/scrapes/fakeSource/gone.csv"
        db.session.flush()
        r = client.get(f"{PAGE}/runs/{versions.held.id}/download")
        assert r.status_code == 302 and "source=fakeSource" in r.location
        assert UserActivity.query.filter_by(activity_type="scrape_file_downloaded").count() == 0

    def test_details_offer_compare_and_download_to_admins_only(self, client, login_as, owner, versions):
        login_as(make_user(site_admin=True))
        html = client.get(f"{PAGE}/runs/{versions.held.id}", headers=HX).get_data(as_text=True)
        assert f'href="{PAGE}/runs/{versions.held.id}/download"' in html
        assert f'href="{PAGE}/runs/{versions.held.id}/compare"' in html


class TestRestrictedSourceFiles:
    """Compare and download show a source's values: an admin outside its agreement gets neither."""
    KEY = "drugChecking"

    @pytest.mark.parametrize("path", ["compare", "compare/site", "compare/changes.csv", "download"])
    def test_outside_admin_is_refused_and_a_member_admin_is_not(self, client, login_as, local_store, tmp_path, path):
        source, group = make_restricted_source(name=registry.get_source(self.KEY).data_source_name)
        run = ScrapeRun(source_key=self.KEY, trigger="upload", status="held", s3_key="dev/scrapes/drugChecking/1_x.xlsx")
        db.session.add(run); db.session.flush()
        (tmp_path / "x.xlsx").write_bytes(b"PK")
        local_store.put(str(tmp_path / "x.xlsx"), run.s3_key)
        login_as(make_user(site_admin=True))
        assert client.get(f"{PAGE}/runs/{run.id}/{path}", headers=HX).status_code == 403
        member = make_user(site_admin=True)
        add_membership(member, group)
        login_as(member)
        assert client.get(f"{PAGE}/runs/{run.id}/{path}", headers=HX).status_code != 403
