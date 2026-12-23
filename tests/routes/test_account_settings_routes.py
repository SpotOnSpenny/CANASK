"""The account page's self-service options: change your password, your username and your email
(the email only after confirming a link sent to the NEW address), and see your recent sign-ins."""
import re
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from bcrypt import checkpw
from flask import current_app

from sqlalchemy.exc import IntegrityError, OperationalError

from data_viz.auth.auth import (ACCOUNT_TABS, _about, _account_activity_label,
                                deliver_email_change_confirmation)
from data_viz.database import db
from data_viz.database.models import PasswordResets, User, UserActivity

from tests.factories import TEST_PASSWORD, make_password_reset, make_user, unique

HX = {"HX-Request": "true"}
NEW_PASSWORD = "Another-strong-pw2?"
CONFIRM_URL = "/v1/account/confirm-email"


def _password_is(user, password):
    return checkpw(password.encode("utf-8"), user.password_hash.encode("utf-8"))


def _activity(user, activity_type):
    return UserActivity.query.filter_by(user_id=user.id, activity_type=activity_type).all()


def _fail_next_commit(monkeypatch, error):
    """Make the next db.session.commit() raise `error`, once. The route answers a failed commit
    with a rollback, which must land on a SAVEPOINT, not on the db_session fixture's outer
    transaction (that would take the test's user with it): commit the fixture rows first, then
    open a savepoint on every bound connection for the request's session to join."""
    real_commit = db.session.commit
    real_commit()
    for connection in db.engines.values():
        connection.begin_nested()

    def commit():
        monkeypatch.setattr(db.session, "commit", real_commit)
        raise error

    monkeypatch.setattr(db.session, "commit", commit)


def _reset_link_still_works(client, reset):
    """Whether a password-reset link is still accepted, tried from a signed-out browser."""
    with client.session_transaction() as sess:
        sess.clear()
    client.get(f"/v1/reset-password/{reset.token}")
    return client.get("/v1/reset-password").status_code == 200


class TestTabs:
    def test_all_four_options_are_offered(self, client, db_session, login_as):
        login_as(make_user())
        body = client.get("/v1/account", headers=HX).get_data(as_text=True)
        for url in ("/v1/account", "/v1/account/starting-charts", "/v1/account/password",
                    "/v1/account/sign-ins"):
            assert f'hx-get="{url}"' in body

    def test_password_tab_has_the_form(self, client, db_session, login_as):
        login_as(make_user())
        body = client.get("/v1/account/password", headers=HX).get_data(as_text=True)
        assert 'hx-post="/v1/account/password"' in body
        assert 'name="current_password"' in body

    def test_account_info_has_the_username_and_email_forms(self, client, db_session, login_as):
        login_as(make_user())
        body = client.get("/v1/account", headers=HX).get_data(as_text=True)
        assert 'hx-post="/v1/account/username"' in body
        assert 'hx-post="/v1/account/email"' in body

    def test_every_tab_opens_on_its_own_partial(self, client, db_session, app, login_as):
        """A tab's partial comes from its ACCOUNT_TABS entry; a tab without one must fail here,
        not quietly render Account info."""
        login_as(make_user())
        markers = {"info": 'hx-post="/v1/account/username"',
                   "starting-charts": 'id="starting-charts-section"',
                   "notifications": 'id="account-tab-notifications"',
                   "password": 'hx-post="/v1/account/password"',
                   "sign-ins": "No recent activity"}
        assert set(markers) == {key for key, _, _ in ACCOUNT_TABS}
        for key, _, partial in ACCOUNT_TABS:
            app.jinja_env.get_template(partial)
            url = "/v1/account" if key == "info" else f"/v1/account/{key}"
            body = client.get(url, headers=HX).get_data(as_text=True)
            assert markers[key] in body, key
            for other, marker in markers.items():
                if other != key:
                    assert marker not in body, (key, other)

    def test_unknown_tab_goes_to_the_first(self, client, db_session, login_as):
        login_as(make_user())
        response = client.get("/v1/account/nonsense")
        assert response.status_code == 302 and response.headers["Location"].endswith("/v1/account")

    def test_form_errors_the_page_cannot_swap_in_are_flashed(self, client, db_session, login_as):
        """The forms are rate limited and htmx does not swap a 429/500 body: main.js turns one
        into a flash for anything inside [data-hx-flash-errors]."""
        login_as(make_user())
        body = client.get("/v1/account", headers=HX).get_data(as_text=True)
        assert 'id="account-div" class="container py-4" data-hx-flash-errors' in body


