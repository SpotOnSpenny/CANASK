# Data Updates: the scrape pipeline's run log + controls. Site admins see every registered source with
# controls and tracebacks; Data Owners see a read-only log of the sources their groups own; everyone
# else is bounced. Routes enqueue Celery work for anything that scrapes or writes. The one exception is
# Compare's "On the site" half, which dry-runs the cleaners in the web request and writes nothing.
# DATA_UPDATES.md (repository root) describes the run states and what each action does to them.

# Standard Library Imports
import csv
import datetime
import hashlib
import io
import json
import logging
import os
import re
import tempfile

# External Imports
from flask import Blueprint, abort, current_app, flash, make_response, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from werkzeug.utils import secure_filename

# Internal Imports
from celery_worker.tasks.data_collection import enqueue_publish, enqueue_rollback, enqueue_scrape, enqueue_upload_processing
from data_scraping import compare as compare_mod
from data_scraping import orchestrator, registry
from data_scraping.storage import get_storage
from data_scraping.values import as_number
from data_viz.auth.auth import require_auth
from data_viz.auth.auth_helpers import can_manage_source
from data_viz.database import db
from data_viz.database.models import DataSources, ScrapeRun
from sqlalchemy import func

logger = logging.getLogger(__name__)

data_updates_blueprint = Blueprint("data_updates", __name__)

PAGE_SIZE = 50

# How a run's status and trigger are worded on the page (the templates never print the raw values).
STATUS_LABELS = {
    ScrapeRun.STATUS_VALIDATING: "Validating", ScrapeRun.STATUS_RUNNING: "Running",
    ScrapeRun.STATUS_NO_NEW_DATA: "No new data", ScrapeRun.STATUS_REJECTED: "Rejected",
    ScrapeRun.STATUS_FAILED: "Failed", ScrapeRun.STATUS_HELD: "Held for review",
    ScrapeRun.STATUS_PUBLISHED: "Published", ScrapeRun.STATUS_DISCARDED: "Discarded",
    ScrapeRun.STATUS_PUBLISH_FAILED: "Publish failed",
}
TRIGGER_LABELS = {
    ScrapeRun.TRIGGER_SCHEDULE: "Nightly schedule", ScrapeRun.TRIGGER_MANUAL: "Run now",
    ScrapeRun.TRIGGER_UPLOAD: "Upload", ScrapeRun.TRIGGER_ROLLBACK: "Roll back",
    ScrapeRun.TRIGGER_BOOTSTRAP: "Initial import", ScrapeRun.TRIGGER_HISTORY: "Upload (older data)",
}


@data_updates_blueprint.app_template_filter("source_label")
def source_label(key):
    spec = registry.SOURCES.get(key)
    return spec.label if spec else key


@data_updates_blueprint.record_once
def _template_globals(state):
    # Jinja globals, not a context processor: the pills are macros in an imported template, and an
    # imported macro sees globals but not the rendering template's context.
    state.app.jinja_env.globals.update(du_status_labels=STATUS_LABELS, du_trigger_labels=TRIGGER_LABELS)


def visible_source_keys(user):
    if not getattr(user, "is_authenticated", False):
        return []
    if user.site_admin:
        # A restricted source (data sharing agreement) is invisible here to a site admin outside its
        # agreement: its run log carries row counts, check messages and tracebacks about the data.
        hidden = registry.keys_outside_agreements(user)
        return [key for key in registry.SOURCES if key not in hidden]
    # Several registry sources can write to one DataSources row (the two Open Ottawa / OPH sources
    # are both "Ottawa Public Health"): an owner of that row sees every one of them.
    names = {spec.data_source_name for spec in registry.SOURCES.values()}
    rows = DataSources.query.filter(DataSources.name.in_(names)).all()
    manageable = {row.name for row in rows if can_manage_source(user, row.id)}
    return [key for key, spec in registry.SOURCES.items() if spec.data_source_name in manageable]


def data_updates_visible(user):
    return bool(visible_source_keys(user))


def _render(template, **context):
    if request.headers.get("HX-Request"):
        return render_template(template, **context)
    return render_template("base.jinja", include_partials="index", dash_template=template, **context)


def _require_site_admin(key=None):
    """403 unless a site admin is signed in. With `key`, also 403 when that source is restricted and
    this admin is outside its agreement: every route that acts on one source or one of its runs
    (settings, Run now, Upload, Publish, Discard, Roll back) passes it."""
    if not current_user.site_admin:
        abort(403)
    if key is not None and key in registry.keys_outside_agreements(current_user):
        abort(403)


