# The scrape pipeline's state machine. Celery tasks (celery_worker/tasks/data_collection.py) and the
# Data Updates routes are thin wrappers around these functions, which own every ScrapeRun transition.
#
#   run_source:     lock -> scrape -> tier 1 -> tier 2 -> archive -> publish | hold
#   create_upload_run/process_upload: incoming/ -> tier 1 -> tier 2 -> scrapes/ -> publish | hold
#                   (content identical to the live version is no_new_data and is never archived)
#   publish_run:    flip is_active + rebuild in ONE transaction (the FactWriter/DAS ingest commit is
#                   the commit); any failure rolls the flip back with it, so the site keeps serving
#                   the previous version.
#
# DATA_UPDATES.md (repository root) describes the states and what each action does to them.

import contextlib
import datetime
import io
import logging
import os
import re
import shutil
import sys
import tempfile
import traceback

from data_scraping import checks, registry, storage as storage_mod
from data_scraping.context import ActiveMeta, ScrapeContext
from data_viz.database import db
from data_viz.database.models import DataSources, ScrapeRun, SourceSettings, UserActivity

logger = logging.getLogger(__name__)

FAILURE_PAUSE_THRESHOLD = 3
SWEEP_MARGIN = datetime.timedelta(minutes=15)
# An upload waits as "validating" until the single-lane scrape worker reaches it, which can be a
# while behind a long scrape. Past this it was never going to be picked up (its message was lost).
VALIDATING_LIMIT = datetime.timedelta(hours=6)


def _now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def log_activity(user_id, activity_type, target_id, details):
    if user_id is None:
        return
    db.session.add(UserActivity(user_id=user_id, activity_type=activity_type,
                                activity_target_type="scrape_run", activity_target_id=target_id,
                                details=details[:5000]))


def settings_for(key):
    settings = db.session.get(SourceSettings, key)
    if settings is None:
        settings = SourceSettings(source_key=key)
        db.session.add(settings)
        db.session.commit()
    return settings


def set_setting(key, field, value, user_id):
    if field not in ("schedule_enabled", "auto_publish"):
        raise ValueError(field)
    settings = settings_for(key)
    setattr(settings, field, bool(value))
    if field == "schedule_enabled" and value:
        settings.paused_reason = None
        settings.consecutive_failures = 0
    settings.updated_by_user_id = user_id
    settings.updated_at = _now()
    log_activity(user_id, "source_setting_changed", None, f"{key}: {field} -> {bool(value)}")
    db.session.commit()
    return settings


def active_run(key):
    return ScrapeRun.query.filter_by(source_key=key, is_active=True).first()


def _seen_on(current):
    """The newest source date already compared against the live version's content: its own
    scraped_on, or that of a later run whose file turned out byte-identical to it (tier 2's
    no_new_data, which keeps that run's scraped_on and hash). This is what a scraper's "anything
    new?" check compares with -- without it, a publisher who re-stamps a source without changing it
    (Open Ottawa republishes unchanged tables every week) would be re-pulled in full every night,
    because the live version's own date never moves. Matching on the content hash keeps it right
    after a rollback: only runs identical to what is live NOW count. Only real scrapes count: an
    Upload is dated the day it was uploaded, which says nothing about the source, whether it is the
    live version itself or a later identical one. (Counting a live upload's date made every scraper
    answer "nothing new" until the source next changed, when the uploaded file was older than what
    the source already had.) None = nothing is known, so the next scrape pulls and tier 2 decides."""
    dates = [] if current.trigger == ScrapeRun.TRIGGER_UPLOAD else [current.scraped_on]
    if current.content_hash:
        dates.append(db.session.query(db.func.max(ScrapeRun.scraped_on))
                     .filter(ScrapeRun.source_key == current.source_key,
                             ScrapeRun.status == ScrapeRun.STATUS_NO_NEW_DATA,
                             ScrapeRun.trigger.in_((ScrapeRun.TRIGGER_SCHEDULE, ScrapeRun.TRIGGER_MANUAL)),
                             ScrapeRun.content_hash == current.content_hash).scalar())
    dates = [date for date in dates if date is not None]
    return max(dates) if dates else None


def _data_source_id(spec):
    row = DataSources.query.filter_by(name=spec.data_source_name).first()
    return row.id if row else None


def _default_lock(key, ttl):
    import redis
    client = redis.Redis.from_url(os.environ["CELERY_BROKER_URL"])
    name = f"scrape-lock:{key}"
    if not client.set(name, "1", nx=True, ex=ttl):
        return None
    return lambda: client.delete(name)