class TestChangePassword:
    def _post(self, client, **fields):
        data = {"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD,
                "confirm_password": NEW_PASSWORD}
        data.update(fields)
        return client.post("/v1/account/password", data=data, headers=HX)

    def test_changes_the_password(self, client, db_session, login_as):
        user = login_as(make_user())
        response = self._post(client)
        assert response.status_code == 200
        assert _password_is(user, NEW_PASSWORD)
        assert "password has been changed" in response.get_data(as_text=True)

    def test_this_session_stays_signed_in(self, client, db_session, login_as):
        login_as(make_user())
        self._post(client)
        assert client.get("/v1/account", headers=HX).status_code == 200

    def test_other_sessions_are_signed_out(self, client, db_session, login_as):
        user = login_as(make_user())
        stale_session_id = user.get_id()
        self._post(client)
        assert user.get_id() != stale_session_id

    def test_wrong_current_password_changes_nothing(self, client, db_session, login_as):
        user = login_as(make_user())
        response = self._post(client, current_password="Not-my-password-1!")
        assert _password_is(user, TEST_PASSWORD)
        assert "current password is incorrect" in response.get_data(as_text=True)

    def test_wrong_current_password_counts_as_a_failed_sign_in(self, client, db_session,
                                                               login_as):
        user = login_as(make_user())
        self._post(client, current_password="Not-my-password-1!")
        rows = _activity(user, "authentication attempt")
        assert len(rows) == 1 and rows[0].details.startswith("Failed login")

    def test_overlong_current_password_is_just_a_wrong_password(self, client, db_session, login_as):
        """bcrypt raises for input over 72 bytes; that must not be a 500 with nothing logged."""
        user = login_as(make_user())
        response = self._post(client, current_password="x" * 100)
        assert response.status_code == 200
        assert "current password is incorrect" in response.get_data(as_text=True)
        assert _password_is(user, TEST_PASSWORD)
        assert _activity(user, "authentication attempt")[0].details.startswith("Failed login")

    def test_a_pending_reset_link_dies_with_the_change(self, client, db_session, login_as):
        """A reset link sitting in a mailbox is a way in for whoever reads that mailbox.
        Changing the password is how its owner shuts them out."""
        user = login_as(make_user())
        reset = make_password_reset(user)
        self._post(client)
        assert _password_is(user, NEW_PASSWORD)
        assert reset.used_at is not None
        assert not _reset_link_still_works(client, reset)

    def test_a_reset_link_survives_a_refused_change(self, client, db_session, login_as):
        user = login_as(make_user())
        reset = make_password_reset(user)
        self._post(client, current_password="Not-my-password-1!")
        assert reset.used_at is None

    def test_someone_elses_reset_link_is_untouched(self, client, db_session, login_as):
        other_reset = make_password_reset(make_user())
        login_as(make_user())
        self._post(client)
        assert other_reset.used_at is None

    def test_too_many_wrong_guesses_locks_the_form(self, client, db_session, login_as,
                                                   monkeypatch):
        monkeypatch.setitem(current_app.config, "LOGIN_LOCKOUT_THRESHOLD", 2)
        user = login_as(make_user())
        for _ in range(2):
            self._post(client, current_password="Not-my-password-1!")
        response = self._post(client)                       # the right password, but locked
        assert _password_is(user, TEST_PASSWORD)
        assert "Too many failed attempts" in response.get_data(as_text=True)

    def test_mismatched_confirmation_changes_nothing(self, client, db_session, login_as):
        user = login_as(make_user())
        response = self._post(client, confirm_password="Different-strong-pw3!")
        assert _password_is(user, TEST_PASSWORD)
        assert "do not match" in response.get_data(as_text=True)

    def test_weak_new_password_is_refused(self, client, db_session, login_as):
        user = login_as(make_user())
        response = self._post(client, new_password="short", confirm_password="short")
        assert _password_is(user, TEST_PASSWORD)
        assert "at least 12 characters" in response.get_data(as_text=True)

    def test_same_password_again_is_refused(self, client, db_session, login_as):
        user = login_as(make_user())
        response = self._post(client, new_password=TEST_PASSWORD, confirm_password=TEST_PASSWORD)
        assert "different from your current" in response.get_data(as_text=True)
        assert _activity(user, "password reset") == []

    def test_change_is_logged(self, client, db_session, login_as):
        user = login_as(make_user())
        self._post(client)
        (row,) = _activity(user, "password reset")
        assert "changed" in row.details.lower()

    def test_anonymous_is_sent_to_login(self, client, db_session):
        response = self._post(client)
        assert response.status_code == 302 and "/login" in response.headers["Location"]


class TestChangeUsername:
    def _post(self, client, username):
        return client.post("/v1/account/username", data={"username": username}, headers=HX)

    def test_changes_the_username(self, client, db_session, login_as):
        user = login_as(make_user())
        new = unique("renamed")
        body = self._post(client, new).get_data(as_text=True)
        assert user.username == new
        assert new in body

    def test_change_is_logged_with_both_names(self, client, db_session, login_as):
        user = login_as(make_user())
        old, new = user.username, unique("renamed")
        self._post(client, new)
        (row,) = _activity(user, "username_changed")
        assert old in row.details and new in row.details

    def test_name_taken_by_someone_else_is_refused(self, client, db_session, login_as):
        other = make_user(username=unique("Taken"))
        user = login_as(make_user())
        old = user.username
        body = self._post(client, other.username.lower()).get_data(as_text=True)   # case-insensitive
        assert user.username == old
        assert "already taken" in body

    def test_losing_a_race_for_the_name_says_taken(self, client, db_session, login_as,
                                                   monkeypatch):
        """Two people can pass the "is it free?" check at once; the unique index decides."""
        user = login_as(make_user())
        old = user.username
        _fail_next_commit(monkeypatch, IntegrityError("UPDATE users", {}, Exception("uq_users_username_lower")))
        body = self._post(client, unique("wanted")).get_data(as_text=True)
        assert "already taken" in body
        assert user.username == old

    def test_a_database_failure_is_not_reported_as_a_taken_name(self, client, db_session, login_as,
                                                                monkeypatch):
        user = login_as(make_user())
        old = user.username
        _fail_next_commit(monkeypatch, OperationalError("UPDATE users", {}, Exception("connection lost")))
        body = self._post(client, unique("wanted")).get_data(as_text=True)
        assert "already taken" not in body
        assert "couldn&#39;t change your username just now" in body
        assert user.username == old
        assert _activity(user, "username_changed") == []

    def test_changing_only_the_case_of_your_own_name_is_allowed(self, client, db_session,
                                                                login_as):
        user = login_as(make_user(username=unique("casey")))
        new = user.username.upper()
        self._post(client, new)
        assert user.username == new

    def test_invalid_name_is_refused(self, client, db_session, login_as):
        user = login_as(make_user())
        old = user.username
        body = self._post(client, "no spaces allowed").get_data(as_text=True)
        assert user.username == old
        assert "3-30 characters" in body

    def test_same_name_changes_nothing(self, client, db_session, login_as):
        user = login_as(make_user())
        self._post(client, user.username)
        assert _activity(user, "username_changed") == []

    def test_anonymous_is_sent_to_login(self, client, db_session):
        response = self._post(client, "whoever")
        assert response.status_code == 302 and "/login" in response.headers["Location"]