def _modal_error_response(spec, error, mode="current"):
    """An upload failure that must show up INSIDE the still-open modal. The vendored htmx 1.9.12
    doesn't swap non-2xx responses by default, so this always answers 200 -- HX-Retarget +
    HX-Reswap redirect the swap into the modal body instead of the form's own hx-target (the run
    log), and the upload modal's hx-on::after-request checks for HX-Retarget before closing itself
    so an error never gets silently swallowed by an auto-close."""
    response = make_response(render_template("v1/partials/data_updates_upload_modal.jinja", spec=spec, error=error,
                                             takes_history=registry.takes_history(spec), mode=mode), 200)
    response.headers["HX-Retarget"] = "#data-updates-modal-content"
    response.headers["HX-Reswap"] = "innerHTML"
    return response


def handle_upload_too_large(error):
    """Registered in data_viz/__init__.py as the app's RequestEntityTooLarge error handler. Only
    the upload route raises its per-request max_content_length above the app-wide MAX_CONTENT_LENGTH
    (see the before_request hook in __init__.py), so it's the only route this can realistically fire
    for -- anything else falls back to werkzeug's plain 413."""
    if request.endpoint != "data_updates.upload" or not getattr(current_user, "site_admin", False):
        return error
    spec = _spec_or_404(request.view_args.get("key")) if request.view_args else None
    if spec is None or not registry.onboarded(spec) or spec.key in registry.keys_outside_agreements(current_user):
        return error
    limit_mb = current_app.config["SCRAPE_UPLOAD_MAX_BYTES"] // (1024 * 1024)
    return _modal_error_response(spec, f"That file is larger than the {limit_mb} MB upload limit.")


def _spec_or_404(key):
    # A direct 404 response, not abort(404): the app's global errorhandler(404) redirects aborts to
    # /not-found (a 302) for organic mistyped-URL navigation, which would break a deliberate API-style
    # 404 here (see das_explorer.py's routes for the same convention).
    return registry.SOURCES.get(key)


def _source_row(spec):
    settings = orchestrator.settings_for(spec.key)
    active = orchestrator.active_run(spec.key)
    last = ScrapeRun.query.filter_by(source_key=spec.key).order_by(ScrapeRun.started_at.desc()).first()
    held = ScrapeRun.query.filter_by(source_key=spec.key, status=ScrapeRun.STATUS_HELD).count()
    return {"spec": spec, "settings": settings, "active": active, "last": last, "held": held,
            "onboarded": registry.onboarded(spec), "new_data": bool(last and last.notices)}


# How often an open page asks whether anything changed (seconds; one small grouped query per ask).
# It asks every WATCH_SECONDS only while something is happening: a run is in flight, or this reader
# has just started one (Run now, Upload, Publish, Roll back; main.js keeps asking quickly for a couple
# of minutes after one of those). The rest of the time it asks every WATCH_IDLE_SECONDS, which is what
# picks up the nightly schedule or another admin's upload, and once more whenever the reader comes back
# to the tab. A tab that is not being looked at asks nothing. 0 = never ask while nothing is expected.
# (Pushing changes to the page instead would hold a connection open per reader, and the site runs a
# handful of blocking gunicorn workers: three open pages would use up every one of them.)
WATCH_SECONDS = 4
WATCH_IDLE_SECONDS = 60


def _watch(keys):
    """({source key: token}, whether any run is in flight) for the sources that have runs. A source's
    token changes whenever what its row or its runs show changes: a run starts (newest id), is picked
    up (started_at), finishes (finished_at, runs in flight), is held / published / discarded (runs
    held), or another version goes live (the live run). It is a fingerprint to compare, nothing reads
    meaning from it."""
    rows = (db.session.query(
        ScrapeRun.source_key, func.max(ScrapeRun.id), func.max(ScrapeRun.started_at), func.max(ScrapeRun.finished_at),
        func.count().filter(ScrapeRun.status == ScrapeRun.STATUS_HELD),
        func.count().filter(ScrapeRun.status.in_(ScrapeRun.IN_FLIGHT)),
        func.max(ScrapeRun.id).filter(ScrapeRun.is_active))
        .filter(ScrapeRun.source_key.in_(keys)).group_by(ScrapeRun.source_key).all())
    state = {row[0]: hashlib.sha1(repr(tuple(row[1:])).encode()).hexdigest()[:10] for row in rows}
    return state, any(row[5] for row in rows)


def _watch_context(state, busy):
    return {"watch_state": _encode_watch_state(state), "watch_busy": busy, "watch_seconds": WATCH_SECONDS,
            "watch_idle_seconds": WATCH_IDLE_SECONDS}