def _count_failure(settings):
    settings.consecutive_failures += 1
    if settings.consecutive_failures >= FAILURE_PAUSE_THRESHOLD and settings.schedule_enabled:
        settings.schedule_enabled = False
        settings.paused_reason = f"{FAILURE_PAUSE_THRESHOLD} consecutive failures"


def _record_failure(run, message, settings, counts=True):
    run.status = ScrapeRun.STATUS_FAILED
    run.error = message
    run.finished_at = _now()
    if counts:
        _count_failure(settings)
    db.session.commit()


def _materialize(store, key, work_dir):
    path = os.path.join(work_dir, storage_mod.materialized_name(key))
    store.get_to(key, path)
    return path


def _active_version(store, key, work_dir):
    current = active_run(key)
    if current is None or not current.s3_key:
        return current, None
    active_dir = os.path.join(work_dir, "active")
    os.makedirs(active_dir, exist_ok=True)
    path = _materialize(store, current.s3_key, active_dir)
    return current, checks.ActiveVersion(path=path, data_until=current.data_until, content_hash=current.content_hash)


def _archive(store, run, path, area):
    ext = os.path.splitext(path)[1].lstrip(".").lower()
    key = storage_mod.object_key(area, run.source_key, run.id, run.scraped_on, run.data_until, ext)
    store.put(path, key)
    return key


def _decide(spec, run, path, work_dir, store, settings):
    """Shared tail of scrape + upload once tier 1 has passed: tier 2 FIRST (content identical to the
    active version is no_new_data and is never archived), then archive to scrapes/, then hold/publish."""
    current, active = _active_version(store, spec.key, work_dir)
    outcome = checks.tier2(spec, path, run.data_until, run.content_hash, active)
    run.check_results = (run.check_results or []) + [r.to_dict() for r in outcome.results]
    run.previous_data_until = current.data_until if current else None
    if outcome.decision == checks.DECISION_NO_NEW_DATA:
        run.status = ScrapeRun.STATUS_NO_NEW_DATA
        run.finished_at = _now()
        db.session.commit()
        return run
    run.s3_key = _archive(store, run, path, "scrapes")
    db.session.commit()
    # Publishes itself only on an explicit "ok": anything else, a decision this code has never heard
    # of included, waits for a person.
    if not (outcome.decision == checks.DECISION_OK and settings.auto_publish):
        run.status = ScrapeRun.STATUS_HELD
        run.finished_at = _now()
        db.session.commit()
        return run
    return publish_run(run.id, storage=store)