class TestUsernameChangeLimit:
    """A cap on how often one account may change its username (USERNAME_CHANGE_LIMIT per
    USERNAME_CHANGE_WINDOW, default 2 per 24 hours): enough to fix a typo, not enough to cycle
    through names. Only changes that went through count."""

    def _post(self, client, username):
        return client.post("/v1/account/username", data={"username": username}, headers=HX)

    def _backdate(self, user, hours):
        """Make every username change so far look `hours` old."""
        for row in _activity(user, "username_changed"):
            row.timestamp = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
        db.session.flush()

    def test_second_change_the_same_day_is_allowed(self, client, db_session, login_as):
        user = login_as(make_user())
        self._post(client, unique("first"))
        second = unique("second")
        self._post(client, second)
        assert user.username == second

    def test_third_change_the_same_day_is_refused(self, client, db_session, login_as):
        user = login_as(make_user())
        self._post(client, unique("first"))
        second = unique("second")
        self._post(client, second)
        body = self._post(client, unique("third")).get_data(as_text=True)
        assert user.username == second
        assert "changed your username 2 times" in body
        assert len(_activity(user, "username_changed")) == 2

    def test_refusal_says_when_it_opens_up_again(self, client, db_session, login_as):
        user = login_as(make_user())
        self._post(client, unique("first"))
        self._post(client, unique("second"))
        self._backdate(user, hours=20)
        body = self._post(client, unique("third")).get_data(as_text=True)
        assert "about 4 hours" in body

    def test_the_wait_runs_from_the_oldest_change_that_counts(self, client, db_session, login_as):
        """Two changes, 20 hours and 1 hour ago: a slot opens when the OLDER one leaves the
        window (4 hours), not the newer (23)."""
        user = login_as(make_user())
        self._post(client, unique("first"))
        self._post(client, unique("second"))
        older, newer = sorted(_activity(user, "username_changed"), key=lambda row: row.id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        older.timestamp, newer.timestamp = now - timedelta(hours=20), now - timedelta(hours=1)
        db.session.flush()
        assert "about 4 hours" in self._post(client, unique("third")).get_data(as_text=True)

    def test_a_change_that_has_left_the_window_frees_its_slot(self, client, db_session, login_as):
        user = login_as(make_user())
        self._post(client, unique("first"))
        self._post(client, unique("second"))
        older, newer = sorted(_activity(user, "username_changed"), key=lambda row: row.id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        older.timestamp, newer.timestamp = now - timedelta(hours=25), now - timedelta(hours=1)
        db.session.flush()
        third = unique("third")
        self._post(client, third)
        assert user.username == third

    def test_changes_older_than_the_window_do_not_count(self, client, db_session, login_as):
        user = login_as(make_user())
        self._post(client, unique("first"))
        self._post(client, unique("second"))
        self._backdate(user, hours=25)
        third = unique("third")
        self._post(client, third)
        assert user.username == third

    def test_refused_attempts_do_not_use_up_the_allowance(self, client, db_session, login_as):
        taken = make_user(username=unique("Taken"))
        user = login_as(make_user())
        for _ in range(4):
            self._post(client, taken.username)       # already taken
            self._post(client, "no spaces allowed")  # invalid
        wanted = unique("wanted")
        self._post(client, wanted)
        assert user.username == wanted

    def test_the_cap_is_per_account(self, client, db_session, login_as):
        busy = login_as(make_user())
        self._post(client, unique("first"))
        self._post(client, unique("second"))
        other = login_as(make_user())
        wanted = unique("wanted")
        self._post(client, wanted)
        assert other.username == wanted
        assert busy.username != wanted

    def test_the_cap_comes_from_config(self, client, db_session, login_as, monkeypatch):
        monkeypatch.setitem(current_app.config, "USERNAME_CHANGE_LIMIT", 1)
        user = login_as(make_user())
        first = unique("first")
        self._post(client, first)
        self._post(client, unique("second"))
        assert user.username == first

    def test_at_the_cap_the_form_says_so_and_is_switched_off(self, client, db_session, login_as):
        login_as(make_user())
        self._post(client, unique("first"))
        self._post(client, unique("second"))
        body = client.get("/v1/account", headers=HX).get_data(as_text=True)
        assert "You can change it again in about 24 hours" in body
        assert 'id="account-username"' in body and "disabled" in body.split('id="account-username"')[1].split(">")[0]

    def test_under_the_cap_the_form_is_live(self, client, db_session, login_as):
        login_as(make_user())
        body = client.get("/v1/account", headers=HX).get_data(as_text=True)
        assert "disabled" not in body.split('id="account-username"')[1].split(">")[0]
        assert "You can change it again" not in body


def _confirm_link(ses_outbox):
    """The confirmation path from the one email sent so far."""
    (message,) = ses_outbox
    return re.search(r"(/v1/account/confirm-email/[A-Za-z0-9_.\-]+)", message.html).group(1)


class TestRequestEmailChange:
    def _post(self, client, new_email, password=TEST_PASSWORD):
        return client.post("/v1/account/email", headers=HX,
                           data={"new_email": new_email, "current_password": password})

    def test_sends_a_link_to_the_new_address_and_changes_nothing_yet(self, client, db_session,
                                                                     login_as, ses_outbox):
        user = login_as(make_user())
        old, new = user.email, f"{unique('fresh')}@example.org"
        body = self._post(client, new).get_data(as_text=True)
        assert user.email == old
        (message,) = ses_outbox
        assert message.to == [new]
        assert "/v1/account/confirm-email/" in message.html
        assert new in body

    def test_request_is_logged(self, client, db_session, login_as, ses_outbox):
        user = login_as(make_user())
        new = f"{unique('fresh')}@example.org"
        self._post(client, new)
        (row,) = _activity(user, "email_change_requested")
        assert row.details == f"Email change requested to {new} (confirmation sent)"

    def test_overlong_password_is_just_a_wrong_password(self, client, db_session, login_as,
                                                        ses_outbox):
        user = login_as(make_user())
        response = self._post(client, f"{unique('fresh')}@example.org", password="x" * 100)
        assert response.status_code == 200
        assert "current password is incorrect" in response.get_data(as_text=True)
        assert ses_outbox == []

    def test_a_failed_send_looks_exactly_like_a_taken_address(self, client, db_session, login_as,
                                                              monkeypatch):
        """Only a FREE address ever reaches the mailer. A distinct "couldn't send" message would
        tell any signed-in user, whenever mail is down, that nobody has that address."""
        other = make_user()
        user = login_as(make_user())
        sent_flash = "We&#39;ve sent a confirmation link to {address}. Your email stays"
        monkeypatch.setattr("data_viz.auth.auth.send_ses_email", lambda *args: False)
        fresh = f"{unique('fresh')}@example.org"
        fresh_body = self._post(client, fresh).get_data(as_text=True)
        taken_body = self._post(client, other.email).get_data(as_text=True)
        assert sent_flash.format(address=fresh) in fresh_body
        assert sent_flash.format(address=other.email) in taken_body
        assert "couldn" not in fresh_body

    def test_a_failed_send_counts_toward_the_cap_like_any_other(self, client, db_session, login_as,
                                                                monkeypatch):
        """...and so would a failed send that didn't use up the allowance."""
        monkeypatch.setattr("data_viz.auth.auth.send_ses_email", lambda *args: False)
        user = login_as(make_user())
        for _ in range(3):
            self._post(client, f"{unique('fresh')}@example.org")
        body = self._post(client, f"{unique('fresh')}@example.org").get_data(as_text=True)
        assert "asked to change your email 3 times" in body
        rows = _activity(user, "email_change_requested")
        assert len(rows) == 3
        assert all("confirmation could not be sent" in row.details for row in rows)

    def test_a_failed_send_is_not_told_apart_on_the_sign_in_activity_tab(self, client, db_session,
                                                                       login_as, monkeypatch):
        monkeypatch.setattr("data_viz.auth.auth.send_ses_email", lambda *args: False)
        login_as(make_user())
        self._post(client, f"{unique('fresh')}@example.org")
        body = client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)
        assert "Email change requested" in body
        assert "could not be sent" not in body

    def test_a_send_that_blows_up_is_a_failed_send_not_a_server_error(self, client, db_session,
                                                                      login_as, monkeypatch):
        def explode(*args):
            raise RuntimeError("no route to the mail service")
        monkeypatch.setattr("data_viz.auth.auth.send_ses_email", explode)
        user = login_as(make_user())
        response = self._post(client, f"{unique('fresh')}@example.org")
        assert response.status_code == 200
        assert "sent a confirmation link" in response.get_data(as_text=True)
        (row,) = _activity(user, "email_change_requested")
        assert "confirmation could not be sent" in row.details

    def test_the_request_only_queues_the_email(self, client, db_session, login_as, ses_outbox,
                                               account_mail_queue):
        """The lookup, the token and the call to the mail service all happen on the worker."""
        account_mail_queue.deliver = False
        user = login_as(make_user())
        new = f"{unique('fresh')}@example.org"
        body = self._post(client, new).get_data(as_text=True)
        assert ses_outbox == []
        (row,) = _activity(user, "email_change_requested")
        assert account_mail_queue.queued == [(row.id, user.id, new, user.session_version, user.email)]
        assert row.details == f"Email change requested to {new} (queued)"
        assert "sent a confirmation link" in body

    def test_a_taken_address_takes_exactly_the_same_path_through_the_request(
            self, client, db_session, login_as, ses_outbox, account_mail_queue):
        """Answering a taken address sooner (no mail to send) would say it is taken. The request
        queues the same task with the same shape and never learns which kind it was."""
        account_mail_queue.deliver = False
        other = make_user()
        user = login_as(make_user())
        fresh = f"{unique('fresh')}@example.org"
        self._post(client, fresh)
        self._post(client, other.email)
        rows = sorted(_activity(user, "email_change_requested"), key=lambda row: row.id)
        state = (user.session_version, user.email)
        assert account_mail_queue.queued == [(rows[0].id, user.id, fresh, *state),
                                             (rows[1].id, user.id, other.email, *state)]
        assert [row.details.rsplit(" (", 1)[1] for row in rows] == ["queued)", "queued)"]

    def test_the_worker_sends_to_a_free_address(self, client, db_session, login_as, ses_outbox,
                                                account_mail_queue):
        account_mail_queue.deliver = False
        user = login_as(make_user())
        new = f"{unique('fresh')}@example.org"
        self._post(client, new)
        (args,) = account_mail_queue.queued
        assert deliver_email_change_confirmation(*args) == "confirmation sent"
        (message,) = ses_outbox
        assert message.to == [new] and "/v1/account/confirm-email/" in message.html
        assert _activity(user, "email_change_requested")[0].details.endswith("(confirmation sent)")

    def test_the_worker_sends_nothing_to_a_taken_address(self, client, db_session, login_as,
                                                         ses_outbox, account_mail_queue):
        account_mail_queue.deliver = False
        other = make_user()
        user = login_as(make_user())
        self._post(client, other.email.upper())          # addresses match ignoring case
        (args,) = account_mail_queue.queued
        assert deliver_email_change_confirmation(*args) == "address already in use, nothing sent"
        assert ses_outbox == []

    def test_a_password_change_before_the_email_goes_out_cancels_it(self, client, db_session,
                                                                    login_as, ses_outbox,
                                                                    account_mail_queue):
        """Changing your password is how you cancel an email change someone else started in
        your account. That has to work even if the worker only gets to the email afterwards: a
        link minted then, from the account as it is then, would be valid."""
        account_mail_queue.deliver = False
        user = login_as(make_user())
        new = f"{unique('fresh')}@example.org"
        self._post(client, new)
        client.post("/v1/account/password", headers=HX,
                    data={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD,
                          "confirm_password": NEW_PASSWORD})
        (args,) = account_mail_queue.queued
        assert deliver_email_change_confirmation(*args) == "superseded before it was sent, nothing sent"
        assert ses_outbox == []
        assert _activity(user, "email_change_requested")[0].details.endswith(
            "(superseded before it was sent, nothing sent)")

    def test_another_change_confirmed_first_cancels_one_still_in_the_queue(
            self, client, db_session, login_as, ses_outbox, account_mail_queue):
        user = login_as(make_user())
        first = f"{unique('first')}@example.org"
        self._post(client, first)                          # delivered straight away
        link = _confirm_link(ses_outbox)
        ses_outbox.clear()
        account_mail_queue.deliver = False
        self._post(client, f"{unique('second')}@example.org")   # still waiting in the queue
        client.get(link)
        client.post(CONFIRM_URL, headers=HX)               # the first one is confirmed
        ses_outbox.clear()                                 # (its notice to the old address)
        assert user.email == first
        assert deliver_email_change_confirmation(*account_mail_queue.queued[-1]).startswith("superseded")
        assert ses_outbox == []

    def test_the_worker_skips_an_account_that_is_no_longer_active(self, client, db_session,
                                                                  login_as, ses_outbox,
                                                                  account_mail_queue):
        account_mail_queue.deliver = False
        user = login_as(make_user())
        self._post(client, f"{unique('fresh')}@example.org")
        user.status = User.STATUS_DEACTIVATED
        db.session.flush()
        (args,) = account_mail_queue.queued
        assert deliver_email_change_confirmation(*args).startswith("skipped")
        assert ses_outbox == []

    def test_the_task_is_the_worker_half_and_is_registered(self, client, db_session, app, login_as,
                                                           ses_outbox, account_mail_queue):
        """The real task object, run directly (no broker), and listed where the worker looks."""
        from celery_worker.tasks.account_email import send_email_change_confirmation
        from data_viz import celery
        assert "celery_worker.tasks.account_email" in celery.conf.imports
        account_mail_queue.deliver = False
        login_as(make_user())
        new = f"{unique('fresh')}@example.org"
        self._post(client, new)
        (args,) = account_mail_queue.queued
        assert send_email_change_confirmation.apply(args=list(args)).get() == "confirmation sent"
        assert [message.to for message in ses_outbox] == [[new]]

    def test_a_queue_that_is_down_gets_the_same_answer_and_is_recorded(
            self, client, db_session, login_as, ses_outbox, account_mail_queue):
        account_mail_queue.fail = ConnectionError("broker unreachable")
        user = login_as(make_user())
        new = f"{unique('fresh')}@example.org"
        response = self._post(client, new)
        assert response.status_code == 200
        assert "sent a confirmation link" in response.get_data(as_text=True)
        assert ses_outbox == []
        (row,) = _activity(user, "email_change_requested")
        assert row.details == f"Email change requested to {new} (could not be queued, nothing sent)"

    def test_without_a_public_address_nothing_is_sent_or_counted(self, client, db_session, login_as,
                                                                 ses_outbox, monkeypatch,
                                                                 account_mail_queue):
        monkeypatch.setitem(current_app.config, "PUBLIC_BASE_URL", "")
        user = login_as(make_user())
        body = self._post(client, f"{unique('fresh')}@example.org").get_data(as_text=True)
        assert "aren&#39;t available right now" in body
        assert "sent a confirmation link" not in body
        assert ses_outbox == [] and account_mail_queue.queued == []
        assert _activity(user, "email_change_requested") == []

    def test_a_request_that_cannot_be_recorded_sends_nothing(self, client, db_session, login_as,
                                                             ses_outbox, monkeypatch,
                                                             account_mail_queue):
        """The row is what the cap counts. Mail the cap never hears about is the thing to avoid."""
        user = login_as(make_user())
        _fail_next_commit(monkeypatch, OperationalError("INSERT", {}, Exception("connection lost")))
        body = self._post(client, f"{unique('fresh')}@example.org").get_data(as_text=True)
        assert "couldn&#39;t start that just now" in body
        assert ses_outbox == [] and account_mail_queue.queued == []

    def test_wrong_password_sends_nothing(self, client, db_session, login_as, ses_outbox):
        user = login_as(make_user())
        body = self._post(client, f"{unique('fresh')}@example.org",
                          password="Not-my-password-1!").get_data(as_text=True)
        assert ses_outbox == []
        assert "current password is incorrect" in body
        assert _activity(user, "authentication attempt")[0].details.startswith("Failed login")

    def test_invalid_address_sends_nothing(self, client, db_session, login_as, ses_outbox):
        login_as(make_user())
        body = self._post(client, "not-an-email").get_data(as_text=True)
        assert ses_outbox == []
        assert "valid email address" in body

    def test_your_current_address_sends_nothing(self, client, db_session, login_as, ses_outbox):
        user = login_as(make_user())
        self._post(client, user.email.upper())
        assert ses_outbox == []

    def test_address_of_another_account_looks_the_same_but_sends_nothing(
            self, client, db_session, login_as, ses_outbox):
        """No "that address is taken": it would tell any signed-in user who has an account."""
        other = make_user()
        user = login_as(make_user())
        sent_flash = "We&#39;ve sent a confirmation link to {address}. Your email stays"
        taken_body = self._post(client, other.email).get_data(as_text=True)
        assert ses_outbox == []
        # The flash itself, not just the words "confirmation link": the form on this tab says
        # those whenever it is shown.
        assert sent_flash.format(address=other.email) in taken_body
        assert "already" not in taken_body
        (row,) = _activity(user, "email_change_requested")
        assert "address already in use, nothing sent" in row.details

        fresh = f"{unique('fresh')}@example.org"
        fresh_body = self._post(client, fresh).get_data(as_text=True)
        assert sent_flash.format(address=fresh) in fresh_body
        assert len(ses_outbox) == 1

    def test_anonymous_is_sent_to_login(self, client, db_session, ses_outbox):
        response = self._post(client, "someone@example.org")
        assert response.status_code == 302 and "/login" in response.headers["Location"]
        assert ses_outbox == []


class TestEmailChangeLimit:
    """A cap on how often one account may ASK to change its email (EMAIL_CHANGE_LIMIT per
    EMAIL_CHANGE_WINDOW, default 3 per 24 hours). Each request can send an email, so this is what
    keeps one account from running up the mail bill; the per-IP limit alone can be sidestepped."""

    def _post(self, client, new_email=None, password=TEST_PASSWORD):
        return client.post("/v1/account/email", headers=HX,
                           data={"new_email": new_email or f"{unique('fresh')}@example.org",
                                 "current_password": password})

    def test_three_requests_send_three_emails(self, client, db_session, login_as, ses_outbox):
        login_as(make_user())
        for _ in range(3):
            self._post(client)
        assert len(ses_outbox) == 3

    def test_fourth_request_sends_nothing(self, client, db_session, login_as, ses_outbox):
        user = login_as(make_user())
        for _ in range(3):
            self._post(client)
        body = self._post(client).get_data(as_text=True)
        assert len(ses_outbox) == 3
        assert "asked to change your email 3 times" in body
        assert len(_activity(user, "email_change_requested")) == 3

    def test_refusal_says_when_it_opens_up_again(self, client, db_session, login_as, ses_outbox):
        user = login_as(make_user())
        for _ in range(3):
            self._post(client)
        for row in _activity(user, "email_change_requested"):
            row.timestamp = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=18)
        db.session.flush()
        assert "about 6 hours" in self._post(client).get_data(as_text=True)

    def test_requests_older_than_the_window_do_not_count(self, client, db_session, login_as,
                                                         ses_outbox):
        user = login_as(make_user())
        for _ in range(3):
            self._post(client)
        for row in _activity(user, "email_change_requested"):
            row.timestamp = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=25)
        db.session.flush()
        self._post(client)
        assert len(ses_outbox) == 4

    def test_a_request_for_a_taken_address_counts_like_any_other(self, client, db_session,
                                                                 login_as, ses_outbox):
        """If those were free, "this one didn't use up my allowance" would say the address has
        an account -- the very thing the identical answer is there to hide."""
        other = make_user()
        login_as(make_user())
        for _ in range(3):
            self._post(client, other.email)
        self._post(client)                       # a fresh address, but the allowance is spent
        assert ses_outbox == []

    def test_refused_attempts_do_not_use_up_the_allowance(self, client, db_session, login_as,
                                                          ses_outbox):
        login_as(make_user())
        for _ in range(2):
            self._post(client, "not-an-email")
            self._post(client, password="Not-my-password-1!")
        for _ in range(3):
            self._post(client)
        assert len(ses_outbox) == 3

    def test_the_cap_is_per_account(self, client, db_session, login_as, ses_outbox):
        login_as(make_user())
        for _ in range(3):
            self._post(client)
        login_as(make_user())
        self._post(client)
        assert len(ses_outbox) == 4

    def test_the_cap_comes_from_config(self, client, db_session, login_as, ses_outbox,
                                       monkeypatch):
        monkeypatch.setitem(current_app.config, "EMAIL_CHANGE_LIMIT", 1)
        login_as(make_user())
        self._post(client)
        self._post(client)
        assert len(ses_outbox) == 1

    def test_at_the_cap_the_form_says_so_and_is_switched_off(self, client, db_session, login_as,
                                                             ses_outbox):
        login_as(make_user())
        for _ in range(3):
            self._post(client)
        body = client.get("/v1/account", headers=HX).get_data(as_text=True)
        assert "You can ask again in about 24 hours" in body
        assert 'hx-post="/v1/account/email"' not in body

    def test_under_the_cap_the_form_is_there(self, client, db_session, login_as):
        login_as(make_user())
        body = client.get("/v1/account", headers=HX).get_data(as_text=True)
        assert 'hx-post="/v1/account/email"' in body
        assert "You can ask again" not in body


