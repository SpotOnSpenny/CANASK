"""Server-side commands that touch accounts: `flask init-db` (the bootstrap site admin) and
`flask clear-invites`."""
import pytest

from data_viz.database.models import Invites, User

from tests.factories import make_invite, make_joined_user, make_user, unique


@pytest.fixture()
def bootstrap_env(monkeypatch):
    """BOOTSTRAP_ADMIN_* as an env file would set them. Returns (email, username)."""
    email, username = f"{unique('boot')}@example.org", unique("bootadmin")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", email)
    monkeypatch.setenv("BOOTSTRAP_ADMIN_USERNAME", username)
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "Bootstrap-strong-pw1!")
    return email, username


class TestInitDb:
    """init-db runs in prod's `init` service on EVERY prod-up, and the site does not start if
    it exits non-zero. It must create the first site admin and then never act again."""

    def _run(self, app):
        return app.test_cli_runner().invoke(args=["init-db"])

    def _site_admins(self):
        return User.query.filter_by(site_admin=True).all()

    def test_creates_the_first_site_admin(self, app, db_session, bootstrap_env):
        email, username = bootstrap_env
        result = self._run(app)
        assert result.exit_code == 0
        (admin,) = self._site_admins()
        assert (admin.email, admin.username, admin.status) == (email, username, User.STATUS_ACTIVE)

    def test_running_it_again_changes_nothing(self, app, db_session, bootstrap_env):
        self._run(app)
        result = self._run(app)
        assert result.exit_code == 0
        assert len(self._site_admins()) == 1

    def test_an_admin_who_changed_their_email_does_not_break_the_next_run(self, app, db_session,
                                                                         bootstrap_env):
        """The env file still names the old address. Matching on it, the next run tried to
        insert the same username again, failed on the unique index and stopped the deploy."""
        self._run(app)
        (admin,) = self._site_admins()
        admin.email = f"{unique('moved')}@example.org"
        db_session.flush()
        result = self._run(app)
        assert result.exit_code == 0, result.output
        assert User.query.count() == 1

    def test_an_admin_who_changed_email_and_username_is_not_joined_by_a_second(self, app, db_session,
                                                                              bootstrap_env):
        """...and with the username changed too, it created a second site admin with the env
        file's password, past the site-admin-key gate."""
        self._run(app)
        (admin,) = self._site_admins()
        admin.email, admin.username = f"{unique('moved')}@example.org", unique("renamed")
        db_session.flush()
        result = self._run(app)
        assert result.exit_code == 0
        assert self._site_admins() == [admin]
        assert User.query.count() == 1

    def test_any_site_admin_means_the_bootstrap_is_done(self, app, db_session, bootstrap_env):
        email, _ = bootstrap_env
        make_user(site_admin=True)
        assert self._run(app).exit_code == 0
        assert User.query.filter_by(email=email).count() == 0

    def test_unset_credentials_on_a_fresh_database_fail_loudly(self, app, db_session, monkeypatch):
        for name in ("BOOTSTRAP_ADMIN_EMAIL", "BOOTSTRAP_ADMIN_USERNAME", "BOOTSTRAP_ADMIN_PASSWORD"):
            monkeypatch.delenv(name, raising=False)
        assert self._run(app).exit_code == 1
        assert User.query.count() == 0

    def test_unset_credentials_are_fine_once_a_site_admin_exists(self, app, db_session, monkeypatch):
        for name in ("BOOTSTRAP_ADMIN_EMAIL", "BOOTSTRAP_ADMIN_USERNAME", "BOOTSTRAP_ADMIN_PASSWORD"):
            monkeypatch.delenv(name, raising=False)
        make_user(site_admin=True)
        assert self._run(app).exit_code == 0

    def test_an_address_that_is_already_an_ordinary_account_is_not_promoted(self, app, db_session,
                                                                           bootstrap_env):
        email, _ = bootstrap_env
        existing = make_user(email=email.upper())       # addresses match ignoring case
        result = self._run(app)
        assert result.exit_code == 0
        assert existing.site_admin is False
        assert User.query.count() == 1


class TestClearInvites:
    def _run(self, app, *args):
        return app.test_cli_runner().invoke(args=["clear-invites", *args])

    def test_default_clears_revoked_invites_only(self, app, db_session, celery_stub):
        revoked, pending = make_invite(status="revoked"), make_invite()
        revoked_id, pending_id = revoked.id, pending.id
        result = self._run(app)
        assert result.exit_code == 0 and "Cleared 1 revoked" in result.output
        assert celery_stub.revoked == []             # default mode: already revoked when marked
        db_session.expire_all()
        assert db_session.get(Invites, revoked_id) is None
        assert db_session.get(Invites, pending_id) is not None

    def test_by_email_clears_whatever_was_never_accepted(self, app, db_session, celery_stub):
        email = f"{unique('retry')}@example.org"
        ids = [make_invite(email=email, status=status, expiry_task_id=f"task-{status}").id
               for status in ("pending", "expired", "revoked")]
        result = self._run(app, "--email", email)
        assert result.exit_code == 0, result.exception
        assert "Cleared 3" in result.output
        # Their expiry tasks are revoked first, or one would fire later against a missing row.
        assert sorted(celery_stub.revoked) == ["task-expired", "task-pending", "task-revoked"]
        db_session.expire_all()
        assert Invites.query.filter(Invites.id.in_(ids)).count() == 0

    def test_the_invite_an_account_was_created_from_is_kept(self, app, db_session, celery_stub):
        """It is the record of who invited that account, when, and into what."""
        user, invite = make_joined_user()
        stale = make_invite(email=invite.email, status="expired")
        invite_id, stale_id = invite.id, stale.id
        result = self._run(app, "--email", invite.email)
        assert result.exit_code == 0, result.exception
        assert "Cleared 1" in result.output and "Kept 1" in result.output
        assert celery_stub.revoked == ["task-1"]     # the cleared one's, not the kept invite's
        db_session.expire_all()
        assert db_session.get(Invites, stale_id) is None
        assert db_session.get(Invites, invite_id) is not None
        assert user.joined_invite.id == invite_id

    def test_a_linked_invite_is_kept_in_the_default_mode_too(self, app, db_session, celery_stub):
        user, invite = make_joined_user()
        invite.status = "revoked"       # only reachable from data older than the revoke guard
        db_session.flush()
        invite_id = invite.id
        result = self._run(app)
        assert "Cleared 0" in result.output and "Kept 1" in result.output
        db_session.expire_all()
        assert db_session.get(Invites, invite_id) is not None
