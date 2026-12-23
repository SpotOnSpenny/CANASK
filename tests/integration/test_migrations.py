"""Migration-chain smoke test: `flask db upgrade` from empty to head on a scratch
database. Runs in a subprocess with its own DATABASE_URL because the in-process app
singleton is already bound to the suite's *_test database."""
import os
import subprocess
import sys

import psycopg2
import pytest
from alembic.script import ScriptDirectory
from sqlalchemy.engine.url import make_url

import data_viz

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(data_viz.__file__)))
MIGRATIONS_DIR = os.path.join(REPO_ROOT, "data_viz", "database", "migrations")


def _admin_connection(url):
    conn = psycopg2.connect(host=url.host, port=url.port or 5432, user=url.username,
                            password=url.password, dbname="postgres")
    conn.autocommit = True
    return conn


@pytest.fixture()
def scratch_db_url(db_session):
    """A freshly-dropped-and-created empty database next to the suite's *_test one."""
    base = make_url(os.environ["DATABASE_URL"])
    name = f"{base.database}_migrations"
    assert name.endswith("_test_migrations")
    url = base.set(database=name)
    conn = _admin_connection(base)
    with conn.cursor() as cur:
        cur.execute(f'DROP DATABASE IF EXISTS "{name}"')
        cur.execute(f'CREATE DATABASE "{name}"')
    conn.close()
    yield url.render_as_string(hide_password=False)
    conn = _admin_connection(base)
    with conn.cursor() as cur:
        cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    conn.close()