def run_source(key, trigger, user_id=None, *, storage=None, lock=None):
    spec = registry.get_source(key)
    settings = settings_for(key)
    if trigger == ScrapeRun.TRIGGER_SCHEDULE and not settings.schedule_enabled:
        return None
    release = (lock or _default_lock)(key, spec.time_limit + 300)
    if release is None:
        # Another run of this source holds the lock, or a worker that was killed mid-run left it
        # behind (it expires by itself). Say so in the log instead of leaving "Queued" on the page
        # for good; it does not count towards the schedule's automatic pause.
        logger.warning("%s: %s run skipped, another run of this source holds its lock", key, trigger)
        run = ScrapeRun(source_key=key, trigger=trigger, triggered_by_user_id=user_id,
                        status=ScrapeRun.STATUS_FAILED, finished_at=_now(), data_source_id=_data_source_id(spec),
                        error="Not run: another run of this source was in progress, or one that was cut "
                              f"short has not been cleared yet. That clears by itself within "
                              f"{(spec.time_limit + 300) // 60} minutes; then run it again.")
        db.session.add(run)
        db.session.commit()
        return run
    run = None
    work_dir = None
    try:
        store = storage or storage_mod.get_storage()
        work_dir = tempfile.mkdtemp(prefix=f"scrape-{key}-")
        run = ScrapeRun(source_key=key, trigger=trigger, status=ScrapeRun.STATUS_RUNNING,
                        triggered_by_user_id=user_id, data_source_id=_data_source_id(spec))
        db.session.add(run)
        db.session.flush()
        if trigger == ScrapeRun.TRIGGER_MANUAL:
            log_activity(user_id, "scrape_run_now", run.id, f"Run now: {key}")
        db.session.commit()
        current = active_run(key)
        ctx = ScrapeContext(work_dir, ActiveMeta(current.data_until, _seen_on(current), current.s3_key) if current else None,
                            None, fetch_active=store.get_to)
        try:
            result = registry.resolve_scrape(spec)(ctx)
        finally:
            ctx.close()
        if result.kind == "no_new_data":
            run.status = ScrapeRun.STATUS_NO_NEW_DATA
            run.error = None
            run.check_results = [{"check": "source", "level": "pass", "message": result.reason}]
            run.finished_at = _now()
            settings.consecutive_failures = 0
            db.session.commit()
            return run
        run.data_until, run.scraped_on = result.data_until, result.scraped_on
        run.content_hash = checks.file_hash(result.path)
        tier1 = checks.tier1(result.path, spec.contract)
        run.check_results = [r.to_dict() for r in tier1.results if r.level != "notice"]
        run.notices = [r.to_dict() for r in tier1.results if r.level == "notice"] or None
        if not tier1.ok:
            run.s3_key = _archive(store, run, result.path, "rejected")
            _record_failure(run, "file failed structure checks", settings)
            return run
        db.session.commit()
        run = _decide(spec, run, result.path, work_dir, store, settings)
        # The count of failures in a row ends only when a run gets all the way through (tier 2 and
        # the archive included), and a publish that failed is one more of them: a source whose
        # nightly publish keeps failing must reach the automatic pause too.
        settings = settings_for(key)
        if run.status == ScrapeRun.STATUS_PUBLISH_FAILED:
            _count_failure(settings)
        else:
            settings.consecutive_failures = 0
        db.session.commit()
        return run
    except Exception:
        # Capture the id BEFORE rollback: rollback() expires/detaches `run`, and if the run row
        # itself never made it into the DB (e.g. the insert's own flush/commit raised -- a bad FK on
        # triggered_by_user_id, say), `run.id` is None and there's nothing to record a failure
        # against. In that case re-raise the ORIGINAL exception rather than masking it behind an
        # AttributeError from _record_failure(None, ...); the lock/work_dir cleanup below still runs.
        run_id = run.id if run is not None else None
        db.session.rollback()
        if run_id is None:
            raise
        run = db.session.get(ScrapeRun, run_id)
        if run is None:
            raise
        _record_failure(run, traceback.format_exc(), settings_for(key))
        return run
    finally:
        release()
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)


def create_upload_run(key, file_path, original_filename, data_until, user_id, *, history=False, storage=None):
    """`history`: the file is older than the live version and is to be added to the history (see
    _decide_history / publish_run). Only for a source whose contract has a history reader."""
    spec = registry.get_source(key)
    if history and not (registry.takes_history(spec) and spec.kind in HISTORY_REBUILDERS):
        raise ValueError(f"{key} takes no history uploads")
    store = storage or storage_mod.get_storage()
    trigger = ScrapeRun.TRIGGER_HISTORY if history else ScrapeRun.TRIGGER_UPLOAD
    run = ScrapeRun(source_key=key, trigger=trigger, status=ScrapeRun.STATUS_VALIDATING,
                    triggered_by_user_id=user_id, original_filename=original_filename[:255],
                    data_until=data_until, scraped_on=datetime.date.today(),
                    content_hash=checks.file_hash(file_path), data_source_id=_data_source_id(spec))
    db.session.add(run)
    db.session.flush()
    run.s3_key = _archive(store, run, file_path, "incoming")
    log_activity(user_id, "scrape_upload", run.id,
                 f"Uploaded {original_filename} for {key}{' as history' if history else ''} (data until {data_until})")
    db.session.commit()
    return run


