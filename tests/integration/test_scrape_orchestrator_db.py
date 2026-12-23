import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from data_scraping import orchestrator, registry, storage as storage_mod
from data_scraping.context import ScrapeResult
from data_viz.database import db
from data_viz.database.models import ScrapeRun, SourceSettings, User, UserActivity
from tests import scrape_fixtures as fx
from tests.factories import make_user

D = datetime.date   # brief's tests spell dates as D(y, m, d); datetime is already imported above


def _run(source_key="fakeSource", **kw):
    run = ScrapeRun(source_key=source_key, trigger=kw.pop("trigger", ScrapeRun.TRIGGER_MANUAL),
                    status=kw.pop("status", ScrapeRun.STATUS_PUBLISHED), **kw)
    db.session.add(run)
    db.session.flush()
    return run


class TestModels:
    def test_only_one_active_run_per_source(self, db_session):
        _run(is_active=True)
        with pytest.raises(IntegrityError):
            _run(is_active=True)
        db.session.rollback()

    def test_active_runs_of_different_sources_coexist(self, db_session):
        _run("a", is_active=True)
        _run("b", is_active=True)
        assert ScrapeRun.query.filter_by(is_active=True).count() == 2

    def test_source_settings_default_off(self, db_session):
        s = SourceSettings(source_key="fakeSource")
        db.session.add(s)
        db.session.flush()
        assert s.schedule_enabled is False and s.auto_publish is False
        assert s.consecutive_failures == 0

    def test_user_report_subscription_defaults_false(self, db_session):
        from tests.factories import make_user
        assert make_user().data_report_subscribed is False


# --- Task 7: orchestrator --------------------------------------------------------------------
#
# Deviation from brief: the brief's own module-level helper is also named `_run(env,
# trigger="manual")`, which collides with Task 1's `_run(source_key, **kw)` above (still used by
# TestModels). Renamed the brief's helper to `_scrape_run` throughout; Task 1's `_run` is untouched.


@pytest.fixture()
def fake_env(db_session, tmp_path, monkeypatch):
    spec = fx.fake_spec()
    monkeypatch.setitem(registry.SOURCES, spec.key, spec)
    store = storage_mod.LocalStorage(tmp_path / "bucket")
    rebuilt = []
    monkeypatch.setitem(orchestrator.REBUILDERS, "v1", lambda s, run, st: rebuilt.append(run.id))
    fx.FAKE_SCRAPE_RESULT.clear()
    # TEST HARNESS FIX (not production code): db_session binds each engine to a connection with an
    # already-open outer transaction (SQLAlchemy 2.0's default join_transaction_mode =
    # "conservative_savepoint"). With nothing to nest under, an app-level db.session.rollback() (the
    # orchestrator's exception handlers) rolls back that WHOLE outer transaction, wiping rows the
    # test committed earlier in the same test (e.g. the first published run in
    # test_publish_failure_keeps_previous_active). Opening a SAVEPOINT on each bound connection up
    # front gives the Session's own commit/rollback boundary something to nest under, so an app
    # rollback() only undoes work since the app's own last commit.
    for conn in db.engines.values():
        conn.begin_nested()
    return SimpleNamespace(spec=spec, store=store, rebuilt=rebuilt, tmp=tmp_path,
                           lock=lambda key, ttl: (lambda: None))


def _scrape_returns(tmp, rows, until):
    def result(ctx):
        path = fx.write_csv(f"{ctx.work_dir}/out.csv", rows)
        return ScrapeResult.new_data(path, until, D(2026, 9, 24))
    fx.FAKE_SCRAPE_RESULT["result"] = result


def _scrape_run(env, trigger="manual"):
    return orchestrator.run_source(env.spec.key, trigger, storage=env.store, lock=env.lock)