def _encode_watch_state(state):
    return ",".join(f"{key}:{token}" for key, token in sorted(state.items()))


def _decode_watch_state(text):
    return dict(part.split(":", 1) for part in (text or "").split(",") if ":" in part)


def _run_filters(keys):
    """(source key or "", status or "") asked for in the query string; anything else is ignored."""
    source = request.args.get("source", "")
    status = request.args.get("status", "")
    return (source if source in keys else ""), (status if status in STATUS_LABELS else "")


def _runs_query(keys):
    source, status = _run_filters(keys)
    query = ScrapeRun.query.filter(ScrapeRun.source_key.in_(keys))
    if source:
        query = query.filter_by(source_key=source)
    if status:
        query = query.filter_by(status=status)
    return query.order_by(ScrapeRun.started_at.desc()).limit(PAGE_SIZE).all()


def _run_log_context(keys):
    """What the run log partial needs: the runs, and which filters produced them -- the log says in
    words what it is showing, so a filtered log is never mistaken for the whole history."""
    source, status = _run_filters(keys)
    return {"runs": _runs_query(keys), "filter_source": source, "filter_status": status,
            "page_size": PAGE_SIZE, "is_admin": current_user.site_admin,
            "rollback_ids": _rollback_ids(keys, current_user.site_admin), "live_keys": _live_keys(keys)}


_STATUSES = list(ScrapeRun.STATUSES)


@data_updates_blueprint.route("/v1/admin/data-updates", methods=["GET"])
@require_auth
def page():
    keys = visible_source_keys(current_user)
    if not keys:
        flash("You do not have access to Data Updates.", "danger")
        return redirect(url_for("main.index"))
    rows = [_source_row(registry.SOURCES[k]) for k in keys]
    return _render("v1/data_updates.jinja", rows=rows, statuses=_STATUSES, **_watch_context(*_watch(keys)),
                   **_run_log_context(keys))


@data_updates_blueprint.route("/v1/admin/data-updates/watch", methods=["GET"])
@require_auth
def watch():
    """The page's "did anything change?" question (main.js decides when to ask: see WATCH_SECONDS).
    `state` is what the page last saw (see `_watch`). Unchanged: an empty 204, nothing swapped (and
    no flash spent: the after_request hook skips a 204). Changed: the watcher element again, carrying
    the new state and whether a run is in flight, with an HX-Trigger header that re-fetches each
    changed source's row and reloads the run log."""
    keys = visible_source_keys(current_user)
    if not keys:
        abort(403)
    seen = _decode_watch_state(request.args.get("state"))
    now, busy = _watch(keys)
    changed = [key for key in keys if seen.get(key, "") != now.get(key, "")]
    if not changed:
        return "", 204
    response = make_response(render_template("v1/partials/data_updates_watch.jinja", **_watch_context(now, busy)))
    response.headers["HX-Trigger"] = json.dumps({"du-runs": None, **{f"du-source-{key}": None for key in changed}})
    return response


@data_updates_blueprint.route("/v1/admin/data-updates/sources/<key>/row", methods=["GET"])
@require_auth
def source_row(key):
    """One source's row, for the watcher. Anyone who sees the source on the page may ask (a Data
    Owner's row has no switches or actions, as on the page)."""
    spec = _spec_or_404(key)
    if spec is None:
        return "", 404
    if key not in visible_source_keys(current_user):
        abort(403)
    return render_template("v1/partials/data_updates_source_row.jinja", row=_source_row(spec),
                           is_admin=current_user.site_admin)


@data_updates_blueprint.route("/v1/admin/data-updates/runs", methods=["GET"])
@require_auth
def runs():
    keys = visible_source_keys(current_user)
    if not keys:
        abort(403)
    return render_template("v1/partials/data_updates_runs.jinja", **_run_log_context(keys))


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>", methods=["GET"])
@require_auth
def run_row(run_id):
    run = db.session.get(ScrapeRun, run_id)
    if run is None:
        return "", 404
    if run.source_key not in visible_source_keys(current_user):
        abort(403)
    return render_template("v1/partials/data_updates_run_row.jinja", run=run, is_admin=current_user.site_admin,
                           rollback_ids=_rollback_ids([run.source_key], current_user.site_admin),
                           live_keys=_live_keys([run.source_key]))


def _live_keys(keys):
    """The sources among `keys` that have a live version. A run of any other source has nothing to
    be compared with, and its row says "Review" instead of "Compare"."""
    rows = db.session.query(ScrapeRun.source_key).filter(ScrapeRun.is_active, ScrapeRun.source_key.in_(keys)).all()
    return {row[0] for row in rows}