@pytest.mark.migrations
def test_upgrade_head_on_empty_database(scratch_db_url):
    env = {**os.environ, "DATABASE_URL": scratch_db_url, "FLASK_APP": "data_viz"}
    result = subprocess.run(
        [sys.executable, "-m", "flask", "db", "upgrade"],
        env=env, capture_output=True, text=True, timeout=180, cwd=REPO_ROOT)
    assert result.returncode == 0, f"flask db upgrade failed:\n{result.stderr}"

    expected_head = ScriptDirectory(MIGRATIONS_DIR).get_current_head()
    url = make_url(scratch_db_url)
    conn = psycopg2.connect(host=url.host, port=url.port or 5432, user=url.username,
                            password=url.password, dbname=url.database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT version_num FROM alembic_version")
            (stamped,) = cur.fetchone()
        assert stamped == expected_head
    finally:
        conn.close()


def _upgrade(scratch_db_url, revision):
    env = {**os.environ, "DATABASE_URL": scratch_db_url, "FLASK_APP": "data_viz"}
    result = subprocess.run(
        [sys.executable, "-m", "flask", "db", "upgrade", revision],
        env=env, capture_output=True, text=True, timeout=180, cwd=REPO_ROOT)
    assert result.returncode == 0, f"flask db upgrade {revision} failed:\n{result.stderr}"


@pytest.mark.migrations
def test_invite_backfill_links_accepted_invites_to_their_accounts(scratch_db_url):
    """c2f8a5d9e3b1 runs once against real data: every already-accepted invite must end up
    tied to the account it created (matched by email, ignoring case), with the time it was
    accepted where the activity log has it -- and nothing else may be touched."""
    _upgrade(scratch_db_url, "b6e1d4a8c3f7")
    url = make_url(scratch_db_url)
    conn = psycopg2.connect(host=url.host, port=url.port or 5432, user=url.username,
                            password=url.password, dbname=url.database)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            def user(email, username):
                cur.execute("INSERT INTO users (email, username, password_hash, status) "
                            "VALUES (%s, %s, 'x', 'active') RETURNING id", (email, username))
                return cur.fetchone()[0]

            def invite(email, status, sent_by):
                cur.execute("INSERT INTO invites (email, status, sent_at, expires_at, sent_by) "
                            "VALUES (%s, %s, '2026-01-01', '2026-01-04', %s) RETURNING id",
                            (email, status, sent_by))
                return cur.fetchone()[0]

            def activity(user_id, activity_type, when):
                cur.execute("INSERT INTO user_activity (user_id, activity_type, timestamp) "
                            "VALUES (%s, %s, %s)", (user_id, activity_type, when))

            inviter = user("inviter@example.org", "inviter")
            # Accepted; the account's address differs from the invite's only in case; two
            # "created via invite" rows (the earliest is when it happened) and an unrelated one.
            mixed = user("Mixed.Case@Example.org", "mixedcase")
            accepted = invite("mixed.case@example.org", "accepted", inviter)
            activity(mixed, "account created via invite", "2026-01-03 10:00:00")
            activity(mixed, "account created via invite", "2026-01-02 09:30:00")
            activity(mixed, "authentication attempt", "2026-01-01 08:00:00")
            # Accepted, but the activity log has no row for it.
            quiet = user("quiet@example.org", "quiet")
            accepted_no_log = invite("quiet@example.org", "accepted", inviter)
            # Not accepted: a matching account must not be linked.
            user("pending@example.org", "pendingperson")
            pending = invite("pending@example.org", "pending", inviter)
            user("expired@example.org", "expiredperson")
            expired = invite("expired@example.org", "expired", inviter)
            user("revoked@example.org", "revokedperson")
            revoked = invite("revoked@example.org", "revoked", inviter)
            # Accepted, but the account is gone.
            orphan = invite("nobody@example.org", "accepted", inviter)

        _upgrade(scratch_db_url, "c2f8a5d9e3b1")

        with conn.cursor() as cur:
            cur.execute("SELECT id, accepted_user_id, accepted_username, accepted_at FROM invites")
            rows = {row[0]: row[1:] for row in cur.fetchall()}
            cur.execute("SELECT indexdef FROM pg_indexes WHERE tablename = 'invites' "
                        "AND indexname = 'ix_invites_accepted_user_id'")
            index = cur.fetchone()
    finally:
        conn.close()

    assert rows[accepted][:2] == (mixed, "mixedcase")
    assert str(rows[accepted][2]) == "2026-01-02 09:30:00"
    assert rows[accepted_no_log] == (quiet, "quiet", None)
    for untouched in (pending, expired, revoked, orphan):
        assert rows[untouched] == (None, None, None), untouched
    assert index is not None and "accepted_user_id" in index[0]


def _flask_db(scratch_db_url, *args):
    env = {**os.environ, "DATABASE_URL": scratch_db_url, "FLASK_APP": "data_viz"}
    result = subprocess.run([sys.executable, "-m", "flask", "db", *args],
                            env=env, capture_output=True, text=True, timeout=180, cwd=REPO_ROOT)
    assert result.returncode == 0, f"flask db {' '.join(args)} failed:\n{result.stderr}"


def _scrape_schema(scratch_db_url):
    """What the scrape pipeline's two migrations leave behind, read from the database itself."""
    url = make_url(scratch_db_url)
    conn = psycopg2.connect(host=url.host, port=url.port or 5432, user=url.username,
                            password=url.password, dbname=url.database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
                        "AND table_name IN ('scrape_runs', 'source_settings', 'source_notifications')")
            tables = {row[0] for row in cur.fetchall()}
            cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'users' "
                        "AND column_name = 'data_report_subscribed'")
            report_column = cur.fetchone() is not None
            cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_scrape_runs_active_source'")
            index = (cur.fetchone() or [None])[0]
            cur.execute("SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c "
                        "JOIN pg_class t ON t.oid = c.conrelid "
                        "WHERE t.relname = 'source_notifications' AND c.contype = 'f'")
            foreign_keys = [row[0] for row in cur.fetchall()]
    finally:
        conn.close()
    return tables, report_column, index, foreign_keys


@pytest.mark.migrations
def test_the_scrape_pipeline_migrations_build_what_the_models_say_and_can_be_undone(scratch_db_url):
    """The suite builds its tables from the models, so only this test sees what the MIGRATIONS
    build. The one-live-version-per-source rule is a partial unique index: written without its WHERE
    it would be unique on the source alone, and the second run of any source would fail in production
    only. The downgrade is what a rollback of the release runs."""
    _flask_db(scratch_db_url, "upgrade")
    tables, report_column, index, foreign_keys = _scrape_schema(scratch_db_url)
    assert tables == {"scrape_runs", "source_settings", "source_notifications"} and report_column
    assert index.startswith("CREATE UNIQUE INDEX") and "(source_key)" in index and index.rstrip().endswith("WHERE is_active")
    user_key = [fk for fk in foreign_keys if "REFERENCES users" in fk]
    assert len(user_key) == 1 and "ON DELETE CASCADE" in user_key[0]

    _flask_db(scratch_db_url, "downgrade", "c2f8a5d9e3b1")
    assert _scrape_schema(scratch_db_url) == (set(), False, None, [])

    _flask_db(scratch_db_url, "upgrade")
    assert _scrape_schema(scratch_db_url)[0] == tables