class TestRunSource:
    def test_first_scrape_held_when_auto_publish_off(self, fake_env):
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        run = _scrape_run(fake_env)
        assert run.status == "held" and run.s3_key.endswith("_fakeSource.csv")
        assert fake_env.store.exists(run.s3_key)
        assert fake_env.rebuilt == []

    def test_auto_publish_publishes_and_activates(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        run = _scrape_run(fake_env)
        assert run.status == "published" and run.is_active and fake_env.rebuilt == [run.id]

    def test_scraper_can_fetch_the_active_file(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        first = _scrape_run(fake_env)
        fetched = {}

        def scrape(ctx):
            dest = f"{ctx.work_dir}/active.csv"
            ctx.fetch_active(dest)
            fetched["bytes"] = open(dest, "rb").read()
            return ScrapeResult.new_data(dest, D(2025, 12, 31), D(2026, 9, 24))
        fx.FAKE_SCRAPE_RESULT["result"] = scrape
        _scrape_run(fake_env)
        assert fetched["bytes"] == open(fake_env.store._path(first.s3_key), "rb").read()

    def test_first_scrape_has_no_active_file_to_fetch(self, fake_env):
        def scrape(ctx):
            ctx.fetch_active(f"{ctx.work_dir}/active.csv")
        fx.FAKE_SCRAPE_RESULT["result"] = scrape
        run = _scrape_run(fake_env)
        assert run.status == "failed" and "no active version" in run.error

    def test_no_new_data_writes_row_without_archive(self, fake_env):
        fx.FAKE_SCRAPE_RESULT["result"] = lambda ctx: ScrapeResult.no_new_data("page date unchanged")
        run = _scrape_run(fake_env)
        assert run.status == "no_new_data" and run.s3_key is None

    def test_identical_rescrape_not_archived_twice(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        _scrape_run(fake_env)
        again = _scrape_run(fake_env)
        assert again.status == "no_new_data" and again.s3_key is None
        assert len(list((fake_env.tmp / "bucket").rglob("*.csv"))) == 1

    def test_tier1_failure_goes_to_rejected_prefix(self, fake_env):
        _scrape_returns(fake_env.tmp, [{"Region": "Alberta", "Year": "2024"}], D(2024, 12, 31))
        run = _scrape_run(fake_env)
        assert run.status == "failed" and "/rejected/" in run.s3_key

    def test_three_failures_pause_schedule(self, fake_env):
        orchestrator.set_setting("fakeSource", "schedule_enabled", True, None)
        fx.FAKE_SCRAPE_RESULT["raise"] = RuntimeError("layout changed")
        for _ in range(3):
            assert _scrape_run(fake_env, "schedule").status == "failed"
        settings = orchestrator.settings_for("fakeSource")
        assert settings.schedule_enabled is False and "3 consecutive" in settings.paused_reason

    def test_disabled_schedule_is_silent(self, fake_env):
        assert _scrape_run(fake_env, "schedule") is None
        assert ScrapeRun.query.filter_by(source_key="fakeSource").count() == 0

    def test_a_run_skipped_because_the_lock_is_held_says_so(self, fake_env):
        """Another run of the source is in progress, or a killed one left its lock behind. The run
        log gets a row (Run now would otherwise read "Queued" for good); it is not a scraper failure,
        so it does not count towards the automatic pause."""
        orchestrator.set_setting("fakeSource", "schedule_enabled", True, None)
        run = orchestrator.run_source("fakeSource", "manual", storage=fake_env.store, lock=lambda k, t: None)
        assert run.status == "failed" and "another run of this source" in run.error and run.finished_at
        settings = orchestrator.settings_for("fakeSource")
        assert settings.consecutive_failures == 0 and settings.schedule_enabled

    def test_auto_publish_never_publishes_a_version_tier_2_holds(self, fake_env):
        """The pipeline's main safety: with auto-publish ON, a file the comparison with the live
        version fails (dates going backwards, rows lost) waits for a person."""
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
        first = _scrape_run(fake_env)
        assert first.status == "published"
        _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2026"), D(2024, 12, 31))        # data until goes backwards
        backwards = _scrape_run(fake_env)
        _scrape_returns(fake_env.tmp, fx.good_rows()[:3], D(2026, 12, 31))                      # half the rows are gone
        fewer = _scrape_run(fake_env)
        assert (backwards.status, fewer.status) == ("held", "held")
        assert any(c["check"] == "data_until" and c["level"] == "fail" for c in backwards.check_results)
        assert any(c["check"] == "row_count" and c["level"] == "fail" for c in fewer.check_results)
        assert orchestrator.active_run("fakeSource").id == first.id and fake_env.rebuilt == [first.id]

    def test_an_unknown_tier_2_decision_is_held_not_published(self, fake_env, monkeypatch):
        from data_scraping import checks
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        outcome = checks.Tier2Outcome("ok", [])
        outcome.decision = "held"          # a spelling the orchestrator has never heard of
        monkeypatch.setattr(checks, "tier2", lambda *a, **kw: outcome)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        assert _scrape_run(fake_env).status == "held" and fake_env.rebuilt == []

    def test_a_nightly_publish_that_keeps_failing_pauses_the_schedule(self, fake_env, monkeypatch):
        orchestrator.set_setting("fakeSource", "schedule_enabled", True, None)
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)

        def boom(spec, run, st):
            raise RuntimeError("cleaner exploded")
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", boom)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        for _ in range(3):
            assert _scrape_run(fake_env, "schedule").status == "publish_failed"
        settings = orchestrator.settings_for("fakeSource")
        assert settings.schedule_enabled is False and "3 consecutive" in settings.paused_reason

    def test_passing_tier_1_does_not_end_a_run_of_failures(self, fake_env, monkeypatch):
        """The count used to go back to 0 as soon as the structure check passed, so a source that
        failed every night AFTER it (the archive, the comparison) never reached the pause."""
        orchestrator.set_setting("fakeSource", "schedule_enabled", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))

        def no_archive(store, run, path, area):
            raise RuntimeError("archive is down")
        monkeypatch.setattr(orchestrator, "_archive", no_archive)
        for _ in range(3):
            assert _scrape_run(fake_env, "schedule").status == "failed"
        assert orchestrator.settings_for("fakeSource").schedule_enabled is False

    def test_a_held_run_ends_a_run_of_failures(self, fake_env):
        settings = orchestrator.settings_for("fakeSource")
        settings.consecutive_failures = 2
        db.session.commit()
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        assert _scrape_run(fake_env).status == "held"
        assert orchestrator.settings_for("fakeSource").consecutive_failures == 0

    def test_identical_rescrape_is_no_new_data(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        _scrape_run(fake_env)
        assert _scrape_run(fake_env).status == "no_new_data"

    def test_manual_run_logs_activity_against_the_run(self, fake_env):
        # Fix round 1, item 5c: flush before log_activity so run.id is real, and pass it as target
        # (not None).
        user = make_user(site_admin=True)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        run = orchestrator.run_source(fake_env.spec.key, "manual", user.id,
                                      storage=fake_env.store, lock=fake_env.lock)
        activity = UserActivity.query.filter_by(activity_type="scrape_run_now").one()
        assert activity.activity_target_id == run.id

    def test_run_insert_failure_reraises_original_and_releases_lock(self, fake_env):
        # Fix round 2: if the ScrapeRun insert itself fails (bad FK on triggered_by_user_id here),
        # run.id is never assigned. The old except block did `db.session.get(ScrapeRun, run.id)` ->
        # None -> `_record_failure(None, ...)` -> AttributeError, masking the real IntegrityError and
        # recording nothing. It must now re-raise the original exception, and still release the lock
        # + clean up work_dir via finally.
        released = []
        lock = lambda key, ttl: (lambda: released.append(True))
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        with pytest.raises(IntegrityError):
            orchestrator.run_source(fake_env.spec.key, "manual", 999999,
                                    storage=fake_env.store, lock=lock)
        assert released == [True]
        assert ScrapeRun.query.filter_by(source_key="fakeSource").count() == 0


class TestPublish:
    def test_publish_failure_keeps_previous_active(self, fake_env, monkeypatch):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        first = _scrape_run(fake_env)

        def boom(spec, run, st):
            raise RuntimeError("cleaner exploded")
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", boom)
        _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
        second = _scrape_run(fake_env)
        assert second.status == "publish_failed" and "cleaner exploded" in second.error
        assert db.session.get(ScrapeRun, first.id).is_active is True
        assert second.is_active is False

    def test_manual_publish_of_held_run_logs_activity(self, fake_env):
        user = make_user(site_admin=True)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(fake_env)
        run = orchestrator.publish_run(held.id, user.id, storage=fake_env.store)
        assert run.status == "published" and run.decided_by_user_id == user.id
        assert UserActivity.query.filter_by(activity_type="scrape_published").count() == 1

    def test_discard(self, fake_env):
        user = make_user(site_admin=True)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(fake_env)
        assert orchestrator.discard_run(held.id, user.id).status == "discarded"
        assert UserActivity.query.filter_by(activity_type="scrape_discarded").count() == 1

    def test_publish_resets_consecutive_failures(self, fake_env):
        settings = orchestrator.settings_for("fakeSource")
        settings.consecutive_failures = 2
        db.session.commit()
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(fake_env)
        orchestrator.publish_run(held.id, storage=fake_env.store)
        assert orchestrator.settings_for("fakeSource").consecutive_failures == 0

    def test_publish_survives_reconcile_failure(self, fake_env, monkeypatch):
        # Fix round 1, item 1: reconcile_source_aliases() runs AFTER publish_run's commit, in its
        # own try/except -- a failure there must not undo or relabel an already-live publish.
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(fake_env)

        def boom(changed_by=None):
            raise RuntimeError("alias reconcile exploded")
        monkeypatch.setattr("data_viz.auth.auth_helpers.reconcile_source_aliases", boom)
        run = orchestrator.publish_run(held.id, storage=fake_env.store)
        assert run.status == "published" and run.is_active is True

    def test_an_older_held_version_cannot_replace_a_newer_live_one(self, fake_env):
        """Held runs pile up, and each was checked against whatever was live when it was held.
        Publish asks again against what is live now."""
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        older = _scrape_run(fake_env)
        _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
        newer = _scrape_run(fake_env)
        assert orchestrator.publish_problem(older) is None           # nothing is live yet
        orchestrator.publish_run(newer.id, storage=fake_env.store)
        assert "older than the live version" in orchestrator.publish_problem(older)
        with pytest.raises(ValueError, match="older than the live version"):
            orchestrator.publish_run(older.id, storage=fake_env.store)
        assert db.session.get(ScrapeRun, older.id).status == "held"
        assert orchestrator.active_run("fakeSource").id == newer.id and fake_env.rebuilt == [newer.id]

    def test_a_version_with_the_same_date_can_still_replace_the_live_one(self, fake_env):
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        first = _scrape_run(fake_env)
        orchestrator.publish_run(first.id, storage=fake_env.store)
        rows = fx.good_rows()
        rows[0]["Value"] = 9.0
        _scrape_returns(fake_env.tmp, rows, D(2024, 12, 31))
        reissue = _scrape_run(fake_env)
        assert orchestrator.publish_run(reissue.id, storage=fake_env.store).is_active

    def test_a_failure_after_the_rebuild_committed_does_not_call_a_live_version_failed(self, fake_env, monkeypatch):
        """The rebuild's own commit carries the flip. Something failing in the moment after it must
        not stamp "publish failed" on the version the site is now built from."""
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(fake_env)

        def commits_then_dies(spec, run, st):
            db.session.commit()
            raise RuntimeError("connection dropped")
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", commits_then_dies)
        run = orchestrator.publish_run(held.id, storage=fake_env.store)
        assert run.status == "published" and run.is_active and run.error is None

    def test_what_the_cleaners_warn_about_is_kept_on_the_run(self, fake_env, monkeypatch, capsys):
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(fake_env)

        def chatty(spec, run, st):
            print("Building fake target...")
            print("  ! 3 row(s) left out: not on the map")
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", chatty)
        run = orchestrator.publish_run(held.id, storage=fake_env.store)
        assert run.check_results[-1] == {"check": "rebuild", "level": "warn", "message": "3 row(s) left out: not on the map"}
        assert "Building fake target" in capsys.readouterr().out        # and it still reaches the worker's log

    def test_publish_failure_with_user_logs_activity(self, fake_env, monkeypatch):
        # Fix round 1, item 4: a failed user-initiated publish also logs a UserActivity row.
        user = make_user(site_admin=True)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(fake_env)

        def boom(spec, run, st):
            raise RuntimeError("cleaner exploded")
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", boom)
        run = orchestrator.publish_run(held.id, user.id, storage=fake_env.store)
        assert run.status == "publish_failed"
        assert UserActivity.query.filter_by(activity_type="scrape_publish_failed").count() == 1


class TestSourceWithoutACleaner:
    """A source collected ahead of its cleaner (the Ottawa sources): no TARGET_SOURCES entry reads
    it, so publishing must only mark the file as the current version. These run the REAL
    _rebuild_v1 (fake_env swaps it for a recorder) and fail if a rebuild is attempted --
    export_data_to_db(only=[]) would mean every target."""

    @pytest.fixture()
    def no_rebuild(self, fake_env, monkeypatch):
        from data_viz import generate_visuals as gv

        def refuse(*args, **kwargs):
            raise AssertionError("export_data_to_db ran for a source no target reads")
        monkeypatch.setattr(gv, "export_data_to_db", refuse)
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", orchestrator._rebuild_v1)
        assert registry.rebuild_targets(fake_env.spec) == []
        return fake_env

    def test_publish_activates_without_rebuilding(self, no_rebuild):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(no_rebuild.tmp, fx.good_rows(), D(2024, 12, 31))
        run = _scrape_run(no_rebuild)
        assert run.status == "published" and run.is_active and run.error is None
        assert orchestrator.active_run("fakeSource").id == run.id

    def test_published_version_makes_an_identical_rescrape_no_new_data(self, no_rebuild):
        # Without a published version every nightly run would be a "first version" and pile up held.
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(no_rebuild.tmp, fx.good_rows(), D(2024, 12, 31))
        _scrape_run(no_rebuild)
        assert _scrape_run(no_rebuild).status == "no_new_data"

    def test_manual_publish_of_a_held_run(self, no_rebuild):
        user = make_user(site_admin=True)
        _scrape_returns(no_rebuild.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(no_rebuild)
        assert held.status == "held"
        run = orchestrator.publish_run(held.id, user.id, storage=no_rebuild.store)
        assert run.status == "published" and run.is_active

    def test_rollback_activates_the_target_without_rebuilding(self, no_rebuild):
        user = make_user(site_admin=True)
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(no_rebuild.tmp, fx.good_rows(), D(2024, 12, 31))
        first = _scrape_run(no_rebuild)
        _scrape_returns(no_rebuild.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
        second = _scrape_run(no_rebuild)
        assert second.is_active
        log_row = orchestrator.rollback_source("fakeSource", first.id, user.id, storage=no_rebuild.store)
        assert log_row.status == "published"
        assert orchestrator.active_run("fakeSource").id == first.id


class TestSeenOn:
    """What a scraper's "anything new?" check is given as the live version's date. A publisher that
    re-stamps a source without changing it must be pulled once, found identical, and then left alone
    -- not pulled again every night because the live version's own date never moved."""

    def _scrape(self, env, rows, scraped_on, until=D(2024, 12, 31), trigger="manual"):
        seen = {}

        def result(ctx):
            seen["active"] = ctx.active
            path = fx.write_csv(f"{ctx.work_dir}/out.csv", rows)
            return ScrapeResult.new_data(path, until, scraped_on)
        fx.FAKE_SCRAPE_RESULT["result"] = result
        run = _scrape_run(env, trigger)
        return run, seen.get("active")

    def test_first_run_has_no_active_version(self, fake_env):
        _, active = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        assert active is None

    def test_live_version_date_is_passed_when_nothing_else_was_seen(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        _, active = self._scrape(fake_env, fx.good_rows(extra_year="2025"), D(2026, 9, 8), until=D(2025, 12, 31))
        assert active.scraped_on == D(2026, 9, 1)

    def test_an_identical_later_pull_moves_the_date_forward(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        first, _ = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        same, _ = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 8))       # re-stamped, same content
        assert same.status == "no_new_data" and same.scraped_on == D(2026, 9, 8)
        _, active = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 8))
        assert active.scraped_on == D(2026, 9, 8)                            # the next check sees 09-08
        assert db.session.get(ScrapeRun, first.id).scraped_on == D(2026, 9, 1)   # the live row is untouched

    def test_a_held_newer_version_does_not_count(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        orchestrator.set_setting("fakeSource", "auto_publish", False, None)
        held, _ = self._scrape(fake_env, fx.good_rows(extra_year="2025"), D(2026, 9, 8), until=D(2025, 12, 31))
        assert held.status == "held"
        _, active = self._scrape(fake_env, fx.good_rows(extra_year="2025"), D(2026, 9, 8), until=D(2025, 12, 31))
        assert active.scraped_on == D(2026, 9, 1)     # still unpublished: keep pulling until someone decides

    def test_after_a_rollback_only_pulls_identical_to_the_restored_version_count(self, fake_env):
        user = make_user(site_admin=True)
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        first, _ = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        self._scrape(fake_env, fx.good_rows(extra_year="2025"), D(2026, 9, 8), until=D(2025, 12, 31))
        self._scrape(fake_env, fx.good_rows(extra_year="2025"), D(2026, 9, 15), until=D(2025, 12, 31))   # identical to v2
        orchestrator.rollback_source("fakeSource", first.id, user.id, storage=fake_env.store)
        _, active = self._scrape(fake_env, fx.good_rows(extra_year="2025"), D(2026, 9, 15), until=D(2025, 12, 31))
        assert active.scraped_on == D(2026, 9, 1)     # 09-15 was seen with v2's content, not the restored v1's

    def test_a_live_upload_gives_the_change_check_no_date(self, fake_env):
        """An upload is dated the day it was uploaded. Handed to a scraper as "already seen", it made
        every night's check answer "nothing new" when the uploaded file was older than what the source
        already had. With no date the next scrape pulls, and tier 2 decides."""
        user = make_user(site_admin=True)
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        path = fx.write_csv(fake_env.tmp / "up.csv", fx.good_rows())
        run = orchestrator.create_upload_run("fakeSource", path, "up.csv", D(2024, 12, 31), user.id, storage=fake_env.store)
        assert orchestrator.process_upload(run.id, storage=fake_env.store).is_active
        same, active = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        assert active.scraped_on is None and active.data_until == D(2024, 12, 31)
        assert same.status == "no_new_data"
        _, active = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        assert active.scraped_on == D(2026, 9, 1)      # the pull that found it identical is what was seen

    def test_an_identical_upload_does_not_count(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        first, _ = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        db.session.add(ScrapeRun(source_key="fakeSource", trigger=ScrapeRun.TRIGGER_UPLOAD,
                                 status=ScrapeRun.STATUS_NO_NEW_DATA, content_hash=first.content_hash,
                                 scraped_on=D(2026, 10, 1)))
        db.session.commit()
        _, active = self._scrape(fake_env, fx.good_rows(), D(2026, 9, 1))
        assert active.scraped_on == D(2026, 9, 1)     # an upload's date is the day it was uploaded


class TestPublishGuards:
    def test_publish_of_rejected_run_raises(self, fake_env):
        run = ScrapeRun(source_key="fakeSource", trigger=ScrapeRun.TRIGGER_UPLOAD,
                        status=ScrapeRun.STATUS_REJECTED)
        db.session.add(run)
        db.session.commit()
        with pytest.raises(ValueError):
            orchestrator.publish_run(run.id, storage=fake_env.store)

    def test_publish_of_discarded_run_raises(self, fake_env):
        run = ScrapeRun(source_key="fakeSource", trigger=ScrapeRun.TRIGGER_UPLOAD,
                        status=ScrapeRun.STATUS_DISCARDED)
        db.session.add(run)
        db.session.commit()
        with pytest.raises(ValueError):
            orchestrator.publish_run(run.id, storage=fake_env.store)


class TestUpload:
    def test_upload_valid_then_processed(self, fake_env):
        user = make_user(site_admin=True)
        path = fx.write_csv(fake_env.tmp / "up.csv", fx.good_rows())
        run = orchestrator.create_upload_run("fakeSource", path, "up.csv", D(2024, 12, 31), user.id, storage=fake_env.store)
        assert run.status == "validating" and "/incoming/" in run.s3_key
        run = orchestrator.process_upload(run.id, storage=fake_env.store)
        assert run.status == "held" and "/scrapes/" in run.s3_key

    def test_upload_invalid_rejected_never_archived(self, fake_env):
        user = make_user(site_admin=True)
        path = fx.write_csv(fake_env.tmp / "up.csv", [{"Region": "Alberta"}])
        run = orchestrator.create_upload_run("fakeSource", path, "up.csv", D(2024, 12, 31), user.id, storage=fake_env.store)
        run = orchestrator.process_upload(run.id, storage=fake_env.store)
        assert run.status == "rejected" and "/rejected/" in run.s3_key
        assert not any("/scrapes/" in str(p) for p in (fake_env.tmp / "bucket").rglob("*"))

    def test_process_upload_of_non_validating_run_is_noop(self, fake_env):
        run = ScrapeRun(source_key="fakeSource", trigger=ScrapeRun.TRIGGER_UPLOAD,
                        status=ScrapeRun.STATUS_HELD)
        db.session.add(run)
        db.session.commit()
        result = orchestrator.process_upload(run.id, storage=fake_env.store)
        assert result.status == "held" and result.id == run.id

    def test_flip_to_running_resets_started_at_so_sweep_cannot_catch_it_mid_processing(self, fake_env, monkeypatch):
        # A validating upload can sit in the single-lane scrape queue past its source's time limit +
        # sweep margin before a worker actually picks it up. process_upload's started_at came from
        # create_upload_run's web-side insert; if it isn't reset the moment the run flips to
        # "running", sweep_stuck_runs (beat, hourly) sees a stale started_at and reaps it as "worker
        # lost" the instant real processing begins. Simulate the concurrent sweep by calling it from
        # inside a tier1 spy, right after the flip's own commit.
        user = make_user(site_admin=True)
        path = fx.write_csv(fake_env.tmp / "up.csv", fx.good_rows())
        run = orchestrator.create_upload_run("fakeSource", path, "up.csv", D(2024, 12, 31), user.id, storage=fake_env.store)
        run.started_at = datetime.datetime(2020, 1, 1)
        db.session.commit()

        from data_scraping import checks
        original_tier1 = checks.tier1
        swept_mid_flight = []

        def spy_tier1(*a, **kw):
            swept_mid_flight.append(orchestrator.sweep_stuck_runs(now=orchestrator._now()))
            return original_tier1(*a, **kw)
        monkeypatch.setattr(checks, "tier1", spy_tier1)

        orchestrator.process_upload(run.id, storage=fake_env.store)
        assert swept_mid_flight == [0]


    def test_a_failure_while_checking_is_recorded_on_the_run(self, fake_env, monkeypatch):
        user = make_user(site_admin=True)
        path = fx.write_csv(fake_env.tmp / "up.csv", fx.good_rows())
        run = orchestrator.create_upload_run("fakeSource", path, "up.csv", D(2024, 12, 31), user.id, storage=fake_env.store)

        def gone(key, dest):
            raise RuntimeError("archive is down")
        monkeypatch.setattr(fake_env.store, "get_to", gone)
        run = orchestrator.process_upload(run.id, storage=fake_env.store)
        assert run.status == "failed" and "archive is down" in run.error and run.finished_at

    def test_an_upload_that_could_not_be_queued_is_closed(self, fake_env):
        user = make_user(site_admin=True)
        path = fx.write_csv(fake_env.tmp / "up.csv", fx.good_rows())
        run = orchestrator.create_upload_run("fakeSource", path, "up.csv", D(2024, 12, 31), user.id, storage=fake_env.store)
        run = orchestrator.fail_upload(run.id, "could not be queued")
        assert run.status == "failed" and run.error == "could not be queued"
        held = _run(status=ScrapeRun.STATUS_HELD)
        assert orchestrator.fail_upload(held.id, "x").status == "held"      # only a run still waiting


@pytest.fixture()
def history_env(fake_env, monkeypatch):
    """The fake source, able to take history: a file is "in the old layout" when it has an Era
    column, which only the history check accepts for a month before 2024."""
    import dataclasses
    import pandas

    def history_check(path, data_until):
        if "Era" in pandas.read_csv(path).columns and data_until >= D(2024, 1, 1):
            raise ValueError("old layout in a current month")

    spec = dataclasses.replace(fake_env.spec, contract=dataclasses.replace(fake_env.spec.contract, history=history_check))
    monkeypatch.setitem(registry.SOURCES, spec.key, spec)
    added = []
    monkeypatch.setitem(orchestrator.HISTORY_REBUILDERS, "v1", lambda s, run, st: added.append(run.id))
    fake_env.spec, fake_env.added = spec, added
    fake_env.user = make_user(site_admin=True)
    orchestrator.set_setting("fakeSource", "auto_publish", True, None)
    _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
    fake_env.live = _scrape_run(fake_env)
    orchestrator.set_setting("fakeSource", "auto_publish", False, None)
    return fake_env


def _history_upload(env, until=D(2023, 12, 31), rows=None, name="old.csv"):
    path = fx.write_csv(env.tmp / name, rows or fx.good_rows())
    run = orchestrator.create_upload_run("fakeSource", path, name, until, env.user.id, history=True, storage=env.store)
    return orchestrator.process_upload(run.id, storage=env.store)


class TestHistoryUpload:
    """A file older than the live version, added to the history: it is published without ever
    becoming the live version."""

    def test_it_is_held_like_any_upload_and_marked_as_history(self, history_env):
        run = _history_upload(history_env)
        assert (run.trigger, run.status) == ("history", "held") and "/scrapes/" in run.s3_key
        assert [c["level"] for c in run.check_results] == ["pass", "pass"]
        assert history_env.added == [] and history_env.rebuilt == [history_env.live.id]

    def test_publishing_adds_it_and_leaves_the_live_version_alone(self, history_env):
        run = _history_upload(history_env)
        run = orchestrator.publish_run(run.id, history_env.user.id, storage=history_env.store)
        assert run.status == "published" and not run.is_active
        assert orchestrator.active_run("fakeSource").id == history_env.live.id
        assert history_env.added == [run.id]
        assert history_env.rebuilt == [history_env.live.id]       # the normal rebuild did not run again
        log = UserActivity.query.filter_by(activity_type="scrape_published").order_by(UserActivity.id.desc()).first()
        assert "history" in log.details

    def test_with_auto_publish_it_goes_straight_in(self, history_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        run = _history_upload(history_env)
        assert run.status == "published" and not run.is_active and history_env.added == [run.id]

    def test_a_file_that_is_not_older_than_the_live_version_is_refused(self, history_env):
        run = _history_upload(history_env, until=D(2025, 12, 31))
        assert run.status == "rejected" and "/rejected/" in run.s3_key
        assert "not from a month before the live version's" in run.check_results[-1]["message"]
        assert history_env.added == []

    def test_a_file_from_the_live_versions_own_month_is_refused(self, history_env):
        """Older by date is not enough: the ingest works by month, so a mid-month file would replace
        the live month's rows while the page says the live version does not change."""
        run = _history_upload(history_env, until=D(2025, 12, 15))
        assert run.status == "rejected" and history_env.added == []
        assert _history_upload(history_env, until=D(2025, 11, 30), name="november.csv").status == "held"

    def test_a_held_older_file_is_asked_again_when_it_is_published(self, history_env):
        """Held while a later version was live; by the time someone publishes it, a roll back has
        made its own month the live one."""
        run = _history_upload(history_env, until=D(2025, 11, 30), name="november.csv")
        history_env.live.data_until = D(2025, 11, 30)
        db.session.commit()
        with pytest.raises(ValueError, match="not from a month before"):
            orchestrator.publish_run(run.id, history_env.user.id, storage=history_env.store)
        assert history_env.added == []

    def test_it_is_checked_in_the_layout_of_its_month(self, history_env):
        old_layout = [dict(row, Era="old") for row in fx.good_rows()]
        assert _history_upload(history_env, until=D(2023, 12, 31), rows=old_layout).status == "held"
        refused = _history_upload(history_env, until=D(2024, 6, 30), rows=old_layout, name="mid.csv")
        assert refused.status == "rejected" and "old layout in a current month" in refused.check_results[0]["message"]

    def test_the_same_file_twice_is_not_added_twice(self, history_env):
        first = _history_upload(history_env)
        again = _history_upload(history_env)
        assert again.status == "no_new_data" and str(first.id) in again.check_results[-1]["message"]

    def test_a_source_that_takes_no_history_refuses_the_mode(self, fake_env):
        user = make_user(site_admin=True)
        path = fx.write_csv(fake_env.tmp / "old.csv", fx.good_rows())
        with pytest.raises(ValueError, match="history"):
            orchestrator.create_upload_run("fakeSource", path, "old.csv", D(2023, 12, 31), user.id, history=True,
                                           storage=fake_env.store)
        assert ScrapeRun.query.count() == 0

    def test_history_is_never_something_to_roll_back_to(self, history_env):
        run = _history_upload(history_env)
        orchestrator.publish_run(run.id, history_env.user.id, storage=history_env.store)
        assert orchestrator.rollback_candidates("fakeSource") == []
        # The orchestrator refuses it too, not only the page that lists the candidates.
        with pytest.raises(ValueError, match="published version"):
            orchestrator.rollback_source("fakeSource", run.id, history_env.user.id, storage=history_env.store)
        assert orchestrator.active_run("fakeSource").id == history_env.live.id

    def test_a_failed_add_is_reported_and_changes_nothing(self, history_env, monkeypatch):
        def boom(spec, run, store):
            raise RuntimeError("ingest broke")
        monkeypatch.setitem(orchestrator.HISTORY_REBUILDERS, "v1", boom)
        run = _history_upload(history_env)
        run = orchestrator.publish_run(run.id, history_env.user.id, storage=history_env.store)
        assert run.status == "publish_failed" and "ingest broke" in run.error
        assert orchestrator.active_run("fakeSource").id == history_env.live.id


class TestRollback:
    def test_rollback_reactivates_and_pins(self, fake_env):
        user = make_user(site_admin=True)
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        first = _scrape_run(fake_env)
        _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
        second = _scrape_run(fake_env)
        log_row = orchestrator.rollback_source("fakeSource", first.id, user.id, storage=fake_env.store)
        assert log_row.trigger == "rollback" and log_row.rollback_of_run_id == first.id
        assert db.session.get(ScrapeRun, first.id).is_active and not db.session.get(ScrapeRun, second.id).is_active
        assert orchestrator.settings_for("fakeSource").auto_publish is False
        assert UserActivity.query.filter_by(activity_type="scrape_rollback").count() == 1

    def test_cannot_roll_back_to_unpublished(self, fake_env):
        user = make_user(site_admin=True)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        held = _scrape_run(fake_env)
        with pytest.raises(ValueError):
            orchestrator.rollback_source("fakeSource", held.id, user.id, storage=fake_env.store)

    def test_candidates_exclude_rollback_rows_and_active(self, fake_env):
        user = make_user(site_admin=True)
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        first = _scrape_run(fake_env)
        _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
        second = _scrape_run(fake_env)
        assert [r.id for r in orchestrator.rollback_candidates("fakeSource")] == [first.id]

    def test_rollback_failure_keeps_previous_active_and_logs(self, fake_env, monkeypatch):
        # Symmetric with publish_run's failure path: a failed rollback must not touch is_active (the
        # SAVEPOINT harness makes the app-level rollback() safe here) and, for a user-initiated
        # rollback, logs a scrape_rollback_failed UserActivity alongside the publish_failed log row.
        user = make_user(site_admin=True)
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        first = _scrape_run(fake_env)
        _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
        second = _scrape_run(fake_env)

        def boom(spec, run, st):
            raise RuntimeError("rebuild exploded")
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", boom)
        log_row = orchestrator.rollback_source("fakeSource", first.id, user.id, storage=fake_env.store)
        assert log_row.status == "publish_failed" and "rebuild exploded" in log_row.error
        assert db.session.get(ScrapeRun, second.id).is_active is True
        assert db.session.get(ScrapeRun, first.id).is_active is False
        assert UserActivity.query.filter_by(activity_type="scrape_rollback_failed").count() == 1

    def test_a_failure_after_the_rebuild_committed_does_not_call_the_roll_back_failed(self, fake_env, monkeypatch):
        user = make_user(site_admin=True)
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        first = _scrape_run(fake_env)
        _scrape_returns(fake_env.tmp, fx.good_rows(extra_year="2025"), D(2025, 12, 31))
        _scrape_run(fake_env)

        def commits_then_dies(spec, run, st):
            db.session.commit()
            raise RuntimeError("connection dropped")
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", commits_then_dies)
        log_row = orchestrator.rollback_source("fakeSource", first.id, user.id, storage=fake_env.store)
        assert log_row.status == "published" and orchestrator.active_run("fakeSource").id == first.id

    def test_rollback_failure_before_any_settings_row_leaves_previous_active(self, fake_env, monkeypatch):
        # Review fix round 1: settings_for() commits when it has to CREATE the SourceSettings row. If
        # rollback_source fetched it only after queuing the is_active flips, that implicit commit would
        # persist the flips ahead of the rebuild, making a later rebuild failure unrecoverable. No
        # set_setting()/auto_publish call here on purpose -- the row must not exist yet.
        first = _run(status=ScrapeRun.STATUS_PUBLISHED, is_active=False, data_until=D(2024, 12, 31))
        second = _run(status=ScrapeRun.STATUS_PUBLISHED, is_active=True, data_until=D(2025, 12, 31))
        db.session.commit()
        assert db.session.get(SourceSettings, "fakeSource") is None

        def boom(spec, run, st):
            raise RuntimeError("rebuild exploded")
        monkeypatch.setitem(orchestrator.REBUILDERS, "v1", boom)
        log_row = orchestrator.rollback_source("fakeSource", first.id, None, storage=fake_env.store)
        assert log_row.status == "publish_failed" and "rebuild exploded" in log_row.error
        assert db.session.get(ScrapeRun, second.id).is_active is True
        assert db.session.get(ScrapeRun, first.id).is_active is False


def test_sweep_marks_stuck_runs_failed(fake_env):
    run = ScrapeRun(source_key="fakeSource", trigger="schedule", status="running",
                    started_at=datetime.datetime(2026, 9, 24, 1, 0))
    db.session.add(run)
    db.session.commit()
    assert orchestrator.sweep_stuck_runs(now=datetime.datetime(2026, 9, 24, 3, 0)) == 1
    assert run.status == "failed" and "worker lost" in run.error


def test_sweep_leaves_stale_validating_run_alone(fake_env):
    # Fix round 1, item 3: a "validating" upload is just queued, not yet claimed by a worker, and
    # the single-lane queue can keep it waiting well past a run's own time limit.
    run = ScrapeRun(source_key="fakeSource", trigger=ScrapeRun.TRIGGER_UPLOAD, status="validating",
                    started_at=datetime.datetime(2026, 9, 24, 1, 0))
    db.session.add(run)
    db.session.commit()
    assert orchestrator.sweep_stuck_runs(now=datetime.datetime(2026, 9, 24, 3, 0)) == 0
    assert run.status == "validating"


def test_sweep_closes_an_upload_no_worker_ever_picked_up(fake_env):
    """Its queue message was lost: nothing would move it on, and it can be neither published nor
    discarded. It does not count as the source failing."""
    run = ScrapeRun(source_key="fakeSource", trigger=ScrapeRun.TRIGGER_UPLOAD, status="validating",
                    started_at=datetime.datetime(2026, 9, 24, 1, 0))
    db.session.add(run)
    db.session.commit()
    assert orchestrator.sweep_stuck_runs(now=datetime.datetime(2026, 9, 24, 8, 0)) == 1
    assert run.status == "failed" and "never picked up" in run.error
    assert orchestrator.settings_for("fakeSource").consecutive_failures == 0


# --- Task 13: bootstrap-sources ---------------------------------------------------------------
#

class TestBootstrap:
    def test_uploads_newest_as_active_and_is_idempotent(self, fake_env, tmp_path):
        out = tmp_path / "output"; out.mkdir()
        (out / "20260101_20251231_fakeSource.csv").write_text("a\n1\n")
        (out / "20260201_20260131_fakeSource.csv").write_text("a\n2\n")
        (out / "Drug Checking Data Harmonization- Cycle 2.xlsx").write_text("ignored")
        stats = orchestrator.bootstrap_sources(str(out), storage=fake_env.store)
        assert stats == {"uploaded": 2, "skipped": 0}
        runs = ScrapeRun.query.filter_by(source_key="fakeSource").order_by(ScrapeRun.data_until).all()
        assert [r.is_active for r in runs] == [False, True]
        assert all(r.trigger == "bootstrap" and r.status == "published" for r in runs)
        assert orchestrator.bootstrap_sources(str(out), storage=fake_env.store) == {"uploaded": 0, "skipped": 2}


class TestBootstrapSourcesCli:
    """`flask bootstrap-sources` -- the one-time prod runbook step (DEPLOY_LIGHTSAIL.md SS12)."""

    def _run(self, app, *args):
        return app.test_cli_runner().invoke(args=["bootstrap-sources", *args])

    def test_missing_directory_exits_nonzero_with_clear_message_not_a_traceback(self, app, db_session):
        result = self._run(app, "--dir", "/no/such/directory/at/all")
        assert result.exit_code != 0
        assert "directory not found" in result.output.lower()
        assert result.exc_info is None or not issubclass(result.exc_info[0], FileNotFoundError)

    def test_warns_for_every_registered_source_still_missing_an_active_version(self, app, db_session, tmp_path, monkeypatch):
        # An empty (but existing) output/ dir: nothing gets archived, so every registered source --
        # including our fake one -- is still missing an active version afterwards.
        spec = fx.fake_spec()
        monkeypatch.setitem(registry.SOURCES, spec.key, spec)
        monkeypatch.setattr(storage_mod, "get_storage", lambda: storage_mod.LocalStorage(tmp_path / "bucket"))
        out = tmp_path / "output"; out.mkdir()
        result = self._run(app, "--dir", str(out))
        assert result.exit_code == 0
        assert f"WARNING: {spec.key} has no active version" in result.output

    def test_no_warning_once_a_source_has_an_active_version(self, app, db_session, tmp_path, monkeypatch):
        spec = fx.fake_spec()
        monkeypatch.setitem(registry.SOURCES, spec.key, spec)
        monkeypatch.setattr(storage_mod, "get_storage", lambda: storage_mod.LocalStorage(tmp_path / "bucket"))
        out = tmp_path / "output"; out.mkdir()
        (out / "20260101_20251231_fakeSource.csv").write_text("a\n1\n")
        result = self._run(app, "--dir", str(out))
        assert result.exit_code == 0
        assert f"WARNING: {spec.key}" not in result.output


# --- Task 10: nightly report ------------------------------------------------------------------
#
# Deviation from brief: the brief's tests call `_run(fake_env)`, which collides with Task 1's
# `_run(source_key, **kw)` helper already defined above; using `_scrape_run(fake_env)` instead
# (the same rename Task 7 already made for this reason).

class TestReport:
    def test_recipients_are_active_subscribed_site_admins(self, db_session):
        from data_scraping.report import report_recipients
        yes = make_user(site_admin=True); yes.data_report_subscribed = True
        demoted = make_user(site_admin=False); demoted.data_report_subscribed = True
        gone = make_user(site_admin=True, status=User.STATUS_DEACTIVATED); gone.data_report_subscribed = True
        make_user(site_admin=True)   # not subscribed
        db.session.flush()
        assert report_recipients() == [yes.email]

    def test_report_sent_even_when_nothing_ran(self, db_session, monkeypatch):
        from data_scraping import report
        sent = []
        monkeypatch.setattr(report, "send_ses_email", lambda to, subject, html: sent.append((to, subject, html)) or True)
        u = make_user(site_admin=True); u.data_report_subscribed = True
        db.session.flush()
        report.send_nightly_report(now=datetime.datetime(2026, 9, 25, 12, 0))
        assert len(sent) == 1 and "nothing ran" in sent[0][2].lower()

    def test_a_restricted_source_is_left_out_for_admins_outside_its_agreement(self, db_session, monkeypatch):
        # The report carries every source's status and check messages (row counts). An admin who may
        # not see a restricted source gets a copy without it; an admin in the holding group gets it all.
        from data_scraping import report
        from tests.factories import add_membership, make_restricted_source
        spec = registry.get_source("drugChecking")
        _, group = make_restricted_source(name=spec.data_source_name)
        inside = make_user(site_admin=True); inside.data_report_subscribed = True
        outside = make_user(site_admin=True); outside.data_report_subscribed = True
        add_membership(inside, group)
        now = datetime.datetime(2026, 9, 25, 12, 0)
        db.session.add(ScrapeRun(source_key="drugChecking", trigger="upload", status="held",
                                 started_at=now - datetime.timedelta(hours=2), finished_at=now - datetime.timedelta(hours=1),
                                 check_results=[{"check": "row_count", "level": "fail", "message": "rows dropped 4812 -> 12"}]))
        db.session.flush()
        sent = {}
        monkeypatch.setattr(report, "send_ses_email", lambda to, subject, html: sent.update({tuple(to): (subject, html)}) or True)
        assert report.send_nightly_report(now=now) == "sent to 2"
        assert set(sent) == {(inside.email,), (outside.email,)}          # two emails, never one shared one
        full, trimmed = sent[(inside.email,)], sent[(outside.email,)]
        assert spec.label in full[1] and "4812" in full[1] and "1 issue" in full[0]
        assert spec.label not in trimmed[1] and "4812" not in trimmed[1] and "0 issues" in trimmed[0]
        assert registry.get_source("bcDrugSense").label in trimmed[1]    # the rest of the report is intact

    def test_without_a_restricted_source_everyone_shares_one_email(self, db_session, monkeypatch):
        from data_scraping import report
        sent = []
        monkeypatch.setattr(report, "send_ses_email", lambda to, subject, html: sent.append(to) or True)
        for _ in range(3):
            make_user(site_admin=True).data_report_subscribed = True
        db.session.flush()
        assert report.send_nightly_report(now=datetime.datetime(2026, 9, 25, 12, 0)) == "sent to 3"
        assert len(sent) == 1 and len(sent[0]) == 3

    def test_a_failed_send_is_reported(self, db_session, monkeypatch):
        from data_scraping import report
        monkeypatch.setattr(report, "send_ses_email", lambda to, subject, html: False)
        make_user(site_admin=True).data_report_subscribed = True
        db.session.flush()
        assert report.send_nightly_report(now=datetime.datetime(2026, 9, 25, 12, 0)) == "SES send failed for 1 of 1 (see logs)"

    def test_collect_sections(self, fake_env):
        orchestrator.set_setting("fakeSource", "auto_publish", True, None)
        _scrape_returns(fake_env.tmp, fx.good_rows(), D(2024, 12, 31))
        published = _scrape_run(fake_env)
        fx.FAKE_SCRAPE_RESULT.clear()
        fx.FAKE_SCRAPE_RESULT["raise"] = RuntimeError("boom")
        _scrape_run(fake_env)
        from data_scraping.report import collect_report
        data = collect_report(orchestrator._now() + datetime.timedelta(minutes=1))
        assert len(data["ran"]) == 2
        assert data["updated"][0]["source"] == "Fake Source"
        assert data["issues"][0]["status"] == "failed"

    def test_history_is_reported_as_history_and_is_not_new_data(self, history_env):
        """An older month added to the history does not move the source's dates, and it does not
        make a source that has had nothing new look fresh."""
        from data_scraping.report import collect_report, render_report
        history_env.live.finished_at = datetime.datetime(2026, 1, 1)
        db.session.commit()
        run = _history_upload(history_env)
        orchestrator.publish_run(run.id, history_env.user.id, storage=history_env.store)
        data = collect_report(orchestrator._now() + datetime.timedelta(minutes=1))
        added = [u for u in data["updated"] if u["history"]]
        assert [(u["source"], u["to"]) for u in added] == [("Fake Source", D(2023, 12, 31))]
        status = {row["key"]: row for row in data["status"]}
        assert status["fakeSource"]["stale"] and status["fakeSource"]["stale_days"] > 30
        _, html = render_report(data)
        assert "older data added" in html and "2025-12-31 →" not in html

    def test_a_version_published_by_hand_the_next_day_is_reported(self, fake_env):
        """Held at 01:00 on the 23rd (that morning's report lists it as held), published at 10:00.
        The report of the 24th must list it as updated although it STARTED before that window."""
        from data_scraping.report import collect_report
        dt = datetime.datetime
        db.session.add(ScrapeRun(source_key="fakeSource", trigger="schedule", status="published", is_active=True,
                                 data_until=D(2026, 8, 31), started_at=dt(2026, 9, 23, 1, 0), finished_at=dt(2026, 9, 23, 10, 0)))
        db.session.add(ScrapeRun(source_key="fakeSource", trigger="schedule", status="publish_failed", error="boom",
                                 data_until=D(2026, 9, 30), started_at=dt(2026, 9, 23, 1, 5), finished_at=dt(2026, 9, 23, 10, 5)))
        db.session.add(ScrapeRun(source_key="fakeSource", trigger="schedule", status="held",        # already reported, not again
                                 started_at=dt(2026, 9, 23, 1, 10), finished_at=dt(2026, 9, 23, 1, 12)))
        db.session.commit()
        data = collect_report(dt(2026, 9, 24, 6, 0))
        assert [u["to"] for u in data["updated"]] == [D(2026, 8, 31)]
        assert [i["status"] for i in data["issues"]] == ["publish_failed"]
        assert len(data["ran"]) == 2

    def test_a_roll_back_does_not_make_a_source_look_freshly_updated(self, fake_env):
        from data_scraping.report import collect_report
        dt = datetime.datetime
        old = ScrapeRun(source_key="fakeSource", trigger="upload", status="published", is_active=True,
                        data_until=D(2024, 1, 1), started_at=dt(2026, 1, 1), finished_at=dt(2026, 1, 1))
        db.session.add(old)
        db.session.flush()
        db.session.add(ScrapeRun(source_key="fakeSource", trigger="rollback", status="published", rollback_of_run_id=old.id,
                                 started_at=dt(2026, 9, 23, 9, 0), finished_at=dt(2026, 9, 23, 9, 1)))
        db.session.commit()
        status = {row["key"]: row for row in collect_report(dt(2026, 9, 24, 6, 0))["status"]}
        assert status["fakeSource"]["stale"] and status["fakeSource"]["stale_days"] > 30

    def test_staleness_flag(self, fake_env):
        run = ScrapeRun(source_key="fakeSource", trigger="upload", status="published", is_active=True,
                        data_until=D(2024, 1, 1), started_at=datetime.datetime(2026, 1, 1), finished_at=datetime.datetime(2026, 1, 1))
        db.session.add(run); db.session.commit()
        from data_scraping.report import collect_report
        status = {row["key"]: row for row in collect_report(datetime.datetime(2026, 9, 24))["status"]}
        assert status["fakeSource"]["stale_days"] > 30 and status["fakeSource"]["stale"]


class TestRunWords:
    """A run's status and trigger are a closed set: a misspelt one would be read by every query that
    filters on them as "none of the above"."""

    def test_an_unknown_status_or_trigger_is_refused(self, fake_env):
        with pytest.raises(ValueError, match="status"):
            ScrapeRun(source_key="fakeSource", trigger="manual", status="publised")
        with pytest.raises(ValueError, match="trigger"):
            ScrapeRun(source_key="fakeSource", trigger="scheduled", status="held")
        run = _run(status=ScrapeRun.STATUS_HELD)
        with pytest.raises(ValueError):
            run.status = "done"

    def test_every_word_the_model_names_is_accepted(self, fake_env):
        for status in ScrapeRun.STATUSES:
            ScrapeRun(source_key="fakeSource", trigger=ScrapeRun.TRIGGER_MANUAL, status=status)
        for trigger in ScrapeRun.TRIGGERS:
            ScrapeRun(source_key="fakeSource", trigger=trigger, status=ScrapeRun.STATUS_HELD)

    def test_live_triggers_are_the_ones_that_can_make_a_live_version(self):
        assert set(ScrapeRun.TRIGGERS) - set(ScrapeRun.LIVE_TRIGGERS) == {ScrapeRun.TRIGGER_ROLLBACK, ScrapeRun.TRIGGER_HISTORY}