def process_upload(run_id, *, storage=None):
    run = db.session.get(ScrapeRun, run_id)
    if run.status != ScrapeRun.STATUS_VALIDATING:
        return run   # already picked up (or past validating) -- no-op
    spec = registry.get_source(run.source_key)
    store = storage or storage_mod.get_storage()
    # Flip to running (and commit) before doing any work, so sweep_stuck_runs -- which only sweeps
    # status == running -- catches a worker that dies mid-validation, while a queued-but-untouched
    # upload (still "validating") is left alone. started_at must move to now in the SAME commit: it
    # was set at the web insert (create_upload_run), and the single-lane scrape queue can leave an
    # upload "validating" for a while before a worker picks it up -- without this reset, a run whose
    # queue wait already exceeded its time limit + margin would be swept as "worker lost" the instant
    # it actually starts running.
    run.status = ScrapeRun.STATUS_RUNNING
    run.started_at = _now()
    db.session.commit()
    work_dir = tempfile.mkdtemp(prefix=f"upload-{run.source_key}-")
    try:
        path = _materialize(store, run.s3_key, work_dir)
        history = run.trigger == ScrapeRun.TRIGGER_HISTORY
        tier1 = checks.tier1(path, spec.contract, history_until=run.data_until if history else None)
        run.check_results = [r.to_dict() for r in tier1.results if r.level != "notice"]
        run.notices = [r.to_dict() for r in tier1.results if r.level == "notice"] or None
        if not tier1.ok:
            run.s3_key = _archive(store, run, path, "rejected")
            run.status = ScrapeRun.STATUS_REJECTED
            run.finished_at = _now()
            db.session.commit()
            return run
        db.session.commit()
        if history:
            return _decide_history(spec, run, path, store, settings_for(run.source_key))
        return _decide(spec, run, path, work_dir, store, settings_for(run.source_key))   # archives to scrapes/
    except Exception:
        db.session.rollback()
        run = db.session.get(ScrapeRun, run_id)
        run.status = ScrapeRun.STATUS_FAILED
        run.error = traceback.format_exc()
        run.finished_at = _now()
        db.session.commit()
        return run
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _rebuild_v1(spec, run, store):
    # reconcile_source_aliases() deliberately does NOT run here: this function runs inside
    # publish_run's main try, whose except marks the run publish_failed and rolls back the flip.
    # If reconcile ran here, after export_data_to_db()'s own commit, a reconcile failure would roll
    # back only itself (SQLAlchemy has nothing left to undo) while publish_run's except would still
    # mark an already-live publish as publish_failed. publish_run calls reconcile separately, after
    # this function's commit has succeeded, in its own try/except that never touches run.status.
    from data_viz import generate_visuals as gv
    targets = registry.rebuild_targets(spec)
    if not targets:
        # A source collected ahead of its cleaner (no TARGET_SOURCES entry reads it): there is
        # nothing to rebuild, so publishing only marks this file as the current version -- the
        # caller's commit persists the flip. Never fall through with an empty list:
        # export_data_to_db(only=[]) means EVERY target.
        return
    work_dir = tempfile.mkdtemp(prefix=f"rebuild-{spec.key}-")
    try:
        for source in gv.sources_for_targets(targets):
            version = run if source == spec.key else active_run(source)
            if version is None or not version.s3_key:
                if gv.may_be_missing(source, targets):
                    continue   # its cleaner writes the figures of whichever sources are in
                raise FileNotFoundError(f"no active version of {source} (needed by {', '.join(targets)})")
            _materialize(store, version.s3_key, work_dir)
        with gv.use_output_dir(work_dir):
            gv.export_data_to_db(only=targets, strict=True)   # commits the is_active flip with the facts
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _rebuild_das(spec, run, store):
    from data_viz.das_ingest import ingest_das_file
    work_dir = tempfile.mkdtemp(prefix="rebuild-das-")
    try:
        path = _materialize(store, run.s3_key, work_dir)
        ingest_das_file(path, run.scraped_on, run.data_until, commit=True)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _rebuild_das_history(spec, run, store):
    """Add one older workbook to das_*: its own month goes in and nothing a newer file said changes
    (das_ingest.ingest_das_file, history=True)."""
    from data_viz.das_ingest import ingest_das_file
    work_dir = tempfile.mkdtemp(prefix="history-das-")
    try:
        path = _materialize(store, run.s3_key, work_dir)
        ingest_das_file(path, run.scraped_on, run.data_until, commit=True, history=True)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


class _Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


