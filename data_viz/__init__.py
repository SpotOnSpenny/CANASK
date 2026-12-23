# Python Standard Library Dependencies
import os
from datetime import timezone
from zoneinfo import ZoneInfo

# External Dependency Imports
from flask import Flask, redirect, current_app, request, render_template, flash, get_flashed_messages, jsonify, make_response, url_for
from flask_assets import Environment, Bundle
from flask_login import current_user
from flask_wtf.csrf import CSRFProtect
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.middleware.proxy_fix import ProxyFix

# Internal Dependency Imports
from data_viz.config import configure
from data_viz.main import main_blueprint
from data_viz.database import db, migrate
from data_viz.auth import login_manager
from data_viz.auth.auth import auth_blueprint
from data_viz.auth.restricted import RestrictedSourceRefusal
from data_viz.database.models import UserActivity
from data_viz.feedback_admin import feedback_admin_blueprint
from data_viz.data_updates import data_updates_blueprint, handle_upload_too_large
from data_viz.cli import register_cli
from celery_worker.celery import init_celery
from werkzeug.exceptions import RequestEntityTooLarge

#######################################################################################
#                                        Notes:                                       #
#######################################################################################

# Initialize the flask application
try:
    app = Flask(__name__)
    configure(app)
    # Trust the reverse-proxy chain (Cloudflare -> nginx) so request.remote_addr / scheme /
    # host reflect the real client, not the proxy. The rate limiter keys off CF-Connecting-IP
    # directly (see data_viz/extensions.client_ip), but this keeps audit logging accurate too.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=app.config["TRUSTED_PROXY_COUNT"], x_proto=1, x_host=1)
    # Force Jinja autoescaping on for ALL templates. Flask only autoescapes .html/.xml/... by default,
    # and every template here is .jinja -> without this, every {{ }} renders raw HTML (stored/reflected
    # XSS). No template uses |safe/Markup, so escaping everything is safe and matches intended usage.
    app.jinja_env.autoescape = True
except Exception as e:
    # Re-raise: swallowing this leaves `app` undefined, so the module would die a few lines later
    # with an unrelated NameError that buries this root cause. The app cannot run half-initialized.
    print(f"An error occurred while initializing the Flask app:")
    print(e)
    raise

# Register and bundle the static CSS and JS assets
assets = Environment(app)
assets.register(
    "css_all",
    Bundle(
        # Tabulator first so master_sheet's design-token overrides win the cascade.
        "css/tabulator.min.css",
        "css/master_sheet.css",
        filters="cssmin",
        output="assets/main.css"
    )
)

assets.register(
    "js_all",
    # No JS minifier: `jsmin` (Crockford's algorithm) does not understand ES6 template literals and
    # strips the spaces inside them (e.g. `${manner} ${substance} Deaths` -> `${manner}${substance}Deaths`,
    # mangling chart series labels). The vendored libs here are already pre-minified, and our hand-written
    # plotly-theme/main/visualGeneration are small, so concatenating them un-minified is correct + cheap.
    Bundle(
        "js/htmx.min.js",
        "js/plotly-2.32.0.min.js",
        "js/jquery-3.7.1.min.js",
        "js/tabulator.min.js",
        "js/plotly-theme.js",
        "js/main.js",
        "js/visualGeneration.js",
        "js/dasExplorer.js",
        "js/confluence.js",
        "js/municipal.js",
        output="assets/main.js"
    )
)

@app.template_filter("visual_label")
def visual_label(visual):
    """Human-readable label for a Visuals row: its authored menu_name, else the visual_id formatted
    into sentence case (deaths_by_sex_line -> "Deaths by sex line") so drill-downs without a menu_name
    don't surface raw underscore-cased ids in the UI."""
    if getattr(visual, "menu_name", None):
        return visual.menu_name
    return (visual.name or "").replace("_", " ").capitalize()

@app.template_global("invite_history")
def invite_history(user, managed_group_ids):
    """How an account came to exist, as the signed-in user may see it (user_row.jinja). A global
    because every route that re-renders a user row needs it: see auth_helpers.invite_history."""
    from data_viz.auth.auth_helpers import invite_history as build   # lazy: auth imports this package
    return build(user, managed_group_ids)

@app.template_global("invite_account")
def invite_account(invite, managed_group_ids):
    """Who an accepted invite's account is now, as the signed-in user may see it
    (invite_row.jinja): see auth_helpers.invite_account."""
    from data_viz.auth.auth_helpers import invite_account as build   # lazy: auth imports this package
    return build(invite, managed_group_ids)

@app.template_filter("mt")
def mt(value):
    """Render a naive UTC datetime (all ScrapeRun timestamps + _now()) in Mountain time, for the
    nightly report email and the Data Updates page (Task 11)."""
    return value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("America/Edmonton")).strftime("%b %d %H:%M")