def _candidate_ids(key):
    return {r.id for r in orchestrator.rollback_candidates(key)}


def _rollback_ids(keys, is_admin):
    # Only site admins get rollback buttons, so skip the queries for read-only viewers.
    return set().union(*(_candidate_ids(k) for k in keys)) if is_admin else set()


@data_updates_blueprint.route("/v1/admin/data-updates/sources/<key>/settings", methods=["POST"])
@require_auth
def update_setting(key):
    _require_site_admin(key)
    spec = _spec_or_404(key)
    if spec is None:
        return "", 404
    field = request.form.get("field")
    if field not in ("schedule_enabled", "auto_publish"):
        abort(400)
    # The switch is a checkbox: off means the field is absent from the form.
    orchestrator.set_setting(key, field, request.form.get("value") == "1", current_user.id)
    return render_template("v1/partials/data_updates_source_row.jinja", row=_source_row(spec), is_admin=True)


def _run_or_404(run_id):
    # Same convention as _spec_or_404 above: return the row or None so the caller can return a bare
    # ("", 404) itself rather than going through abort(404) (which the app's global errorhandler
    # redirects to /not-found -- fine for organic navigation, wrong for a deliberate API-style 404).
    return db.session.get(ScrapeRun, run_id)


@data_updates_blueprint.route("/v1/admin/data-updates/sources/<key>/run", methods=["POST"])
@require_auth
def run_now(key):
    _require_site_admin(key)
    spec = _spec_or_404(key)
    if spec is None:
        return "", 404
    if not (spec.scrape and registry.onboarded(spec)):
        abort(400)
    enqueue_scrape(key, ScrapeRun.TRIGGER_MANUAL, current_user.id)
    flash(f"{spec.label}: scrape queued.", "success")
    return make_response("", 200)


@data_updates_blueprint.route("/v1/admin/data-updates/sources/<key>/upload", methods=["GET", "POST"])
@require_auth
def upload(key):
    _require_site_admin(key)
    spec = _spec_or_404(key)
    if spec is None:
        return "", 404
    if not registry.onboarded(spec):
        abort(400)
    if request.method == "GET":
        return render_template("v1/partials/data_updates_upload_modal.jinja", spec=spec, error=None,
                               takes_history=registry.takes_history(spec), mode="current")

    # The actual per-request cap (SCRAPE_UPLOAD_MAX_BYTES) is raised ahead of CSRF's own
    # before_request in __init__.py's _raise_upload_content_length hook -- CSRFProtect parses
    # request.form itself before this view ever runs, so setting it here would be too late. Past
    # that cap, werkzeug raises RequestEntityTooLarge, handled by handle_upload_too_large below.
    file = request.files.get("file")
    ext = os.path.splitext(file.filename or "")[1].lstrip(".").lower() if file else ""
    try:
        data_until = datetime.date.fromisoformat(request.form.get("data_until", ""))
    except ValueError:
        # The form fills this in from the file's name as soon as a file is chosen (main.js); the same
        # reading here covers a form posted without it.
        data_until = until_from_filename(file.filename) if file else None
    # "history": the file is older than the live version and is added without replacing it.
    history = request.form.get("mode") == "history"
    error = None
    if not file or not file.filename:
        error = "Choose a file to upload."
    elif ext != spec.contract.ext:
        error = f"{spec.label} expects a .{spec.contract.ext} file."
    elif data_until is None:
        error = "Enter the date the data runs until."
    elif history:
        error = _history_problem(spec, data_until)
    if error:
        return _modal_error_response(spec, error, "history" if history else "current")

    try:
        with tempfile.TemporaryDirectory(prefix="upload-") as work_dir:
            path = os.path.join(work_dir, secure_filename(file.filename) or f"upload.{ext}")
            file.save(path)
            run = orchestrator.create_upload_run(key, path, file.filename, data_until, current_user.id,
                                                 history=history, storage=get_storage())
    except Exception:
        # Drop the flushed-but-uncommitted run (or a broken transaction, if the failure was a DB
        # error) before rendering: the error modal's context processors query the session.
        db.session.rollback()
        logger.exception("upload of %s for %s failed while archiving to incoming/", file.filename, key)
        return _modal_error_response(spec, "Upload failed -- please try again.", "history" if history else "current")
    try:
        enqueue_upload_processing(run.id, key)
    except Exception:
        # The run is already committed as "validating" and nothing else would ever move it on (it
        # can be neither published nor discarded, and the page would keep asking after it every few
        # seconds): close it, and say so in the form that is still open.
        db.session.rollback()
        logger.exception("upload run %s for %s could not be queued for validation", run.id, key)
        orchestrator.fail_upload(run.id, "could not be queued for validation (the task queue did not answer): upload the file again")
        return _modal_error_response(spec, "The file was saved, but the checks could not be started. Please upload it again.",
                                     "history" if history else "current")
    flash(f"{spec.label}: {'older data' if history else 'upload'} received -- validating.", "success")
    # Nothing to swap: the run reaches the page the way every other change does, by the log and the
    # source's row re-fetching themselves. (Inserting the row from here raced the watcher, which
    # could reload the log first and leave the run listed twice.)
    response = make_response("", 200)
    response.headers["HX-Trigger"] = json.dumps({"du-runs": None, f"du-source-{key}": None})
    return response


