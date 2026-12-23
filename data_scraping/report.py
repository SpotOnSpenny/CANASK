# The nightly Data Updates report for the site admins who switched it on (My account ->
# Notifications). The per-user "new data" email is data_scraping/notify.py. Sent every morning to its
# subscribers even when nothing ran, so its absence is itself the "beat/workers are down" alarm; with
# no subscriber nothing is sent.

import datetime

from flask import current_app
from sqlalchemy import and_, or_

from data_scraping import registry
from data_scraping.orchestrator import _now, settings_for
from data_viz.database.models import ScrapeRun, User
from data_viz.email import send_ses_email

WINDOW = datetime.timedelta(hours=24)
ISSUE_STATUSES = (ScrapeRun.STATUS_FAILED, ScrapeRun.STATUS_REJECTED, ScrapeRun.STATUS_HELD,
                  ScrapeRun.STATUS_PUBLISH_FAILED)


def _label(key):
    spec = registry.SOURCES.get(key)
    return spec.label if spec else key


def collect_report(now, hidden=frozenset()):
    """The report's data. `hidden`: source keys to leave out entirely (runs, issues, notices and the
    status line) -- the restricted sources this report's recipients are outside the agreement of."""
    start = now - WINDOW
    # A run belongs to the day it started AND to the day it reached its outcome. A version held at
    # 01:00 and published by hand after that morning's report started before this window, and
    # finished_at moves to the moment of the publish (or of the failed publish): selected by
    # started_at alone it was reported as held and then never as updated, or as failed.
    runs = (ScrapeRun.query
            .filter(or_(and_(ScrapeRun.started_at >= start, ScrapeRun.started_at < now),
                        and_(ScrapeRun.finished_at >= start, ScrapeRun.finished_at < now)))
            .order_by(ScrapeRun.started_at).all())
    runs = [run for run in runs if run.source_key not in hidden]
    ran = [{"source": _label(r.source_key), "trigger": r.trigger, "status": r.status,
            "duration": (r.finished_at - r.started_at) if r.finished_at else None} for r in runs]
    # `history`: an older file added to the history. The source's dates did not move.
    updated = [{"source": _label(r.source_key), "from": r.previous_data_until, "to": r.data_until,
                "trigger": r.trigger, "history": r.trigger == ScrapeRun.TRIGGER_HISTORY}
               for r in runs if r.status == ScrapeRun.STATUS_PUBLISHED]
    issues = [{"source": _label(r.source_key), "status": r.status,
               "checks": [c for c in (r.check_results or []) if c["level"] in ("fail", "warn")],
               "error": (r.error or "").strip().splitlines()[-1:]}
              for r in runs if r.status in ISSUE_STATUSES
              or any(c["level"] == "warn" for c in (r.check_results or []))]
    new_data = [{"source": _label(r.source_key), "notices": r.notices} for r in runs if r.notices]
    status = []
    for key, spec in registry.SOURCES.items():
        if key in hidden:
            continue
        settings = settings_for(key)
        # Only a version that went live counts. An older month added to the history is not the
        # source being updated, and neither is a roll back, after which the data is older.
        last_published = (ScrapeRun.query.filter_by(source_key=key, status=ScrapeRun.STATUS_PUBLISHED)
                          .filter(ScrapeRun.trigger.in_(ScrapeRun.LIVE_TRIGGERS))
                          .order_by(ScrapeRun.finished_at.desc()).first())
        stale_days = (now - last_published.finished_at).days if last_published and last_published.finished_at else None
        status.append({
            "key": key, "source": spec.label, "onboarded": registry.onboarded(spec),
            "schedule_enabled": settings.schedule_enabled, "auto_publish": settings.auto_publish,
            "paused_reason": settings.paused_reason,
            "held": ScrapeRun.query.filter_by(source_key=key, status=ScrapeRun.STATUS_HELD).count(),
            "running": ScrapeRun.query.filter(ScrapeRun.source_key == key,
                                              ScrapeRun.status.in_(ScrapeRun.IN_FLIGHT)).count(),
            "stale_days": stale_days,
            "stale": stale_days is not None and stale_days > spec.expected_cycle_days,
        })
    return {"window_start": start, "window_end": now, "ran": ran, "updated": updated,
            "issues": issues, "new_data": new_data, "status": status}


def _subscribers():
    return User.query.filter_by(data_report_subscribed=True, site_admin=True,
                                status=User.STATUS_ACTIVE).order_by(User.email).all()


def report_recipients():
    return [u.email for u in _subscribers()]


def recipient_groups():
    """[(hidden source keys, [emails])]: subscribers grouped by the restricted sources they are
    outside the agreement of. The report names every source's status, row counts and check messages,
    so an admin who may not see a source gets a copy without it. With no restricted source this is
    one group and one email, as before."""
    groups = {}
    for user in _subscribers():
        groups.setdefault(registry.keys_outside_agreements(user), []).append(user.email)
    return sorted(groups.items(), key=lambda item: sorted(item[0]))


def render_report(data):
    problems = len(data["issues"])
    subject = (f"CANASK data updates: {len(data['updated'])} updated, "
               f"{problems} issue{'s' if problems != 1 else ''}")
    # get_template().render() instead of Flask's render_template(): this runs from the
    # nightly_report Celery task, which only pushes an app context (celery_worker/celery.py's
    # ContextTask), never a request context. render_template() would also run every app-wide
    # @app.context_processor (inject_nav_permissions/inject_page_title), which this template
    # doesn't need and which touch request/current_user -- reaching for a request context to
    # satisfy them would leak into a real request's `g` when render_report is ever called from
    # inside one. Going straight through the Jinja environment skips context processors entirely
    # (the `mt` filter is on app.jinja_env, so it still resolves) and needs no request context.
    page_url = current_app.config["PUBLIC_BASE_URL"] + "/v1/admin/data-updates"
    html = current_app.jinja_env.get_template("email/nightly_report.jinja").render(
        data=data, page_url=page_url)
    return subject, html


def send_nightly_report(now=None):
    groups = recipient_groups()
    if not groups:
        return "no subscribers"
    now = now or _now()
    sent = failed = 0
    for hidden, recipients in groups:
        subject, html = render_report(collect_report(now, hidden))
        if send_ses_email(recipients, subject, html):
            sent += len(recipients)
        else:
            failed += len(recipients)
    if failed:
        return f"SES send failed for {failed} of {sent + failed} (see logs)"
    return f"sent to {sent}"