@app.after_request
def add_cache_control_headers(response):
    # Security headers (apply to every response, static included). Defense-in-depth on top of Jinja
    # autoescaping: CSP restricts where scripts/frames/etc. may load from (and frame-ancestors 'none'
    # blocks clickjacking), nosniff stops MIME-type confusion, HSTS pins HTTPS (ignored by browsers on
    # plain-HTTP dev responses, so it's safe to always send), and Referrer-Policy limits URL leakage.
    response.headers.setdefault("Content-Security-Policy", current_app.config["CONTENT_SECURITY_POLICY"])
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    # Setup cache control headings
    if not request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"

    # Inject OOB swaps for HTMX requests (flash messages + browser title). Skip responses whose
    # body the client will never render -- redirects, 204/205 (No Content), and HX-Redirect
    # full-page navigations -- otherwise get_flashed_messages() consumes the queued flash into a
    # discarded body and the message is silently lost instead of showing on the follow-up load.
    is_htmx_html = (request.headers.get("HX-Request")
                    and response.content_type == "text/html; charset=utf-8"
                    and response.status_code not in [204, 205, 301, 302, 303, 307, 308]
                    and "HX-Redirect" not in response.headers)
    if is_htmx_html:
        # Hand-built (non-Jinja) HTML, so Jinja autoescaping does not apply here -- escape every
        # dynamic part. Flash messages routinely interpolate user-controlled values (usernames,
        # group names, emails), so an unescaped message is a stored-XSS sink in the admin's DOM.
        from markupsafe import escape
        messages = get_flashed_messages(with_categories=True)
        if messages:
            alerts = "".join([
                f'<div class="alert alert-{escape(category)} alert-dismissible fade show" role="alert">'
                f'{escape(message)}'
                f'<button type="button" class="btn-close" data-bs-dismiss="alert"></button>'
                f'</div>'
                for category, message in messages
            ])
            flash_html = f'''
                <div id="flashed-messages-container" hx-swap-oob="true">
                    <div class="position-fixed top-0 start-50 translate-middle-x pt-3" style="z-index: 1050; width: 50%;">
                        {alerts}
                    </div>
                </div>
            '''
            original = response.get_data(as_text=True)
            response.set_data(original + flash_html)

        # Swap the browser title so HTMX navigations keep the tab title in sync. Pages resolve to a
        # title; sub-component responses (modals/rows) resolve to None and leave the title untouched.
        from data_viz.main import resolve_page_title
        title = resolve_page_title()
        if title:
            response.set_data(response.get_data(as_text=True)
                              + f'<title hx-swap-oob="true">CANASK | {escape(title)}</title>')
    return response

# Expose the current user's nav capabilities to every template so the menu can hide links to
# pages the user can't access (route-level @require_role still enforces access).
@app.context_processor
def inject_nav_permissions():
    from flask_login import current_user
    from data_viz.auth.auth_helpers import nav_permissions
    from data_viz.visual_query import accessible_provinces
    from data_viz.data_updates import data_updates_visible
    return {"nav_perms": nav_permissions(current_user),
            "accessible_provinces": accessible_provinces(current_user),
            "data_updates_visible": data_updates_visible(current_user)}

# The feedback widget (feedback.jinja, in the page shell) renders its limit from the same constant
# the /feedback route validates with, so the client-side countdown can never drift from the server.
@app.context_processor
def inject_feedback_limits():
    from data_viz.validation import MAX_FEEDBACK_BODY
    return {"max_feedback_body": MAX_FEEDBACK_BODY}

# Expose the current page's title to every template so base.jinja can set the <title> on full page
# loads. Distinct from the `page_title` kwarg some routes pass for the breadcrumb heading.
@app.context_processor
def inject_page_title():
    from data_viz.main import resolve_page_title
    return {"nav_title": resolve_page_title()}

# Database setup
db.init_app(app)
app_folder = os.path.dirname(os.path.abspath(__file__))
migrations_folder = os.path.join(app_folder, "database", "migrations")
migrate.init_app(app, db, directory=migrations_folder)

# Raise the per-request body-size cap for the Data Updates upload endpoint BEFORE CSRF gets a
# chance to parse the request body. CSRFProtect's own before_request reads request.form (to look
# for the csrf_token field, even when the token actually arrives via header) on every state-changing
# request, which forces werkzeug to parse the whole multipart body against whatever
# max_content_length is in effect at that moment. Flask runs before_request functions in
# registration order (app-level functions all run before any blueprint-level ones, in the order they
# were added to app.before_request_funcs), and by the time ANY before_request function runs, request
# routing has already completed (RequestContext.push() calls match_request() before
# preprocess_request()), so request.endpoint/view_args are available here. Registering this ahead of
# csrf.init_app(app) below is what makes it run first, ahead of CSRFProtect's own hook -- setting
# request.max_content_length from inside the upload view itself (as before) is too late, since CSRF
# already parsed (and 413'd) the body under the app-wide MAX_CONTENT_LENGTH (2 MB) by then.
# Site admins only: this runs before the view's own @require_auth / site-admin check, so without the
# gate any client (anonymous included) could make the app parse bodies up to the raised cap.
@app.before_request
def _raise_upload_content_length():
    from flask_login import current_user
    if (request.method == "POST" and request.endpoint == "data_updates.upload"
            and getattr(current_user, "site_admin", False)):
        request.max_content_length = app.config["SCRAPE_UPLOAD_MAX_BYTES"]