def _history_problem(spec, data_until):
    """Why this file cannot be uploaded as history, or None. The worker checks the same thing
    (orchestrator._decide_history); answering here keeps the reason in the open form."""
    if not registry.takes_history(spec):
        return f"{spec.label} only takes its newest data."
    live = orchestrator.active_run(spec.key)
    if live is None:
        return "There is no live version yet, so there is nothing to add older data to. Upload this file as the newest data."
    # By month (see orchestrator._decide_history): a file from the live version's own month would
    # replace that month's live rows.
    if live.data_until is not None and data_until.replace(day=1) >= live.data_until.replace(day=1):
        return (f"This file is not from a month before the live version's (data until {live.data_until.strftime('%b %-d, %Y')}). "
                "Upload it as the newest data.")
    return None


_NAME_DATES = re.compile(r"(?:^|\D)(\d{8})_(\d{8})_")


def until_from_filename(name):
    """The "data until" date in a file named the way the pipeline names its own files,
    <YYYYMMDD scraped>_<YYYYMMDD data until>_<source>.<ext> (with a run number in front when it was
    downloaded from the archive), or None. Any other name is not guessed at."""
    match = _NAME_DATES.search(name or "")
    if not match:
        return None
    try:
        datetime.datetime.strptime(match.group(1), "%Y%m%d")
        return datetime.datetime.strptime(match.group(2), "%Y%m%d").date()
    except ValueError:
        return None


# What each confirmation says. The modal lists what is rebuilt (or says that nothing is) under it.
_HISTORY_PUBLISH_COPY = "Add this older file to the data. The live version does not change."
_CONFIRM_COPY = {
    "publish": "Make this version the live one.",
    "discard": "Discard this held version. It stays in the archive but will never be published.",
    "rollback": "Make this version live again. Auto-publish will be turned off for this source until you turn it back on.",
}


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>/confirm/<action>", methods=["GET"])
@require_auth
def confirm(run_id, action):
    _require_site_admin()
    if action not in _CONFIRM_COPY:
        return "", 404
    run = _run_or_404(run_id)
    if run is None:
        return "", 404
    _require_site_admin(run.source_key)
    spec = _spec_or_404(run.source_key)
    if spec is None:
        return "", 404
    history = run.trigger == ScrapeRun.TRIGGER_HISTORY
    copy = _HISTORY_PUBLISH_COPY if history and action == "publish" else _CONFIRM_COPY[action]
    if history:
        targets = ["DAS Explorer (this file's month is added; newer months are left as they are)"]
    elif spec.kind == "das" and action == "rollback":
        targets = ["DAS Explorer (emptied and loaded again from the archive, as it stood when this version was live)"]
    elif spec.kind == "das":
        targets = ["DAS Explorer (this workbook is added to the data already loaded)"]
    else:
        targets = [compare_mod.page_for_scope(target)[0] for target in registry.rebuild_targets(spec)]
    # Asked against the version that is live now, not the one this run was checked against.
    problem = _capital(orchestrator.publish_problem(run)) if action == "publish" else None
    return render_template("v1/partials/data_updates_confirm_modal.jinja", run=run, spec=spec, action=action,
                           copy=copy, targets=targets, problem=problem,
                           from_compare=request.args.get("from") == "compare")