def _confirm(client, link):
    """Open the emailed link, then press Confirm on the page it lands on."""
    client.get(link)
    return client.post(CONFIRM_URL, headers=HX)


def _forged_token(user, **claims):
    """An email-change token signed with the real key, with `claims` changed or (None) removed."""
    payload = {"purpose": "email_change", "user_id": user.id, "old_email": user.email,
               "new_email": f"{unique('forged')}@example.org", "sv": user.session_version,
               "exp": (datetime.now(timezone.utc) + timedelta(minutes=30)).timestamp()}
    payload.update(claims)
    payload = {key: value for key, value in payload.items() if value is not None}
    return jwt.encode(payload, current_app.config["PASSWORD_RESET_JWT_SECRET"], algorithm="HS256")


class TestConfirmEmailChange:
    @pytest.fixture()
    def pending(self, client, db_session, login_as, ses_outbox):
        """A signed-in user with one email change requested. Returns (user, old, new, link)."""
        user = login_as(make_user())
        old, new = user.email, f"{unique('fresh')}@example.org"
        client.post("/v1/account/email", headers=HX,
                    data={"new_email": new, "current_password": TEST_PASSWORD})
        link = _confirm_link(ses_outbox)
        ses_outbox.clear()
        return user, old, new, link

    def test_opening_the_link_asks_before_changing_anything(self, client, pending):
        """A GET must not apply it: mail scanners open links."""
        user, old, new, link = pending
        body = client.get(link, follow_redirects=True).get_data(as_text=True)
        assert user.email == old
        assert new in body
        assert f'hx-post="{CONFIRM_URL}"' in body

    def test_the_link_is_not_left_in_the_address_or_the_page(self, client, pending):
        """The token is a bearer credential: after the first hop it lives in the session, so it
        is not in the address bar, the Referer, or the confirming POST's log line."""
        user, old, new, link = pending
        token = link.rsplit("/", 1)[1]
        response = client.get(link)
        assert response.status_code == 302 and response.headers["Location"].endswith(CONFIRM_URL)
        assert token not in client.get(CONFIRM_URL).get_data(as_text=True)

    def test_the_confirm_page_opens_when_signed_out(self, client, pending):
        user, old, new, link = pending
        with client.session_transaction() as sess:
            sess.clear()
        response = client.get(link, follow_redirects=True)
        assert response.status_code == 200
        assert f'hx-post="{CONFIRM_URL}"' in response.get_data(as_text=True)
        assert user.email == old

    def test_the_confirm_page_flashes_errors_it_cannot_swap_in(self, client, pending):
        user, old, new, link = pending
        assert "data-hx-flash-errors" in client.get(link, follow_redirects=True).get_data(as_text=True)

    def test_confirming_changes_the_email(self, client, pending):
        user, old, new, link = pending
        _confirm(client, link)
        assert user.email == new

    def test_confirming_without_having_opened_a_link_changes_nothing(self, client, pending):
        user, old, new, link = pending
        response = client.post(CONFIRM_URL, headers=HX)
        assert user.email == old
        assert response.status_code == 204 and "HX-Redirect" in response.headers

    def test_the_link_itself_does_not_take_a_post(self, client, pending):
        user, old, new, link = pending
        assert client.post(link, headers=HX).status_code == 405
        assert user.email == old

    def test_confirming_is_logged_with_both_addresses(self, client, pending):
        user, old, new, link = pending
        _confirm(client, link)
        (row,) = _activity(user, "email_changed")
        assert old in row.details and new in row.details

    def test_old_address_is_told(self, client, pending, ses_outbox):
        user, old, new, link = pending
        _confirm(client, link)
        (notice,) = ses_outbox
        assert notice.to == [old]
        assert new in notice.html

    def test_whether_the_old_address_was_told_is_recorded(self, client, pending, ses_outbox):
        user, old, new, link = pending
        _confirm(client, link)
        (row,) = _activity(user, "email_change_notice")
        assert row.details == f"Notice of the email change sent to {old}"

    def test_a_notice_that_could_not_be_sent_is_recorded_and_the_change_stands(
            self, client, pending, monkeypatch):
        """It is the only alert the old mailbox gets; a failure must leave a trace."""
        user, old, new, link = pending
        monkeypatch.setattr("data_viz.auth.auth.send_ses_email", lambda *args: False)
        response = _confirm(client, link)
        assert user.email == new
        assert response.status_code == 204 and "HX-Redirect" in response.headers
        (row,) = _activity(user, "email_change_notice")
        assert row.details == f"Notice of the email change could NOT be sent to {old}"

    def test_a_notice_that_blows_up_does_not_undo_or_hide_the_change(self, client, pending,
                                                                    monkeypatch):
        user, old, new, link = pending

        def explode(*args):
            raise RuntimeError("no route to the mail service")
        monkeypatch.setattr("data_viz.auth.auth.send_ses_email", explode)
        response = _confirm(client, link)
        assert user.email == new
        assert response.status_code == 204 and "HX-Redirect" in response.headers
        assert "could NOT be sent" in _activity(user, "email_change_notice")[0].details

    def test_works_when_signed_out(self, client, pending):
        """The link is opened from the new mailbox, quite possibly on another device."""
        user, old, new, link = pending
        with client.session_transaction() as sess:
            sess.clear()
        _confirm(client, link)
        assert user.email == new

    def test_confirming_signed_out_does_not_sign_you_in(self, client, pending):
        """The link proves control of the new mailbox. It is not a sign-in link."""
        user, old, new, link = pending
        with client.session_transaction() as sess:
            sess.clear()
        response = _confirm(client, link)
        assert user.email == new
        assert "/login" in response.headers["HX-Redirect"]
        assert client.get("/v1/account").status_code == 302

    def test_confirming_as_someone_else_does_not_switch_accounts(self, client, pending, login_as):
        user, old, new, link = pending
        other = login_as(make_user())
        _confirm(client, link)
        assert user.email == new
        with client.session_transaction() as sess:
            assert sess["_user_id"] == other.get_id()
        assert other.username in client.get("/v1/account", headers=HX).get_data(as_text=True)

    def test_confirming_from_your_own_session_keeps_you_signed_in(self, client, pending):
        """The change signs the account out everywhere (the version bump); the session that
        confirmed it is signed straight back in."""
        user, old, new, link = pending
        before = user.get_id()
        _confirm(client, link)
        assert user.get_id() != before
        response = client.get("/v1/account", headers=HX)
        assert response.status_code == 200 and new in response.get_data(as_text=True)

    def test_a_reset_link_in_the_old_mailbox_dies_with_the_change(self, client, pending):
        """Moving the account off an address is how its owner shuts that mailbox out. A reset
        link already sitting in it must not still set a new password afterwards."""
        user, old, new, link = pending
        reset = make_password_reset(user)
        _confirm(client, link)
        assert user.email == new
        assert reset.used_at is not None
        assert not _reset_link_still_works(client, reset)

    def test_a_reset_link_survives_a_link_that_is_refused(self, client, pending):
        user, old, new, link = pending
        reset = make_password_reset(user)
        make_user(email=new)                      # the address was taken meanwhile
        _confirm(client, link)
        assert user.email == old
        assert reset.used_at is None

    def test_link_cannot_be_used_twice(self, client, pending):
        user, old, new, link = pending
        _confirm(client, link)
        user.email = old            # as if they later changed back
        db.session.flush()
        _confirm(client, link)
        assert user.email == old

    def test_a_second_request_is_dead_once_the_first_is_confirmed(self, client, pending,
                                                                  ses_outbox):
        user, old, new, link = pending
        other_new = f"{unique('second')}@example.org"
        client.post("/v1/account/email", headers=HX,
                    data={"new_email": other_new, "current_password": TEST_PASSWORD})
        second_link = _confirm_link(ses_outbox)
        _confirm(client, link)
        _confirm(client, second_link)
        assert user.email == new

    def test_link_dies_when_the_password_changes(self, client, pending):
        """Changing your password is how you shut out someone who got into your account;
        an email change they started must not survive it."""
        user, old, new, link = pending
        client.post("/v1/account/password", headers=HX,
                    data={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD,
                          "confirm_password": NEW_PASSWORD})
        _confirm(client, link)
        assert user.email == old

    def test_a_link_already_opened_dies_with_the_password_too(self, client, pending):
        """The token is re-read from the session on the confirming POST, not trusted from the
        first hop."""
        user, old, new, link = pending
        client.get(link)
        client.post("/v1/account/password", headers=HX,
                    data={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD,
                          "confirm_password": NEW_PASSWORD})
        client.post(CONFIRM_URL, headers=HX)
        assert user.email == old

    def test_address_taken_in_the_meantime_is_refused(self, client, pending):
        user, old, new, link = pending
        make_user(email=new)
        _confirm(client, link)
        assert user.email == old

    def test_deactivated_account_is_refused(self, client, pending):
        user, old, new, link = pending
        user.status = User.STATUS_DEACTIVATED
        db.session.flush()
        _confirm(client, link)
        assert user.email == old

    def test_tampered_link_is_refused_and_logged(self, client, pending):
        user, old, new, link = pending
        response = client.get(link[:-3] + "abc")
        assert response.status_code == 302
        assert not response.headers["Location"].endswith(CONFIRM_URL)
        client.post(CONFIRM_URL, headers=HX)
        assert user.email == old
        (row,) = UserActivity.query.filter_by(activity_type="email_change_token_rejected").all()
        assert row.details == "invalid or tampered"

    def test_expired_link_is_refused(self, client, db_session, login_as):
        user = login_as(make_user())
        old = user.email
        token = _forged_token(user, exp=(datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp())
        _confirm(client, f"{CONFIRM_URL}/{token}")
        assert user.email == old

    def test_a_password_reset_link_is_not_an_email_change_link(self, client, db_session,
                                                               login_as):
        user = login_as(make_user())
        old = user.email
        reset = PasswordResets.create(
            current_app.config["PASSWORD_RESET_JWT_SECRET"], user_id=user.id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=30))
        _confirm(client, f"{CONFIRM_URL}/{reset.token}")
        assert user.email == old

    @pytest.mark.parametrize("purpose", ["password_reset", None])
    def test_only_the_purpose_claim_makes_it_an_email_change_link(self, client, db_session,
                                                                  login_as, purpose):
        """Both kinds of link are signed with the same key. A token that is right in every
        other respect -- account, addresses, session version, expiry -- is still refused
        without purpose="email_change", and the log says why."""
        user = login_as(make_user())
        old = user.email
        _confirm(client, f"{CONFIRM_URL}/{_forged_token(user, purpose=purpose)}")
        assert user.email == old
        (row,) = UserActivity.query.filter_by(activity_type="email_change_token_rejected").all()
        assert row.details == "wrong token purpose"

    def test_the_same_token_with_the_right_purpose_is_accepted(self, client, db_session, login_as,
                                                               ses_outbox):
        """The control for the test above: nothing else about the forged token is wrong."""
        user = login_as(make_user())
        token = _forged_token(user)
        _confirm(client, f"{CONFIRM_URL}/{token}")
        assert user.email != "" and user.email.startswith("forged")