# Initialize CSRF protection for the application
csrf = CSRFProtect()
csrf.init_app(app)

# A too-large upload (past SCRAPE_UPLOAD_MAX_BYTES, raised above) surfaces as a werkzeug
# RequestEntityTooLarge -- possibly raised inside CSRFProtect's own before_request, before the
# upload view ever runs, so this can't be caught with a plain try/except in the view. Handled here,
# app-wide, and delegated to the Data Updates blueprint so the error lands inside the upload modal
# instead of a bare 413 page; every other route just gets werkzeug's default 413 back unchanged.
app.register_error_handler(RequestEntityTooLarge, handle_upload_too_large)

# Initialize rate limiting (Redis-backed, keyed on the real client IP). Config comes from the
# RATELIMIT_* keys set in data_viz/config.py. Static assets are exempt so page loads with many
# CSS/JS/image requests don't burn a visitor's global allowance.
from data_viz.extensions import limiter
limiter.init_app(app)

@limiter.request_filter
def _exempt_static():
    # Static assets and the liveness probe are exempt: page loads pull many static files, and health
    # checks poll /healthz frequently -- neither should count against a visitor's global allowance.
    return request.endpoint in ("static", "main.healthz")

# Register the custom CLI commands for the application
register_cli(app)

# Start celery for background job handling
celery = init_celery(app)

# Initialize the login manager for the application
login_manager.login_view = "auth.login"
login_manager.init_app(app)

# Register the blueprints for the application
app.register_blueprint(main_blueprint)
app.register_blueprint(auth_blueprint)
app.register_blueprint(feedback_admin_blueprint)
app.register_blueprint(data_updates_blueprint)

# Error handling for 404 errors
@app.errorhandler(404)
def page_not_found(e):
    return redirect("/not-found")

# A restricted-source backstop fired (data_viz/auth/restricted.py): a signed-in site admin tried
# to grant through a group or source they are not covered for, and the route did not refuse it
# first (it forgot its check, or the admin's own coverage changed between the check and the
# write). Unhandled this was a bare 500, which htmx does not swap -- the modal just closed with no
# message. Roll back whatever the request had pending, leave an audit row, and say what happened.
@app.errorhandler(RestrictedSourceRefusal)
def restricted_source_refused(e):
    db.session.rollback()
    app.logger.warning("Restricted-source backstop refused a change at %s: %s", request.path, e)
    try:
        db.session.add(UserActivity(
            user_id = current_user.id if current_user.is_authenticated else None,
            activity_type = "restricted_source_refusal",
            details = f"{request.method} {request.path}: {e}"[:5000],
            ip_address = request.remote_addr))
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Could not record the restricted-source refusal.")
    flash("That change was refused: it involves a group or data source covered by a data sharing "
          "agreement you are not part of. Earlier parts of the same request may already have "
          "been saved -- reload the page to see the current state.", "danger")
    if request.headers.get("HX-Request"):
        # 200 + swap nothing, so the flash rides back out-of-band (htmx drops a 4xx/5xx body).
        return "", 200, {"HX-Reswap": "none"}
    return redirect(url_for("main.index"))

# Error handling for 429 (rate limit exceeded). Shape the response per caller: JSON for the
# data API and feedback endpoints (their callers parse JSON), an HTML page otherwise. Flask-Limiter's
# own after_request hook (RATELIMIT_HEADERS_ENABLED) injects Retry-After / X-RateLimit-* onto it.
@app.errorhandler(429)
def ratelimit_handler(e):
    if request.path.startswith("/api/") or request.path == "/feedback":
        return make_response(
            jsonify({"status": "error", "error": "rate_limited",
                     "message": "Too many requests. Please slow down and try again shortly."}),
            429)
    # Match the app-wide HTMX convention: bare partial for HTMX swaps, base.jinja wrapper for full
    # page loads (the bare partial has no CSS and its hx-get button needs htmx loaded).
    if request.headers.get("HX-Request"):
        return make_response(render_template("429.jinja"), 429)
    return make_response(render_template("base.jinja", include_partials="429"), 429)

# Test code below
if __name__ == '__main__':
    pass # Replace this with function calls or test code