def _capital(text):
    return text[:1].upper() + text[1:] if text else text


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>/publish", methods=["POST"])
@require_auth
def publish(run_id):
    _require_site_admin()
    run = _run_or_404(run_id)
    if run is None:
        return "", 404
    _require_site_admin(run.source_key)
    if run.status != ScrapeRun.STATUS_HELD:
        abort(409)
    problem = orchestrator.publish_problem(run)
    if problem:
        # The worker would refuse it too (publish_run); answering here keeps the reason on the page.
        flash(f"Not published: {problem}", "danger")
        return _back_to_log(run) or make_response("", 200)
    enqueue_publish(run.id, current_user.id, run.source_key)
    flash("Publishing. The run log shows it as published when the rebuild finishes.", "success")
    return _back_to_log(run) or make_response("", 200)


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>/discard", methods=["POST"])
@require_auth
def discard(run_id):
    _require_site_admin()
    run = _run_or_404(run_id)
    if run is None:
        return "", 404
    _require_site_admin(run.source_key)
    if run.status != ScrapeRun.STATUS_HELD:
        abort(409)
    run = orchestrator.discard_run(run.id, current_user.id)
    if request.form.get("from") == "compare":
        flash("Version discarded. It stays in the archive.", "success")
    return _back_to_log(run) or render_template("v1/partials/data_updates_run_row.jinja", run=run, is_admin=True,
                                                rollback_ids=set(), live_keys=_live_keys([run.source_key]))


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>/rollback", methods=["POST"])
@require_auth
def rollback(run_id):
    _require_site_admin()
    run = _run_or_404(run_id)
    if run is None:
        return "", 404
    _require_site_admin(run.source_key)
    if run.id not in _candidate_ids(run.source_key):
        abort(409)
    enqueue_rollback(run.source_key, run.id, current_user.id)
    flash("Roll back queued. The run log shows it when the rebuild finishes.", "success")
    return make_response("", 200)


def _back_to_log(run):
    """For a decision made on the Compare page (the confirm form sends from=compare): send the
    browser back to the run log, narrowed to this source. HX-Redirect is a full page load, and the
    after_request hook leaves the flash queued for it instead of spending it on this response."""
    if request.form.get("from") != "compare":
        return None
    response = make_response("", 200)
    response.headers["HX-Redirect"] = url_for("data_updates.page", source=run.source_key)
    return response


# ------------------------------------------------------------------ compare + download --------

def _compare_base(run):
    """(the version `run` is compared with, whether that is the live one). A version that is not
    live yet (held, discarded, rejected) is compared with what the site is built from now. The live
    version itself, and earlier published ones, are compared with the version they replaced: the
    one that was live when they went live (orchestrator.live_before), which is not always the
    published run with the next lower number. After a roll back, the next version replaces the one
    rolled back to, not the one that was withdrawn; and a version held for a while goes live after
    runs numbered above it. (Never a history upload: it was published, but it was never the live
    version.)"""
    active = orchestrator.active_run(run.source_key)
    if active is not None and active.id != run.id and run.status != ScrapeRun.STATUS_PUBLISHED:
        return active, True
    if run.status == ScrapeRun.STATUS_PUBLISHED and run.trigger in ScrapeRun.LIVE_TRIGGERS:
        return orchestrator.live_before(run), False
    previous = (ScrapeRun.query
                .filter(ScrapeRun.source_key == run.source_key, ScrapeRun.status == ScrapeRun.STATUS_PUBLISHED,
                        ScrapeRun.trigger.in_(ScrapeRun.LIVE_TRIGGERS),
                        ScrapeRun.s3_key.isnot(None), ScrapeRun.id < run.id)
                .order_by(ScrapeRun.id.desc()).first())
    return previous, False


class _ArchiveError(Exception):
    """A file could not be fetched from the archive (as opposed to: fetched, but not readable)."""


def _fetch(key, path):
    try:
        get_storage().get_to(key, path)
    except Exception as exc:
        raise _ArchiveError(key) from exc


_ARCHIVE_PROBLEM = ("The file could not be fetched from the archive just now, so this says nothing about the "
                    "file itself. Please try again.")


def _file_changes(spec, run, base):
    """compare.file_changes for two archived runs, or raises. Both files are fetched into a
    temporary directory that is gone when this returns."""
    with tempfile.TemporaryDirectory(prefix="compare-") as work_dir:
        old_path = os.path.join(work_dir, "live." + spec.contract.ext)
        new_path = os.path.join(work_dir, "candidate." + spec.contract.ext)
        _fetch(base.s3_key, old_path)
        _fetch(run.s3_key, new_path)
        return compare_mod.file_changes(spec, old_path, new_path)


def _file_summary(spec, run):
    """compare.file_summary for one archived run, or raises."""
    with tempfile.TemporaryDirectory(prefix="review-") as work_dir:
        path = os.path.join(work_dir, "candidate." + spec.contract.ext)
        _fetch(run.s3_key, path)
        return compare_mod.file_summary(spec, path)