class TestAccountEmailsEscapeWhatTheyQuote:
    """Both account emails are HTML and quote values that came from a person. An email address
    may contain "&" and "#", and a mail client reads "&lt" or "&#60" as a character even without
    the closing ";", so an unescaped address can be SHOWN as a different one. That matters most
    in the notice to the old address, which is how its owner learns where the account went."""

    def _request(self, client, new_email):
        return client.post("/v1/account/email", headers=HX,
                           data={"new_email": new_email, "current_password": TEST_PASSWORD})

    @pytest.mark.parametrize("local_part, escaped", [
        ("{tag}&ltb", "{tag}&amp;ltb"),
        ("{tag}&#60b", "{tag}&amp;#60b"),
        ("{tag}'s", "{tag}&#39;s"),
    ])
    def test_the_notice_to_the_old_address_shows_the_new_one_as_typed(
            self, client, db_session, login_as, ses_outbox, local_part, escaped):
        user = login_as(make_user())
        tag = unique("who")
        new = f"{local_part.format(tag = tag)}@example.org"
        self._request(client, new)
        link = _confirm_link(ses_outbox)
        ses_outbox.clear()
        _confirm(client, link)
        assert user.email == new
        (notice,) = ses_outbox
        assert f"{escaped.format(tag = tag)}@example.org" in notice.html
        assert new not in notice.html

    def test_the_notice_escapes_the_account_name(self, client, db_session, login_as, ses_outbox):
        """A username can't be typed with these characters (validate_username), but the email
        must not depend on every writer of the column having gone through that check."""
        user = login_as(make_user())
        self._request(client, f"{unique('fresh')}@example.org")
        link = _confirm_link(ses_outbox)
        ses_outbox.clear()
        user.username = "<b>ann&co</b>"
        db_session.flush()
        _confirm(client, link)
        (notice,) = ses_outbox
        assert "&lt;b&gt;ann&amp;co&lt;/b&gt;" in notice.html
        assert "<b>ann" not in notice.html

    def test_the_confirmation_email_escapes_the_account_name(self, client, db_session, login_as,
                                                             ses_outbox):
        user = login_as(make_user())
        user.username = "<b>ann&co</b>"
        db_session.flush()
        self._request(client, f"{unique('fresh')}@example.org")
        (message,) = ses_outbox
        assert "&lt;b&gt;ann&amp;co&lt;/b&gt;" in message.html
        assert "<b>ann" not in message.html

    def test_the_confirmation_link_still_works_after_escaping(self, client, db_session, login_as,
                                                              ses_outbox):
        """A token is letters, digits, "-", "_" and ".", so escaping must leave it untouched."""
        user = login_as(make_user())
        new = f"{unique('fresh')}@example.org"
        self._request(client, new)
        (message,) = ses_outbox
        link = _confirm_link(ses_outbox)
        assert message.html.count(link) == 2
        _confirm(client, link)
        assert user.email == new


