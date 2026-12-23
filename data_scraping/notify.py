# "New data is available" emails: any signed-in user can follow the sources they have access to
# (My account > Notifications) and gets ONE email on a morning when a source they follow has a new
# version live on the site. This is separate from the nightly pipeline report (data_scraping/report.py),
# which is the site admins' operational summary of every run.
#
# Access is checked twice, with the same rule: when the list is shown or a switch is flipped, and
# again when the email is built -- a stored SourceNotifications row is an interest, never a grant, so
# someone who has since lost a source (left the group, visibility lowered, restricted source) simply
# stops hearing about it.

import itertools
import logging

from flask import current_app

from data_scraping import registry
from data_scraping.compare import page_for_scope
from data_scraping.orchestrator import active_run
from data_viz.database import db
from data_viz.database.models import DataSources, ScrapeRun, SourceNotifications, User, UserActivity
from data_viz.email import send_ses_email
from data_viz.errors import UserFacingError

logger = logging.getLogger(__name__)

ACTIVITY_TYPE = "source_notification_changed"
# A live version that came in as new data. Not a rollback (an older version made live again) and
# not the one-time bootstrap of the files the site already had.
NEW_DATA_TRIGGERS = (ScrapeRun.TRIGGER_SCHEDULE, ScrapeRun.TRIGGER_MANUAL, ScrapeRun.TRIGGER_UPLOAD)


def followable_sources(user):
    """The sources `user` may follow, by label: [{key, label, provider, data_until, pages}], where
    `pages` is [(label, path)] for the pages they can open that show the source.

    A site admin may follow every registered source except a restricted one outside their
    agreements (the Data Updates rule). Anyone else may follow a source when they can see at least
    one of its charts -- public, shared with one of their groups, or owned by one."""
    from data_viz.visual_query import accessible_provinces, visible_scopes_by_source
    if not getattr(user, "is_authenticated", False):
        return []
    scopes_by_source = visible_scopes_by_source(user)
    open_pages = accessible_provinces(user)
    ids_by_name = {}
    names = {spec.data_source_name for spec in registry.SOURCES.values()}
    for source_id, name in db.session.query(DataSources.id, DataSources.name).filter(DataSources.name.in_(names)):
        ids_by_name.setdefault(name, set()).add(source_id)
    hidden = registry.keys_outside_agreements(user) if user.site_admin else frozenset()
    sources = []
    for key, spec in registry.SOURCES.items():
        if key in hidden:
            continue
        scopes = set().union(*(scopes_by_source.get(i, set()) for i in ids_by_name.get(spec.data_source_name, ())))
        if not scopes and not user.site_admin:
            continue
        pages = sorted(page for page in (page_for_scope(scope) for scope in scopes & open_pages) if page[1])
        live = active_run(key)
        sources.append({"key": key, "label": spec.label, "provider": spec.data_source_name,
                        "data_until": live.data_until if live else None, "pages": pages})
    return sorted(sources, key=lambda source: source["label"].lower())


def followed_keys(user):
    return {row.source_key for row in SourceNotifications.query.filter_by(user_id=user.id)}


def _log(user, details):
    db.session.add(UserActivity(user_id=user.id, activity_type=ACTIVITY_TYPE,
                                activity_target_type="data_source", details=details[:5000]))


def set_following(user, keys, on):
    """Turn the new-data email on or off for `keys` (source keys). Every key must be one the user
    may follow -- UserFacingError otherwise, and nothing is changed. Returns the labels changed.

    Turning one on records the version that is live now as already known: the first email is about
    the NEXT version, never about data that was on the site when they subscribed."""
    allowed = {source["key"]: source for source in followable_sources(user)}
    keys = list(dict.fromkeys(keys))
    if not keys or any(key not in allowed for key in keys):
        raise UserFacingError("That data source is not available to your account.")
    existing = {row.source_key: row for row in SourceNotifications.query.filter_by(user_id=user.id)}
    changed = []
    for key in keys:
        row = existing.get(key)
        if on and row is None:
            live = active_run(key)
            db.session.add(SourceNotifications(user_id=user.id, source_key=key,
                                               notified_run_id=live.id if live else None))
            changed.append(allowed[key]["label"])
        elif not on and row is not None:
            db.session.delete(row)
            changed.append(allowed[key]["label"])
    if changed:
        _log(user, f"New-data emails {'on' if on else 'off'} for: {', '.join(changed)}")
    db.session.commit()
    return changed


def _due(rows, allowed):
    """[(subscription row, live run, source)] this user should hear about now."""
    due = []
    for row in rows:
        source = allowed.get(row.source_key)
        if source is None or row.source_key not in registry.SOURCES:
            continue
        live = active_run(row.source_key)
        if live is None or live.status != ScrapeRun.STATUS_PUBLISHED or live.trigger not in NEW_DATA_TRIGGERS:
            continue
        if row.notified_run_id is not None and live.id <= row.notified_run_id:
            continue
        due.append((row, live, source))
    return due


def render_notification(items, base_url):
    """(subject, html) for one user's email. `items` is [(row, run, source)]. Rendered straight
    through the Jinja environment (autoescaping is on app-wide), like the nightly report: this runs
    in a Celery task with no request, and context processors would reach for one."""
    labels = [source["label"] for _, _, source in items]
    subject = f"CANASK: new data for {labels[0]}" if len(labels) == 1 else f"CANASK: new data for {len(labels)} sources"
    updates = [{"label": source["label"], "provider": source["provider"], "data_until": run.data_until,
                "was": run.previous_data_until,
                "pages": [(label, base_url + path) for label, path in source["pages"]]}
               for _, run, source in items]
    html = current_app.jinja_env.get_template("email/source_update.jinja").render(
        updates=updates, settings_url=base_url + "/v1/account/notifications")
    return subject, html


def send_source_notifications():
    """Send this morning's new-data emails; returns a one-line summary for the task log. One email
    per user, listing every followed source with a newer live version than they have been told
    about. Nothing is sent to an account that is not active."""
    base_url = current_app.config.get("PUBLIC_BASE_URL")
    if not base_url:
        # An error, not a quiet return: until this is set nobody gets a "new data" email, and the
        # task's own result line is only seen by someone reading the worker's task log.
        logger.error("PUBLIC_BASE_URL is not set: no new-data emails were sent")
        return "PUBLIC_BASE_URL is not set: nothing sent"
    rows = (SourceNotifications.query.join(User, User.id == SourceNotifications.user_id)
            .filter(User.status == User.STATUS_ACTIVE)
            .order_by(SourceNotifications.user_id, SourceNotifications.source_key).all())
    sent = failed = 0
    for _, user_rows in itertools.groupby(rows, key=lambda row: row.user_id):
        user_rows = list(user_rows)
        user = user_rows[0].user
        due = _due(user_rows, {source["key"]: source for source in followable_sources(user)})
        if not due:
            continue
        subject, html = render_notification(due, base_url)
        if send_ses_email([user.email], subject, html):
            for row, run, _ in due:
                row.notified_run_id = run.id
            db.session.commit()
            sent += 1
        else:
            failed += 1
            logger.error("new-data email to user %s could not be sent; it will be retried tomorrow", user.id)
    return f"sent {sent}" + (f", {failed} failed (see logs)" if failed else "")