def _shows_site(run, spec, base, base_is_live):
    """Whether the Compare page has an "On the site" half for this run: a version that is not live,
    set against what the site shows now. That is a candidate beside the live version, and also the
    first version of a source (nothing live yet): there the dry run says which charts it would fill."""
    if not run.s3_key or not registry.onboarded(spec) or run.trigger == ScrapeRun.TRIGGER_HISTORY:
        return False     # history is added beside the live version: it is not a candidate to replace it
    return base_is_live or (base is None and run.status != ScrapeRun.STATUS_PUBLISHED)


def _compare_setup(run_id):
    """(run, spec, base, base_is_live) for the compare routes, or a response to return instead.
    Site admins only, and never a restricted source from outside its agreement: the page shows the
    source's values."""
    _require_site_admin()
    run = _run_or_404(run_id)
    if run is None:
        return ("", 404)
    _require_site_admin(run.source_key)
    spec = _spec_or_404(run.source_key)
    if spec is None:
        return ("", 404)
    return (run, spec) + _compare_base(run)


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>/compare", methods=["GET"])
@require_auth
def compare(run_id):
    """What this version of a source changes: in the file (cell by cell) and, for a version that is
    not live yet, on the site (chart by chart, loaded separately by compare_site -- it runs the
    cleaners and takes a few seconds)."""
    setup = _compare_setup(run_id)
    if len(setup) == 2:
        return setup
    run, spec, base, base_is_live = setup
    changes, problem, summary = None, None, None
    if not run.s3_key:
        problem = "This run has no file to compare: it stopped before one was saved."
    elif run.trigger == ScrapeRun.TRIGGER_HISTORY:
        problem = ("This file was uploaded as older data. It is added beside the live version, so there is "
                   "nothing to compare it with, and the live version does not change. Download the file to look at it.")
    elif base is None:
        # Nothing to set it against: show what the file itself holds instead.
        if not registry.onboarded(spec):
            problem = "This source is not onboarded, so the pipeline does not know how to read its file."
        else:
            try:
                summary = _file_summary(spec, run)
            except _ArchiveError:
                logger.exception("could not fetch run %s from the archive to summarise it", run.id)
                problem = _ARCHIVE_PROBLEM
            except Exception as exc:
                logger.exception("could not read run %s to summarise it", run.id)
                problem = ("This file could not be read. It may not have the layout the pipeline expects: "
                           f"its checks, in the run log, say what is wrong. ({type(exc).__name__}: {exc})")
    elif not registry.onboarded(spec):
        problem = "This source is not onboarded, so the pipeline does not know how to read its file."
    elif run.s3_key == base.s3_key or (run.content_hash and run.content_hash == base.content_hash):
        problem = "The two versions are the same file."
    else:
        try:
            changes = _file_changes(spec, run, base)
            if changes is None:
                problem = ("This workbook is read row by row, not as a table of values, so there is no "
                           "cell-by-cell comparison. Download both files to compare them by hand.")
        except _ArchiveError:
            # Not a verdict on the file: a good version must not be discarded over an archive outage.
            logger.exception("could not fetch run %s or run %s from the archive to compare them", run.id, base.id)
            problem = _ARCHIVE_PROBLEM
        except Exception as exc:
            logger.exception("could not compare run %s with run %s", run.id, base.id)
            problem = ("The two files could not be read side by side. This version may not have the layout "
                       f"the pipeline expects: its checks, in the run log, say what is wrong. ({type(exc).__name__}: {exc})")
    totals = None
    if changes is not None:
        tables = changes["tables"]
        periods = {}
        for table in tables:
            for column, count, settled in table["by_column"]:
                if column:
                    entry = periods.setdefault(column, {"period": column, "count": 0, "settled": settled})
                    entry["count"] += count
        new_columns = sorted({column for table in tables for column in table["new_columns"]})
        totals = {
            "changed": sum(t["changed"] for t in tables), "added": sum(t["added"] for t in tables),
            "removed": sum(t["removed"] for t in tables),
            "new_columns": new_columns, "new_column_cells": sum(t["new_column_cells"] for t in tables),
            "periods": sorted(periods.values(), key=lambda entry: entry["period"]),
            "max_period": max((entry["count"] for entry in periods.values()), default=0),
            "tables_changed": [t for t in tables if t["changed"] or t["added"] or t["removed"] or t["new_columns"]
                               or t["missing"] or t["new_table"]],
            "tables_same": sum(1 for t in tables if not (t["changed"] or t["added"] or t["removed"] or t["new_columns"]
                                                         or t["missing"] or t["new_table"])),
        }
    return _render("v1/data_updates_compare.jinja", run=run, spec=spec, base=base, base_is_live=base_is_live,
                   changes=changes, totals=totals, problem=problem, summary=summary,
                   max_listed=compare_mod.MAX_LISTED, preview_rows=compare_mod.PREVIEW_ROWS, is_admin=True,
                   show_site=_shows_site(run, spec, base, base_is_live))


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>/compare/site", methods=["GET"])
@require_auth
def compare_site(run_id):
    """The "on the site" half of the Compare page: a dry run of the cleaners on this version,
    compared with the facts the site shows now. Nothing is written (compare.site_effect)."""
    setup = _compare_setup(run_id)
    if len(setup) == 2:
        return setup
    run, spec, base, base_is_live = setup
    if not _shows_site(run, spec, base, base_is_live):
        return "", 404
    effect, problem = None, None
    try:
        effect = compare_mod.site_effect(spec, run, get_storage(), orchestrator.active_run)
    except Exception as exc:
        db.session.rollback()
        logger.exception("dry run of %s for run %s failed", spec.key, run.id)
        # Site admins already see tracebacks on this page; the one line says why the charts could
        # not be built from this file, which is itself the answer to "should I publish this?".
        problem = f"{type(exc).__name__}: {exc}"
    return render_template("v1/partials/data_updates_compare_site.jinja", run=run, spec=spec, effect=effect,
                           problem=problem, first=base is None)