class TestSignInActivity:
    def _log(self, user, details, activity_type="authentication attempt", ip="203.0.113.7",
             when=None):
        row = UserActivity(user_id=user.id, activity_type=activity_type,
                           activity_target_type="User", activity_target_id=user.id,
                           details=details, ip_address=ip)
        if when is not None:
            row.timestamp = when
        db.session.add(row)
        db.session.flush()

    def test_lists_your_sign_ins_and_failed_attempts(self, client, db_session, login_as):
        user = login_as(make_user())
        self._log(user, "Successful login", ip="203.0.113.7")
        self._log(user, f"Failed login attempt for {user.email}, using identifier {user.username}",
                  ip="198.51.100.9")
        body = client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)
        assert "Signed in" in body and "203.0.113.7" in body
        assert "Failed sign-in attempt" in body and "198.51.100.9" in body

    def test_rows_are_described_never_quoted(self, client, db_session, login_as):
        """The details column is internal log wording. (The row is one the login form writes:
        a failed attempt is attached to an account only when the identifier matched its
        username or email, here the email typed in capitals.)"""
        user = login_as(make_user())
        typed = user.email.upper()
        self._log(user, f"Failed login attempt for {user.email}, using identifier {typed}")
        body = client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)
        assert "Failed sign-in attempt" in body
        assert typed not in body and "using identifier" not in body

    def test_other_peoples_activity_is_not_shown(self, client, db_session, login_as):
        other = make_user()
        self._log(other, "Successful login", ip="192.0.2.55")
        login_as(make_user())
        assert "192.0.2.55" not in client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)

    def test_unrelated_activity_is_not_shown(self, client, db_session, login_as):
        user = login_as(make_user())
        self._log(user, "Some admin thing", activity_type="group_assignment", ip="192.0.2.77")
        assert "192.0.2.77" not in client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)

    def test_account_changes_are_listed_too(self, client, db_session, login_as):
        user = login_as(make_user())
        client.post("/v1/account/password", headers=HX,
                    data={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD,
                          "confirm_password": NEW_PASSWORD})
        body = client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)
        assert "Password changed" in body

    def test_a_reset_by_link_is_not_called_a_change_whatever_the_username(self, client, db_session,
                                                                         login_as):
        """The emailed-link wording ends in the username, which may contain "changed"."""
        user = login_as(make_user(username=unique("unchanged")))
        self._log(user, f"Password reset completed for {user.username}", activity_type="password reset")
        body = client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)
        assert "Password reset by emailed link" in body
        assert "Password changed" not in body

    def test_a_blocked_account_page_attempt_is_not_called_a_sign_in(self, client, db_session,
                                                                   login_as, monkeypatch):
        monkeypatch.setitem(current_app.config, "LOGIN_LOCKOUT_THRESHOLD", 1)
        user = login_as(make_user())
        for _ in range(2):          # one wrong guess, then one refused for the lockout
            client.post("/v1/account/password", headers=HX,
                        data={"current_password": "Not-my-password-1!", "new_password": NEW_PASSWORD,
                              "confirm_password": NEW_PASSWORD})
        body = client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)
        assert "Wrong password entered on the account page" in body
        assert "Account change blocked after too many failed attempts" in body
        assert "Sign-in blocked" not in body

    @pytest.mark.parametrize("activity_type, details, label", [
        ("authentication attempt", "Successful login", "Signed in"),
        ("authentication attempt", "Failed login attempt for a@example.org, using identifier a",
         "Failed sign-in attempt"),
        ("authentication attempt", "Failed login: wrong current password while trying to change their email",
         "Wrong password entered on the account page"),
        ("authentication attempt", "Blocked while trying to change their email: too many recent failed attempts",
         "Account change blocked after too many failed attempts"),
        ("authentication attempt", "Login blocked: too many recent failed attempts",
         "Sign-in blocked after too many failed attempts"),
        ("authentication attempt", "Login refused: account not active", "Sign-in refused"),
        ("authentication attempt", "something new", "Sign-in attempt"),
        ("authentication attempt", None, "Sign-in attempt"),
        ("password reset", "Password changed by someone from their account page", "Password changed"),
        ("password reset", "Password reset completed for someone", "Password reset by emailed link"),
        ("logout", "anything", "Signed out"),
        ("username_changed", "Username changed from a to b", "Username changed"),
        ("email_change_requested", "Email change requested to a@example.org (confirmation sent)",
         "Email change requested"),
        ("email_change_requested", "Email change requested to a@example.org (confirmation could not be sent)",
         "Email change requested"),
        ("email_changed", "Email changed from a@example.org to b@example.org", "Email changed"),
    ])
    def test_every_kind_of_row_has_its_own_words(self, activity_type, details, label):
        assert _account_activity_label(UserActivity(activity_type=activity_type, details=details)) == label

    def test_empty_history_says_so(self, client, db_session, login_as):
        login_as(make_user())
        body = client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)
        assert "No recent activity" in body

    def test_only_the_most_recent_are_shown(self, client, db_session, login_as):
        user = login_as(make_user())
        start = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
        for index in range(30):          # 203.0.113.100 is the oldest, .129 the newest
            self._log(user, "Successful login", ip=f"203.0.113.{100 + index}",
                      when=start + timedelta(minutes=index))
        body = client.get("/v1/account/sign-ins", headers=HX).get_data(as_text=True)
        assert body.count("Signed in") == 20
        assert "203.0.113.129" in body and "203.0.113.110" in body
        assert "203.0.113.109" not in body and "203.0.113.100" not in body


class TestAboutHowLong:
    """The wait a refusal quotes, always rounded UP so "try again in ..." is never early."""

    @pytest.mark.parametrize("delta, text", [
        (timedelta(hours=23, minutes=59), "about 24 hours"),
        (timedelta(hours=4), "about 4 hours"),
        (timedelta(hours=1, seconds=1), "about 2 hours"),
        (timedelta(hours=1), "about 1 hour"),
        (timedelta(minutes=46), "about 1 hour"),
        (timedelta(minutes=45), "about 45 minutes"),
        (timedelta(minutes=24, seconds=1), "about 25 minutes"),
        (timedelta(seconds=61), "about 2 minutes"),
        (timedelta(seconds=60), "about 1 minute"),
        (timedelta(seconds=1), "about 1 minute"),
        (timedelta(seconds=-5), "about 1 minute"),
    ])
    def test_wording(self, delta, text):
        assert _about(delta) == text