def _rebuild_noting_warnings(run, rebuild):
    """Run `rebuild()` and put what the cleaners warned about on the run. A cleaner prints its
    warnings as lines that start with "!" (rows left out, a spelling it has no mapping for, a
    neighbourhood the map does not have); in a pipeline rebuild those only reached the worker's log,
    so the page and the nightly report showed a clean Published. They still go to the log too."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(_Tee(sys.stdout, printed)):
        rebuild()
    warnings = [line.strip()[1:].strip() for line in printed.getvalue().splitlines() if line.strip().startswith("!")]
    if warnings:
        run.check_results = (run.check_results or []) + [
            checks.CheckResult("rebuild", checks.LEVEL_WARN, message).to_dict() for message in warnings]


REBUILDERS = {"v1": _rebuild_v1, "das": _rebuild_das}
# What publishing a HISTORY upload runs instead (a source kind with no entry takes none).
HISTORY_REBUILDERS = {"das": _rebuild_das_history}


_PUBLISHABLE_STATUSES = (ScrapeRun.STATUS_HELD, ScrapeRun.STATUS_RUNNING, ScrapeRun.STATUS_VALIDATING)


def _reconcile_after_commit(spec):
    # reconcile_source_aliases() runs AFTER the caller's flip has committed (is_active changed, the
    # rebuild's/replay's facts are in), and only for V1 sources (DAS has no source-alias concept). A
    # failure here never touches the run's status -- the publish/rollback already succeeded and is
    # live. Shared by publish_run and rollback_source so neither duplicates this guard.
    if spec.kind != "v1":
        return
    try:
        from data_viz.auth.auth_helpers import reconcile_source_aliases
        reconcile_source_aliases()
    except Exception:
        logger.exception("reconcile_source_aliases failed after publishing %s", spec.key)
        db.session.rollback()


def _month(day):
    return day.replace(day=1)


def publish_problem(run):
    """Why this run must not be published now, or None. The checks stored on a held run were made
    against whatever was live when it was held, and held runs pile up, so the two things that
    depend on the live version are asked again here, against the version that is live NOW:

    - a version older than the live one never replaces it. That would take the site back in time,
      and for DAS it would load an older month as current data over the newer records. Going back
      is what Roll back is for; an older DAS month goes in as "Older data";
    - an older file added to the history must still be from a month before the live version's (the
      ingest replaces by month: see _decide_history)."""
    live = active_run(run.source_key)
    if live is None or live.id == run.id or run.data_until is None or live.data_until is None:
        return None
    if run.trigger == ScrapeRun.TRIGGER_HISTORY:
        if not _month(run.data_until) < _month(live.data_until):
            return (f"this file (data until {run.data_until}) is not from a month before the live version's "
                    f"(data until {live.data_until}), so it cannot be added as older data. Discard it.")
        return None
    if run.data_until < live.data_until:
        return (f"this version (data until {run.data_until}) is older than the live version (data until "
                f"{live.data_until}). Discard it; to go back to an earlier version use Roll back.")
    return None


def publish_run(run_id, user_id=None, *, storage=None):
    run = db.session.get(ScrapeRun, run_id)
    if run.status not in _PUBLISHABLE_STATUSES:
        # held = manual publish of a previously-held run; running = the internal _decide()
        # auto-publish path (mid scrape/upload, before its own status transition).
        raise ValueError(f"run {run_id} is {run.status}, not publishable")
    problem = publish_problem(run)
    if problem:
        raise ValueError(f"run {run_id} not published: {problem}")
    spec = registry.get_source(run.source_key)
    store = storage or storage_mod.get_storage()
    previous = active_run(run.source_key)
    # A history upload is published INTO the history: the live version stays the live version.
    history = run.trigger == ScrapeRun.TRIGGER_HISTORY
    try:
        if not history:
            if previous is not None and previous.id != run.id:
                previous.is_active = False
                db.session.flush()   # partial unique index: clear the old active before setting the new
            run.is_active = True
        run.status = ScrapeRun.STATUS_PUBLISHED
        run.finished_at = _now()
        if user_id is not None:
            run.decided_by_user_id, run.decided_at = user_id, _now()
            log_activity(user_id, "scrape_published", run.id,
                         f"Published {run.source_key}{' history' if history else ''} (data until {run.data_until})")
        rebuilder = (HISTORY_REBUILDERS if history else REBUILDERS)[spec.kind]
        _rebuild_noting_warnings(run, lambda: rebuilder(spec, run, store))
        settings_for(run.source_key).consecutive_failures = 0
        db.session.commit()
    except Exception:
        db.session.rollback()
        run = db.session.get(ScrapeRun, run_id)
        if run.status == ScrapeRun.STATUS_PUBLISHED:
            # The rebuild's own commit went through (it carries this run's new status and the flip
            # with the facts), and something failed in the moment after it. The version IS live:
            # calling it "publish failed" would leave a live version with no roll back target, no
            # "new data" email and a log that says the opposite of the site.
            logger.exception("run %s was published, but finishing up afterwards failed", run_id)
            return run
        run.status = ScrapeRun.STATUS_PUBLISH_FAILED
        run.error = traceback.format_exc()
        run.finished_at = _now()
        if user_id is not None:
            log_activity(user_id, "scrape_publish_failed", run.id,
                        f"Publish failed for {run.source_key} run {run.id}: {run.error}")
        db.session.commit()
        return run

    _reconcile_after_commit(spec)
    return run


def _decide_history(spec, run, path, store, settings):
    """The tail of a history upload once its layout check has passed. It must be older than the
    live version (anything else is a normal upload), a file already in the archive is not added
    twice, and then it is held or published like any other run. No comparison with the live
    version: an older month is expected to differ from it."""
    live = active_run(spec.key)
    # By MONTH, not by day: the ingest keeps a newer record only where it came from a later month,
    # and replaces a whole month's quantitation and NPS rows. A file from the live version's own
    # month (a mid-month pull, say) would overwrite live data while promising not to.
    if live is None or run.data_until is None or not _month(run.data_until) < _month(live.data_until):
        newest = f"data until {live.data_until}" if live else "there is none yet"
        run.check_results = (run.check_results or []) + [checks.CheckResult(
            "history", "fail", f"not from a month before the live version's ({newest}): "
                               "upload this file as the newest data instead").to_dict()]
        run.s3_key = _archive(store, run, path, "rejected")
        run.status = ScrapeRun.STATUS_REJECTED
        run.finished_at = _now()
        db.session.commit()
        return run
    run.previous_data_until = live.data_until
    twin = (ScrapeRun.query
            .filter(ScrapeRun.source_key == spec.key, ScrapeRun.content_hash == run.content_hash, ScrapeRun.id != run.id,
                    ScrapeRun.status.in_((ScrapeRun.STATUS_PUBLISHED, ScrapeRun.STATUS_HELD)))
            .order_by(ScrapeRun.id).first())
    if twin is not None:
        run.check_results = (run.check_results or []) + [checks.CheckResult(
            "content", "pass", f"identical to run {twin.id}, which is already {twin.status}").to_dict()]
        run.status = ScrapeRun.STATUS_NO_NEW_DATA
        run.finished_at = _now()
        db.session.commit()
        return run
    run.check_results = (run.check_results or []) + [checks.CheckResult(
        "history", "pass", f"older than the live version ({live.data_until}), which stays live").to_dict()]
    run.s3_key = _archive(store, run, path, "scrapes")
    db.session.commit()
    if not settings.auto_publish:
        run.status = ScrapeRun.STATUS_HELD
        run.finished_at = _now()
        db.session.commit()
        return run
    return publish_run(run.id, storage=store)


def rollback_candidates(key):
    """Published runs of `key` a site admin may roll back to (newest first): anything that passed its
    checks and went live, except the currently active one, the rollback log rows themselves and
    history uploads (published, but never a live version)."""
    return (ScrapeRun.query
            .filter(ScrapeRun.source_key == key, ScrapeRun.status == ScrapeRun.STATUS_PUBLISHED,
                    ScrapeRun.trigger.in_(ScrapeRun.LIVE_TRIGGERS), ScrapeRun.is_active.is_(False))
            .order_by(ScrapeRun.data_until.desc(), ScrapeRun.id.desc()).all())


def live_lineages(key):
    """{run id: [the versions whose data was loaded while that run was the live one, in the order
    they went live, ending with the run itself]}, read off the run log in the order things happened.
    Publishing a version adds it to what was live; a roll back returns to its target's own list.
    So a version's list never holds one published after it, nor one a roll back had withdrawn before
    it went live. (The initial import counts each of its files as live in turn, oldest first, which
    is how the tables it describes were filled.)"""
    events = (ScrapeRun.query
              .filter(ScrapeRun.source_key == key, ScrapeRun.status == ScrapeRun.STATUS_PUBLISHED,
                      ScrapeRun.trigger != ScrapeRun.TRIGGER_HISTORY).all())
    # finished_at is when a version was published (a held run's moves to the moment it is published)
    # and when a roll back completed. Publishes and roll backs run one at a time on the scrape queue.
    events.sort(key=lambda run: (run.finished_at or run.started_at, run.id))
    current, lineages = [], {}
    for run in events:
        if run.trigger == ScrapeRun.TRIGGER_ROLLBACK:
            current = lineages.get(run.rollback_of_run_id, current)
        else:
            current = current + [run]
            lineages[run.id] = current
    return lineages


def live_before(run):
    """The version that was live when `run` went live (the one it replaced), or None."""
    lineage = live_lineages(run.source_key).get(run.id) or []
    return lineage[-2] if len(lineage) > 1 else None


def _replay_das(target, store):
    """Rebuild das_* from scratch, in ONE transaction (the Explorer never sees empty tables), as
    the tables stood when `target` was the live version: the versions that were live up to it
    (live_lineages: not one published after it, even with the same data-until, and not one a roll
    back withdrew), in the order they went live; then everything that was added as history (a
    history upload from a month before the target's, or a legacy-layout month) goes in AS history,
    the way it was published: the current-layout files first, because history only adds the drug
    codes it is first to list and a legacy list carries no everyday names.
    The source's dates end on the target's."""
    from data_viz import das_ingest
    live = live_lineages(target.source_key).get(target.id) or [target]
    older = (ScrapeRun.query
             .filter(ScrapeRun.source_key == target.source_key, ScrapeRun.status == ScrapeRun.STATUS_PUBLISHED,
                     ScrapeRun.trigger == ScrapeRun.TRIGGER_HISTORY).all())
    older = [run for run in older if _month(run.data_until) < _month(target.data_until)]
    as_current = [run for run in live if not das_ingest.legacy_layout(run.data_until)]
    as_history = sorted([run for run in live if das_ingest.legacy_layout(run.data_until)] + older,
                        key=lambda run: (das_ingest.legacy_layout(run.data_until), run.data_until, run.id))
    work_dir = tempfile.mkdtemp(prefix="replay-das-")
    try:
        das_ingest.clear_das_tables()
        for version, extra in [(run, {}) for run in as_current] + [(run, {"history": True}) for run in as_history]:
            path = _materialize(store, version.s3_key, work_dir)   # removed below: two versions can share a name
            das_ingest.ingest_das_file(path, version.scraped_on, version.data_until, commit=False, **extra)
            os.remove(path)
        das_ingest.stamp_das_source(target.scraped_on, target.data_until)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def rollback_source(key, target_run_id, user_id, *, storage=None):
    spec = registry.get_source(key)
    store = storage or storage_mod.get_storage()
    target = db.session.get(ScrapeRun, target_run_id)
    # A version that went live: not a roll back's own log row, and not an older file added to the
    # history (published, but never a version of the source).
    if target is None or target.source_key != key or target.status != ScrapeRun.STATUS_PUBLISHED \
            or target.trigger not in ScrapeRun.LIVE_TRIGGERS:
        raise ValueError("rollback target must be an earlier published version of this source")
    # settings_for() commits if it has to create the SourceSettings row -- fetch it BEFORE the log row
    # exists / is_active is touched, so that implicit commit can't prematurely persist the flips below
    # (which would make a later rebuild/replay failure unrecoverable).
    settings = settings_for(key)
    previous = active_run(key)
    log_row = ScrapeRun(source_key=key, trigger=ScrapeRun.TRIGGER_ROLLBACK, status=ScrapeRun.STATUS_RUNNING,
                        triggered_by_user_id=user_id, rollback_of_run_id=target.id, s3_key=target.s3_key,
                        data_until=target.data_until, scraped_on=target.scraped_on,
                        previous_data_until=previous.data_until if previous else None,
                        data_source_id=target.data_source_id)
    db.session.add(log_row)
    db.session.commit()
    try:
        if previous is not None and previous.id != target.id:
            previous.is_active = False
            db.session.flush()   # partial unique index: clear the old active before setting the new
        target.is_active = True
        settings.auto_publish = False   # pin: a re-scrape of the same bad data must not auto-publish again
        settings.updated_by_user_id, settings.updated_at = user_id, _now()
        log_activity(user_id, "scrape_rollback", log_row.id,
                     f"Rolled {key} back to run {target.id} (data until {target.data_until})")
        # Set before the rebuild, like publish_run: a V1 rebuild commits by itself, and that commit
        # must carry the log row's outcome together with the flip and the facts.
        log_row.status = ScrapeRun.STATUS_PUBLISHED
        log_row.finished_at = _now()
        rebuild = (lambda: _replay_das(target, store)) if spec.kind == "das" else (lambda: REBUILDERS["v1"](spec, target, store))
        _rebuild_noting_warnings(log_row, rebuild)
        db.session.commit()
    except Exception:
        db.session.rollback()
        log_row = db.session.get(ScrapeRun, log_row.id)
        if log_row.status == ScrapeRun.STATUS_PUBLISHED:
            # As in publish_run: the rebuild's commit went through, so the roll back took effect.
            logger.exception("roll back of %s to run %s took effect, but finishing up afterwards failed", key, target_run_id)
            return log_row
        log_row.status = ScrapeRun.STATUS_PUBLISH_FAILED
        log_row.error = traceback.format_exc()
        log_row.finished_at = _now()
        if user_id is not None:
            log_activity(user_id, "scrape_rollback_failed", log_row.id,
                        f"Rollback failed for {key} to run {target.id}: {log_row.error}")
        db.session.commit()
        return log_row

    _reconcile_after_commit(spec)
    return log_row


def discard_run(run_id, user_id):
    run = db.session.get(ScrapeRun, run_id)
    if run.status != ScrapeRun.STATUS_HELD:
        raise ValueError(f"run {run_id} is {run.status}, not held")
    run.status = ScrapeRun.STATUS_DISCARDED
    run.decided_by_user_id, run.decided_at = user_id, _now()
    log_activity(user_id, "scrape_discarded", run.id, f"Discarded {run.source_key} run {run.id}")
    db.session.commit()
    return run


_BOOTSTRAP_NAME = re.compile(r"(\d{8})_(\d{8})_([A-Za-z]+)\.(csv|xlsx)")


def bootstrap_sources(output_dir, *, storage=None):
    """One-time: archive the files already in output/ as published runs (the site is already built
    from them, so nothing is rebuilt) and mark the newest per source active. Idempotent by content hash."""
    store = storage or storage_mod.get_storage()
    stats = {"uploaded": 0, "skipped": 0}
    found = []
    for name in sorted(os.listdir(output_dir)):
        match = _BOOTSTRAP_NAME.fullmatch(name)
        if not match or match.group(3) not in registry.SOURCES:
            continue
        scraped = datetime.datetime.strptime(match.group(1), "%Y%m%d").date()
        until = datetime.datetime.strptime(match.group(2), "%Y%m%d").date()
        found.append((match.group(3), until, scraped, os.path.join(output_dir, name)))
    for key, until, scraped, path in sorted(found):
        digest = checks.file_hash(path)
        if ScrapeRun.query.filter_by(source_key=key, content_hash=digest).first():
            stats["skipped"] += 1
            continue
        spec = registry.get_source(key)
        run = ScrapeRun(source_key=key, trigger=ScrapeRun.TRIGGER_BOOTSTRAP, status=ScrapeRun.STATUS_PUBLISHED,
                        data_until=until, scraped_on=scraped, content_hash=digest, finished_at=_now(),
                        data_source_id=_data_source_id(spec))
        db.session.add(run)
        db.session.flush()
        run.s3_key = _archive(store, run, path, "scrapes")
        stats["uploaded"] += 1
    db.session.flush()
    for key in {k for k, *_ in found}:
        newest = (ScrapeRun.query.filter_by(source_key=key, status=ScrapeRun.STATUS_PUBLISHED)
                  .filter(ScrapeRun.trigger.in_(ScrapeRun.LIVE_TRIGGERS))
                  .order_by(ScrapeRun.data_until.desc(), ScrapeRun.id.desc()).first())
        if newest and not newest.is_active and active_run(key) is None:
            newest.is_active = True
    db.session.commit()
    return stats


def fail_upload(run_id, message):
    """An upload that could not be handed to the worker: say so on the run instead of leaving it
    "validating" with no action that clears it."""
    run = db.session.get(ScrapeRun, run_id)
    if run is not None and run.status == ScrapeRun.STATUS_VALIDATING:
        run.status, run.error, run.finished_at = ScrapeRun.STATUS_FAILED, message, _now()
        db.session.commit()
    return run


def sweep_stuck_runs(now=None):
    """A run that is `running` past its time limit lost its worker. A "validating" upload is just
    queued -- process_upload flips it to running (and commits) the moment a worker actually picks it
    up -- so it is left alone for VALIDATING_LIMIT, long enough for any queue; past that its message
    was lost and nothing will ever pick it up."""
    now = now or _now()
    swept = 0
    for run in ScrapeRun.query.filter(ScrapeRun.status == ScrapeRun.STATUS_VALIDATING).all():
        if now - run.started_at > VALIDATING_LIMIT:
            _record_failure(run, "never picked up by a worker (the upload's task was lost): upload the file again",
                            settings_for(run.source_key), counts=False)
            swept += 1
    for run in ScrapeRun.query.filter(ScrapeRun.status == ScrapeRun.STATUS_RUNNING).all():
        spec = registry.SOURCES.get(run.source_key)
        limit = datetime.timedelta(seconds=(spec.time_limit if spec else 900)) + SWEEP_MARGIN
        if now - run.started_at > limit:
            counts = run.trigger in (ScrapeRun.TRIGGER_SCHEDULE, ScrapeRun.TRIGGER_MANUAL)
            _record_failure(run, "worker lost (run exceeded its time limit without finishing)",
                            settings_for(run.source_key), counts=counts)
            swept += 1
    return swept