def _csv_safe(text):
    """A cell that a spreadsheet will not run as a formula: source files are other people's data,
    and a label beginning with = + - or @ is executed by Excel when the CSV is opened. Numbers
    (including negative ones) are left alone."""
    text = "" if text is None else str(text)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r") and as_number(text) is None:
        return "'" + text
    return text


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>/compare/changes.csv", methods=["GET"])
@require_auth
def compare_csv(run_id):
    """Every difference the Compare page found (the page lists the first compare.MAX_LISTED)."""
    setup = _compare_setup(run_id)
    if len(setup) == 2:
        return setup
    run, spec, base, _ = setup
    if base is None or not run.s3_key or not registry.onboarded(spec):
        return "", 404
    try:
        changes = _file_changes(spec, run, base)
    except _ArchiveError:
        logger.exception("could not fetch run %s or run %s from the archive for the CSV", run.id, base.id)
        flash(_ARCHIVE_PROBLEM, "danger")
        return redirect(url_for("data_updates.compare", run_id=run.id))
    except Exception:
        logger.exception("could not compare run %s with run %s for the CSV", run.id, base.id)
        changes = None
    if changes is None:
        return "", 404
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["table", "row", "period", f"run {base.id}", f"run {run.id}", "difference", "kind", "settled"])
    for change in changes["changes"]:
        writer.writerow([_csv_safe(change["table"]), _csv_safe(change["row"]), _csv_safe(change["column"]),
                         _csv_safe(change["old"]), _csv_safe(change["new"]), change["difference"], change["kind"],
                         "" if change["settled"] is None else ("settled" if change["settled"] else "recent")])
    name = f"changes_{spec.key}_run{run.id}_vs_run{base.id}.csv"
    return send_file(io.BytesIO(out.getvalue().encode("utf-8-sig")), mimetype="text/csv", as_attachment=True,
                     download_name=name)


@data_updates_blueprint.route("/v1/admin/data-updates/runs/<int:run_id>/download", methods=["GET"])
@require_auth
def download(run_id):
    """The archived file of one run, exactly as it was scraped or uploaded. Site admins only (and
    not a restricted source from outside its agreement): it is the source's raw data."""
    _require_site_admin()
    run = _run_or_404(run_id)
    if run is None:
        return "", 404
    _require_site_admin(run.source_key)
    # A run of a source that is no longer registered is not served: the restricted-source test
    # above goes by the registry, and a source it does not know cannot be told to be restricted.
    if not run.s3_key or _spec_or_404(run.source_key) is None:
        return "", 404
    try:
        with tempfile.TemporaryDirectory(prefix="download-") as work_dir:
            path = os.path.join(work_dir, "file")
            get_storage().get_to(run.s3_key, path)
            with open(path, "rb") as handle:
                data = handle.read()
    except Exception:
        logger.exception("could not fetch %s for download", run.s3_key)
        flash("That file could not be fetched from the archive. Please try again.", "danger")
        return redirect(url_for("data_updates.page", source=run.source_key))
    name = os.path.basename(run.s3_key)
    orchestrator.log_activity(current_user.id, "scrape_file_downloaded", run.id, f"Downloaded {name}")
    db.session.commit()
    return send_file(io.BytesIO(data), as_attachment=True, download_name=name)
