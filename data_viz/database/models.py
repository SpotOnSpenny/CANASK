# External Imports
from datetime import datetime, timezone
from flask_login import UserMixin
from sqlalchemy.orm import validates
import jwt

# Internal Imports
from data_viz.database import db

# Allowed values for Visuals.visibility (per-visual access level). Ordered most- to least-restrictive.
VISUAL_VISIBILITY = ("private", "group", "public")

class User(UserMixin, db.Model):
    __tablename__ = "users"

    # Account lifecycle values for `status`. Use these constants, not string literals -- nothing
    # constrains the column to this set, so a typo ("Active") would silently make an account
    # locked-out or never-lockable.
    STATUS_INVITED = "invited"
    STATUS_ACTIVE = "active"
    STATUS_DEACTIVATED = "deactivated"

    id = db.Column(db.Integer, primary_key = True)
    email = db.Column(db.String(255), unique = True, nullable = False)
    username = db.Column(db.String(255), unique = True, nullable = False)
    password_hash = db.Column(db.String(255), nullable = False)
    status = db.Column(db.String(50), default = STATUS_INVITED)
    site_admin = db.Column(db.Boolean, default = False)
    invited_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)
    # Bumped whenever this account's password changes (see set_user_password). get_id() folds
    # it into Flask-Login's session identifier, so every OTHER session holding the old value
    # fails load_user's version check on its next request -- a lightweight "log out everywhere"
    # that needs no extra package (Flask-Login's own alternative_token would work too, but this
    # keeps the invalidation logic in one place we already own).
    session_version = db.Column(db.Integer, nullable = False, default = 1)
    # Opt-in to the nightly Data Updates report email (site admins only; re-checked at send time).
    data_report_subscribed = db.Column(db.Boolean, nullable = False, default = False, server_default = db.false())

    # Usernames are unique case-insensitively ("Spencer" and "spencer" can't coexist); the stored
    # value keeps the casing the user chose. Look users up with func.lower(User.username).
    __table_args__ = (db.Index("uq_users_username_lower", db.func.lower(username), unique = True),)

    def get_id(self):
        return f"{self.id}:{self.session_version}"

    @property
    def joined_invite(self):
        """The invite this account was created from (an ACCEPTED invite whose accepted_user_id
        is this account), or None for an account that never had one: the bootstrap admin, seeded
        and CLI-created accounts. Same test as the invite list's "Account:" line."""
        invites = [invite for invite in self.accepted_invites if invite.status == "accepted"]
        return max(invites, key = lambda invite: invite.id) if invites else None

    @property
    def is_active(self):
        # Flask-Login authentication gate. UserMixin.is_active is always True; override it so only
        # active accounts may log in AND keep an existing session. The kill-switch for existing
        # sessions is explicit: load_user returns None for inactive users and require_auth re-checks
        # is_active (Flask-Login 0.6's UserMixin.is_authenticated also returns is_active, but the
        # guarantee shouldn't hinge on that mixin subtlety). create_user and the bootstrap/seed paths
        # all set STATUS_ACTIVE, so this does not affect normal accounts.
        return self.status == self.STATUS_ACTIVE

    def __repr__(self):
        return f"<User {self.username}>"
    
class Groups(db.Model):
    __tablename__ = "groups"

    id = db.Column(db.Integer, primary_key = True)
    name = db.Column(db.String(255), unique = True, nullable = False)
    description = db.Column(db.String(255), nullable = True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = False)
    created_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp())

    def __repr__(self):
        return f"<Group {self.name}>"

class UserGroups(db.Model):
    __tablename__ = "user_groups"
    __table_args__ = (db.UniqueConstraint("user_id", "group_id", name = "uq_user_group"),)

    id = db.Column(db.Integer, primary_key = True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = False)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable = False)
    role = db.Column(db.String(255), nullable = False, default = "member")

    user = db.relationship("User", foreign_keys = [user_id])
    group = db.relationship("Groups", foreign_keys = [group_id])

    def __repr__(self):
        return f"<UserGroup User ID: {self.user_id}, Group ID: {self.group_id}>"

class Invites(db.Model):
    __tablename__ = "invites"

    id = db.Column(db.Integer, primary_key = True)
    email = db.Column(db.String(255), nullable = False)
    token = db.Column(db.String(512), nullable = True)
    status = db.Column(db.String(50), default = "pending")
    sent_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp())
    expires_at = db.Column(db.DateTime, nullable = False)
    expiry_task_id = db.Column(db.String(255), nullable = True)
    sent_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = False)
    site_admin_invite = db.Column(db.Boolean, default = False)
    # Set when the invite is accepted (auth_helpers.create_user): the account it created, the
    # username that person signed up with, and when. `email` above stays the address the invite
    # was SENT to. Together they keep "who was invited, when, how and by whom" readable after the
    # person changes their own username or email -- the invite list shows who the account is now
    # (invite_row.jinja), the user list how each account came to exist (user_row.jinja). Both
    # lists read the inviter and the account through these keys, so their current names show.
    accepted_user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete = "SET NULL"), nullable = True,
                                 index = True)   # the user list reads each account's invite through it
    accepted_username = db.Column(db.String(255), nullable = True)
    accepted_at = db.Column(db.DateTime, nullable = True)

    # Relationships
    sent_by_user = db.relationship("User", foreign_keys = [sent_by])
    accepted_user = db.relationship("User", foreign_keys = [accepted_user_id],
                                    backref = db.backref("accepted_invites", lazy = True))
    invite_groups = db.relationship("InviteGroups", backref="invite", lazy = True)

    def __repr__(self):
        return f"<Invite {self.email}, Status: {self.status}>"

    def generate_jwt(self, secret_key):
        payload = {
            "email": self.email,
            "invite_id": self.id,
            "exp": self.expires_at.timestamp()
        }
        self.token = jwt.encode(payload, secret_key, algorithm="HS256")
        return self.token

    @classmethod
    def create(cls, secret_key, **fields):
        """Add + flush (so the JWT payload can carry the row's id) + generate_jwt, as one
        step -- `token` is nullable only to make this two-phase dance possible, and a call site
        that constructed an Invites row directly and skipped generate_jwt would silently commit
        a permanently-dead, tokenless row. Routing every creation through here closes that gap."""
        invite = cls(**fields)
        db.session.add(invite)
        db.session.flush()
        invite.generate_jwt(secret_key)
        return invite

class InviteGroups(db.Model):
    __tablename__ = "invite_groups"
    __tableargs__ = (db.UniqueConstraint("invite_id", "group_id", name = "uq_invite_group"))

    id = db.Column(db.Integer, primary_key = True)
    invite_id = db.Column(db.Integer, db.ForeignKey("invites.id"), nullable = False)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable = False)
    role = db.Column(db.String(255), nullable = False, default = "member")

    # Relationships
    group = db.relationship("Groups", foreign_keys = [group_id])

    def __repr__(self):
        return f"<InviteGroup Invite ID: {self.invite_id} for Group ID {self.group_id} with Role {self.role}>"

class PasswordResets(db.Model):
    __tablename__ = "password_resets"

    id = db.Column(db.Integer, primary_key = True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = False)
    token = db.Column(db.String(512), nullable = True)
    created_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp())
    expires_at = db.Column(db.DateTime, nullable = False)
    used_at = db.Column(db.DateTime, nullable = True)
    requested_ip = db.Column(db.String(255), nullable = True)

    user = db.relationship("User", foreign_keys = [user_id])

    def __repr__(self):
        return f"<PasswordReset User ID: {self.user_id}, Used: {self.used_at is not None}>"

    def generate_jwt(self, secret_key):
        # "purpose" + distinct claim names keep this token non-interchangeable with
        # invite JWTs, which may share a signing key via the SECRET_KEY fallback.
        payload = {
            "purpose": "password_reset",
            "user_id": self.user_id,
            "reset_id": self.id,
            "exp": self.expires_at.timestamp(),
        }
        self.token = jwt.encode(payload, secret_key, algorithm="HS256")
        return self.token

    @classmethod
    def create(cls, secret_key, **fields):
        """Add + flush (so the JWT payload can carry the row's id) + generate_jwt, as one
        step -- see Invites.create, which this mirrors for the same reason."""
        reset = cls(**fields)
        db.session.add(reset)
        db.session.flush()
        reset.generate_jwt(secret_key)
        return reset

    @property
    def is_expired(self):
        # expires_at may come back naive (DB round trip) or aware (same-session, just-flushed) --
        # normalize to aware UTC before comparing so this can't TypeError either way. Owned here
        # rather than ad hoc at each call site, so a second caller can't reintroduce the bug.
        expiry = self.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        return expiry < datetime.now(timezone.utc)

    @property
    def is_valid(self):
        return self.used_at is None and not self.is_expired

    def claim(self):
        """Atomically mark this reset used and return True only if THIS call is the one that
        claimed it. A plain `self.used_at = ...` assignment lets two concurrent submissions of
        the same still-valid token both pass an earlier `is_valid` check before either commits,
        redeeming a token meant to be single-use twice; the UPDATE ... WHERE used_at IS NULL
        here is a compare-and-swap at the database row level that only one of them can win."""
        claimed = PasswordResets.query.filter_by(id=self.id, used_at=None).update(
            {"used_at": db.func.current_timestamp()})
        return claimed == 1

class Visuals(db.Model):
    __tablename__ = "visuals"
    # Defense-in-depth for the access-control invariant: visibility must be one of VISUAL_VISIBILITY.
    # The UI write path (set_visual_visibility) already validates, but _can_see fails closed on any
    # unrecognized value, so a stray write would silently hide a visual -- the DB constraint blocks it.
    __table_args__ = (
        db.CheckConstraint(
            "visibility IN (" + ", ".join(f"'{v}'" for v in VISUAL_VISIBILITY) + ")",
            name = "ck_visuals_visibility"),
    )

    id = db.Column(db.Integer, primary_key = True)
    name = db.Column(db.String(255), nullable = False)
    about = db.Column(db.String(5000), nullable = True)
    province = db.Column(db.String(255), nullable = False)
    # URL slug for deep-linking straight to a visual (/v1/province/<province>/<slug>). Authored in the
    # manifests (auto-derived from visual_id when omitted). Expected to be unique per province, but this
    # is NOT DB-enforced -- a manifest `slug` override could collide, and the deep-link lookup in
    # main.py resolves to the first match. Keep manifest slugs distinct per province (or add a
    # UniqueConstraint("province","slug") + a backfilling migration if collisions become a risk).
    slug = db.Column(db.String(255), nullable = True)
    vis_type = db.Column(db.String(255), nullable = False)
    data_types = db.Column(db.String(255), nullable = True)
    menu_name = db.Column(db.String(255), nullable = True)
    menu_parent = db.Column(db.String(255), nullable = True)
    level = db.Column(db.String(255), nullable = True)
    # Data layer: links a visual to its source + stores the cleaned-data presentation config used to
    # reconstruct the frontend JSON shape from the normalized DataPoints rows (see visual_query.py).
    data_source_id = db.Column(db.Integer, db.ForeignKey("data_sources.id"), nullable = True)
    visual_options = db.Column(db.JSON, nullable = True)
    data_shape = db.Column(db.String(50), nullable = True)
    # Menu/presentation config served to the frontend (DB-driven; formerly the static visuals.js).
    # next_vis_name / vis_parent_name are string visual_ids for the drill chain (per-province).
    chart_type = db.Column(db.String(50), nullable = True)
    next_vis_name = db.Column(db.String(255), nullable = True)
    vis_parent_name = db.Column(db.String(255), nullable = True)
    is_default = db.Column(db.Boolean, nullable = True, default = False)
    # Per-visual access level, set by Data Owners on the Data Ownership panel (see VISUAL_VISIBILITY):
    #   private -> site admins + the source's Data Owners only
    #   group   -> signed-in members of a group granted this visual (GroupVisuals)
    #   public  -> anyone, no sign-in required
    visibility = db.Column(db.String(20), nullable = False, server_default = "private", default = "private")
    # Self-describing query definition (Stage 2): how to select + shape this visual's DataPoints,
    # so the read path no longer needs visual_specs.VISUAL_SPECS. `metric` is the event, `geo_type`
    # the geo granularity, `dimension_type`/`dimension2_type` the disaggregator columns the facts
    # carry, and `drill_chain` (JSON list) the dimension nesting order used to render/drill.
    metric = db.Column(db.String(255), nullable = True)
    geo_type = db.Column(db.String(255), nullable = True)
    dimension_type = db.Column(db.String(255), nullable = True)
    dimension2_type = db.Column(db.String(255), nullable = True)
    # Derived state: computed by visual_definitions.derive_drill_chain (from shape + dimension2_type),
    # never authored in the manifest -- re-derived on every define-visuals, so don't hand-edit it.
    drill_chain = db.Column(db.JSON, nullable = True)
    # How the (dimension, dimension2) values compose into a series label/key
    # (constant | suffix_y | plain | sex_substance | manner_substance) -- lets the generic read path
    # and the client-side adapter build series without VISUAL_SPECS.
    key_kind = db.Column(db.String(50), nullable = True)

    def __repr__(self):
        return f"<Visual {self.name}>"

class GroupVisuals(db.Model):
    __tablename__ = "group_visuals"
    __table_args__ = (db.UniqueConstraint("group_id", "visual_id", name = "uq_group_visual"),)

    id = db.Column(db.Integer, primary_key = True)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable = False)
    visual_id = db.Column(db.Integer, db.ForeignKey("visuals.id"), nullable = False)

    def __repr__(self):
        return f"<GroupVisual Group ID: {self.group_id}, Visual ID: {self.visual_id}>"

class GroupLandingVisuals(db.Model):
    """The visual a group's members open a province page on ("starting chart"): one per
    (group, province), set by the group's Data Owners on the Group Management page. It only
    affects that group's members, and only when the member can actually see the visual --
    visual_query.resolve_landing skips a pick the viewer can't see, so nothing here has to be
    cleaned up when a grant or a visibility level changes. `province` is the Visuals.province
    scope key (a province slug or a national scope such as "canada")."""
    __tablename__ = "group_landing_visuals"
    __table_args__ = (db.UniqueConstraint("group_id", "province", name = "uq_group_landing_province"),)

    id = db.Column(db.Integer, primary_key = True)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id", ondelete = "CASCADE"), nullable = False)
    province = db.Column(db.String(255), nullable = False)
    visual_id = db.Column(db.Integer, db.ForeignKey("visuals.id", ondelete = "CASCADE"), nullable = False)
    set_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete = "SET NULL"), nullable = True)
    updated_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp(),
                           onupdate = db.func.current_timestamp())

    group = db.relationship("Groups", foreign_keys = [group_id])
    visual = db.relationship("Visuals", foreign_keys = [visual_id])

    def __repr__(self):
        return f"<GroupLandingVisual Group ID: {self.group_id}, {self.province} -> Visual ID: {self.visual_id}>"

class UserLandingChoices(db.Model):
    """A user's own starting chart for one page ("My account" -> Starting charts): any top-level
    visual they can see there, one per (user, province). It beats their groups' picks
    (GroupLandingVisuals) and the site-wide default, but only while they can still see the
    visual -- visual_query.resolve_landing ignores a choice that has gone out of view rather
    than deleting it."""
    __tablename__ = "user_landing_choices"
    __table_args__ = (db.UniqueConstraint("user_id", "province", name = "uq_user_landing_province"),)

    id = db.Column(db.Integer, primary_key = True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete = "CASCADE"), nullable = False)
    province = db.Column(db.String(255), nullable = False)
    visual_id = db.Column(db.Integer, db.ForeignKey("visuals.id", ondelete = "CASCADE"), nullable = False)

    def __repr__(self):
        return f"<UserLandingChoice User ID: {self.user_id}, {self.province} -> Visual ID: {self.visual_id}>"

class UserStartingViews(db.Model):
    """A user's saved starting view for a page whose view lives in the address (Confluence, the
    DAS Explorer -- see data_viz/starting_views.py): one per (user, page), the page's recognised
    settings as a query string. Applied by the page's own script when it is opened with nothing
    in the address; a setting that no longer resolves is handled there, like any stale link.
    (`query_string`, not `query`: that name is Flask-SQLAlchemy's Model.query.)"""
    __tablename__ = "user_starting_views"
    __table_args__ = (db.UniqueConstraint("user_id", "page", name = "uq_user_starting_view_page"),)

    id = db.Column(db.Integer, primary_key = True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete = "CASCADE"), nullable = False)
    page = db.Column(db.String(50), nullable = False)
    query_string = db.Column(db.String(2000), nullable = False)
    updated_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp(),
                           onupdate = db.func.current_timestamp())

    def __repr__(self):
        return f"<UserStartingView User ID: {self.user_id}, {self.page}>"

class DataSources(db.Model):
    __tablename__ = "data_sources"

    id = db.Column(db.Integer, primary_key = True)
    name = db.Column(db.String(255), nullable = False)
    link = db.Column(db.String(255), nullable = True)
    last_updated = db.Column(db.DateTime, nullable = True)
    data_until = db.Column(db.DateTime, nullable = True)
    # Free-text "about" blurb and the latest scrape's display strings (the pipeline stores month-granular
    # values like "March, 2025" that don't fit a DateTime), used when reconstructing a visual's data_source block.
    about = db.Column(db.Text, nullable = True)
    last_updated_str = db.Column(db.String(255), nullable = True)
    data_until_str = db.Column(db.String(255), nullable = True)
    # Covered by a data sharing agreement: site-admin status alone does not reach this source --
    # only members of a group that holds it (GroupDataSources) do. The whole rule lives in
    # data_viz/auth/restricted.py. Declared in the source's manifest (`"restricted": true`) and
    # synced by define-visuals; deliberately no in-app or CLI toggle.
    restricted = db.Column(db.Boolean, nullable = False, default = False, server_default = db.false())

    def __repr__(self):
        return f"<DataSource {self.name}>"

class GroupDataSources(db.Model):
    __tablename__ = "group_data_sources"
    __table_args__ = (db.UniqueConstraint("group_id", "data_source_id", name = "uq_group_data_source"),)

    id = db.Column(db.Integer, primary_key = True)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable = False)
    data_source_id = db.Column(db.Integer, db.ForeignKey("data_sources.id"), nullable = False)

    group = db.relationship("Groups", foreign_keys = [group_id])
    data_source = db.relationship("DataSources", foreign_keys = [data_source_id])

    def __repr__(self):
        return f"<GroupDataSource Group ID: {self.group_id}, Data Source ID: {self.data_source_id}>"

class DataPoints(db.Model):
    __tablename__ = "data_points"
    __table_args__ = (db.Index("idx_datapoints_metric_geo_year", "data_source_id", "data_metric", "geo", "time_frame"),)

    id = db.Column(db.Integer, primary_key = True)
    data_source_id = db.Column(db.Integer, db.ForeignKey("data_sources.id"), nullable = False)
    geo_type = db.Column(db.String(255), nullable = False)
    geo = db.Column(db.String(255), nullable = False)
    time_frame_type = db.Column(db.String(255), nullable = False)
    time_frame = db.Column(db.String(255), nullable = False)
    # Semantic, cross-visual quantity (e.g. "opioid_deaths", "samples"), the unit, and up to two generic
    # disaggregation dimensions (e.g. sex/Male, age_group/20-29; regional uses both for drug_category + result).
    data_metric = db.Column(db.String(255), nullable = False)
    data_type = db.Column(db.String(50), nullable = False)
    dimension_type = db.Column(db.String(255), nullable = True)
    dimension_value = db.Column(db.String(255), nullable = True)
    dimension2_type = db.Column(db.String(255), nullable = True)
    dimension2_value = db.Column(db.String(255), nullable = True)
    # Numeric value for querying; data_value_text preserves the original string cell so reconstruction
    # round-trips the exact JSON type (the source mixes "47" strings and real numbers).
    data_value = db.Column(db.Float, nullable = True)
    data_value_text = db.Column(db.String(255), nullable = True)

    def __repr__(self):
        return f"<DataPoint Geo: {self.geo}, Time Frame: {self.time_frame}, Data Metric: {self.data_metric}, Data Value: {self.data_value}>"

class VisualQuery(db.Model):
    __tablename__ = "visual_queries"

    id = db.Column(db.Integer, primary_key = True)
    filter_type = db.Column(db.String(255), nullable = False)
    filter_value = db.Column(db.String(255), nullable = False)
    for_visual_id = db.Column(db.Integer, db.ForeignKey("visuals.id"), nullable = False)

    def __repr__(self):
        return f"<VisualQuery ID: {self.id}, Filter Type: {self.filter_type}, Filter Value: {self.filter_value}, For Visual ID: {self.for_visual_id}>"

class UserActivity(db.Model):
    __tablename__ = "user_activity"

    id = db.Column(db.Integer, primary_key = True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)
    activity_type = db.Column(db.String(255), nullable = False)
    activity_target_type = db.Column(db.String(255), nullable = True)
    activity_target_id = db.Column(db.Integer, nullable = True)
    details = db.Column(db.String(5000), nullable = True)
    timestamp = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp())
    ip_address = db.Column(db.String(255), nullable = True)

    def __repr__(self):
        return f"<UserActivity User ID: {self.user_id}, Activity Type: {self.activity_type}, Timestamp: {self.timestamp}>"

class FeedbackSubmission(db.Model):
    """One accepted public feedback-form submission (data_viz/main.py::feedback). The DB row is
    the system of record: it is committed BEFORE the notification email is attempted, and an
    email failure is recorded on the row (email_sent/email_error) rather than failing the
    submission. Reviewed on the site-admin Feedback page (data_viz/feedback_admin.py)."""
    __tablename__ = "feedback_submissions"
    # addressed_at / addressed_by are one state ("who addressed it, when") over two columns; the
    # inbox filter and is_addressed read only addressed_at, so the pair must move together. Mutate
    # through mark_addressed() / reopen() -- the CHECK blocks a half-update from any other path.
    __table_args__ = (
        db.CheckConstraint("(addressed_at IS NULL) = (addressed_by IS NULL)",
                           name = "ck_feedback_submissions_addressed_pair"),
    )

    id = db.Column(db.Integer, primary_key = True)
    name = db.Column(db.String(100), nullable = True)
    email = db.Column(db.String(255), nullable = True)
    body = db.Column(db.String(5000), nullable = False)
    # In-site path (+ query) the form was submitted from (validation.validate_page_path), or None.
    page = db.Column(db.String(512), nullable = True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)
    ip_address = db.Column(db.String(255), nullable = True)
    created_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp(), index = True)
    email_sent = db.Column(db.Boolean, nullable = False, default = False, server_default = db.false())
    email_error = db.Column(db.String(255), nullable = True)
    addressed_at = db.Column(db.DateTime, nullable = True)
    addressed_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)

    user = db.relationship("User", foreign_keys = [user_id])
    addressed_by_user = db.relationship("User", foreign_keys = [addressed_by])
    # passive_deletes: the FK is ON DELETE CASCADE, so deleting a submission lets the database
    # remove its notes instead of the ORM loading and deleting them one by one.
    notes = db.relationship("FeedbackNote", cascade = "all, delete-orphan", passive_deletes = True,
                            order_by = "FeedbackNote.created_at")

    @property
    def is_addressed(self):
        return self.addressed_at is not None

    @property
    def email_status(self):
        """'sent', 'failed' (email_error says why), or 'unknown': the /feedback route always records
        a reason on a failed send, so email_sent=False with no reason means the status commit after
        the send failed and the mail may well have gone out."""
        if self.email_sent:
            return "sent"
        return "failed" if self.email_error else "unknown"

    def mark_addressed(self, user):
        self.addressed_at = db.func.current_timestamp()
        self.addressed_by = user.id

    def reopen(self):
        self.addressed_at = None
        self.addressed_by = None

    def __repr__(self):
        return f"<FeedbackSubmission {self.id} addressed={self.is_addressed}>"

class FeedbackNote(db.Model):
    """A timestamped site-admin note on a FeedbackSubmission. Deleted with it (DB cascade) or
    individually via feedback_admin.delete_note."""
    __tablename__ = "feedback_notes"

    id = db.Column(db.Integer, primary_key = True)
    feedback_id = db.Column(db.Integer, db.ForeignKey("feedback_submissions.id", ondelete = "CASCADE"),
                            nullable = False, index = True)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = False)
    text = db.Column(db.String(2000), nullable = False)
    created_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp())

    author = db.relationship("User", foreign_keys = [author_id])

    def __repr__(self):
        return f"<FeedbackNote {self.id} on feedback {self.feedback_id}>"


class ScrapeRun(db.Model):
    """One attempt to bring a source up to date: a scheduled/manual scrape, an upload, a rollback, or
    the one-time bootstrap. `is_active` marks the version the site is currently built from (at most one
    per source -- partial unique index). The S3 object at `s3_key` is never deleted."""
    __tablename__ = "scrape_runs"
    __table_args__ = (
        db.Index("uq_scrape_runs_active_source", "source_key", unique = True,
                 postgresql_where = db.text("is_active")),
    )

    STATUS_VALIDATING = "validating"
    STATUS_RUNNING = "running"
    STATUS_NO_NEW_DATA = "no_new_data"
    STATUS_REJECTED = "rejected"
    STATUS_FAILED = "failed"
    STATUS_HELD = "held"
    STATUS_PUBLISHED = "published"
    STATUS_DISCARDED = "discarded"
    STATUS_PUBLISH_FAILED = "publish_failed"
    IN_FLIGHT = (STATUS_VALIDATING, STATUS_RUNNING)
    STATUSES = (STATUS_VALIDATING, STATUS_RUNNING, STATUS_NO_NEW_DATA, STATUS_REJECTED, STATUS_FAILED,
                STATUS_HELD, STATUS_PUBLISHED, STATUS_DISCARDED, STATUS_PUBLISH_FAILED)

    TRIGGER_SCHEDULE = "schedule"
    TRIGGER_MANUAL = "manual"
    TRIGGER_UPLOAD = "upload"
    TRIGGER_ROLLBACK = "rollback"
    TRIGGER_BOOTSTRAP = "bootstrap"
    # An upload of a file OLDER than the live version: published into the history, never live.
    TRIGGER_HISTORY = "history"
    TRIGGERS = (TRIGGER_SCHEDULE, TRIGGER_MANUAL, TRIGGER_UPLOAD, TRIGGER_ROLLBACK, TRIGGER_BOOTSTRAP, TRIGGER_HISTORY)
    # A run that is `published` is one of three things, told apart by its trigger: a version that went
    # live (these four), an older file added to the history (TRIGGER_HISTORY), or the log row of a
    # roll back (TRIGGER_ROLLBACK). Anything that means "a version of the source" filters on this.
    LIVE_TRIGGERS = (TRIGGER_BOOTSTRAP, TRIGGER_SCHEDULE, TRIGGER_MANUAL, TRIGGER_UPLOAD)

    id = db.Column(db.Integer, primary_key = True)
    source_key = db.Column(db.String(64), nullable = False, index = True)
    data_source_id = db.Column(db.Integer, db.ForeignKey("data_sources.id"), nullable = True)
    trigger = db.Column(db.String(20), nullable = False)
    status = db.Column(db.String(20), nullable = False, index = True)
    started_at = db.Column(db.DateTime, nullable = False, default = lambda: datetime.now(timezone.utc).replace(tzinfo = None))
    finished_at = db.Column(db.DateTime, nullable = True)
    scraped_on = db.Column(db.Date, nullable = True)
    data_until = db.Column(db.Date, nullable = True)
    previous_data_until = db.Column(db.Date, nullable = True)
    content_hash = db.Column(db.String(64), nullable = True)
    s3_key = db.Column(db.String(512), nullable = True)
    original_filename = db.Column(db.String(255), nullable = True)
    is_active = db.Column(db.Boolean, nullable = False, default = False, server_default = db.false())
    check_results = db.Column(db.JSON, nullable = True)
    notices = db.Column(db.JSON, nullable = True)
    error = db.Column(db.Text, nullable = True)
    triggered_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)
    decided_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)
    decided_at = db.Column(db.DateTime, nullable = True)
    rollback_of_run_id = db.Column(db.Integer, db.ForeignKey("scrape_runs.id"), nullable = True)

    triggered_by = db.relationship("User", foreign_keys = [triggered_by_user_id])
    decided_by = db.relationship("User", foreign_keys = [decided_by_user_id])

    @validates("status", "trigger")
    def _known_value(self, name, value):
        # Both columns are free text in the database; a misspelt status would sit outside every
        # filter (never swept, never listed as held), so it is refused where it is set.
        known = self.STATUSES if name == "status" else self.TRIGGERS
        if value not in known:
            raise ValueError(f"unknown scrape run {name} {value!r}")
        return value

    def __repr__(self):
        return f"<ScrapeRun {self.id} {self.source_key} {self.status}>"


class SourceSettings(db.Model):
    """Mutable per-source switches (the static parts live in data_scraping/registry.py)."""
    __tablename__ = "source_settings"

    source_key = db.Column(db.String(64), primary_key = True)
    schedule_enabled = db.Column(db.Boolean, nullable = False, default = False, server_default = db.false())
    auto_publish = db.Column(db.Boolean, nullable = False, default = False, server_default = db.false())
    consecutive_failures = db.Column(db.Integer, nullable = False, default = 0, server_default = "0")
    paused_reason = db.Column(db.String(255), nullable = True)
    updated_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)
    updated_at = db.Column(db.DateTime, nullable = True)

    def __repr__(self):
        return f"<SourceSettings {self.source_key}>"

class SourceNotifications(db.Model):
    """A user's opt-in to the morning "new data is available" email for one source
    (data_scraping/registry.py key). Set on My account > Notifications. Having a row is not access:
    the sender re-checks what the user may see every time (data_scraping/notify.py)."""
    __tablename__ = "source_notifications"
    __table_args__ = (db.UniqueConstraint("user_id", "source_key", name = "uq_source_notifications_user_source"),)

    id = db.Column(db.Integer, primary_key = True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete = "CASCADE"), nullable = False, index = True)
    source_key = db.Column(db.String(64), nullable = False)
    # The newest live version this user has been told about (or that was already live when they
    # turned the notification on). An email goes out only for a live version with a higher id, and
    # the marker moves only after the email was accepted, so a failed send is retried next morning.
    notified_run_id = db.Column(db.Integer, nullable = True)
    created_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp(),
                           server_default = db.func.current_timestamp())

    user = db.relationship("User")

    def __repr__(self):
        return f"<SourceNotifications user={self.user_id} source={self.source_key}>"


class SiteAdminKey(db.Model):
    __tablename__ = "site_admin_key"

    # Single-row table holding the bcrypt hash of the shared "site admin key" required for every
    # site-admin membership change (elevation, removal, site-admin invites and their renewal). The
    # row is absent until the first `flask rotate-site-admin-key` run -- "never set" is a legal
    # state all the gated routes refuse on.
    id = db.Column(db.Integer, primary_key = True)
    password_hash = db.Column(db.String(255), nullable = False)
    updated_at = db.Column(db.DateTime, nullable = False, default = db.func.current_timestamp())
    # NULL = rotated via the break-glass CLI (no acting web user).
    updated_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)

    def __repr__(self):
        return f"<SiteAdminKey updated {self.updated_at}>"

# --- Drug Analysis Service (DAS) row-level tables -------------------------------------------------
# The DAS Explorer serves raw sample rows (paginated/filtered server-side), not aggregated facts, so
# it gets its own tables instead of the DataPoints star schema. Ingested by `flask ingest-das` from
# the monthly nationalDAS workbook; history accumulates across files, keyed by sample number.

class DasDrugCodes(db.Model):
    __tablename__ = "das_drug_codes"

    # Natural key from the workbook's "Drug Id" sheet. Codes referenced by sample sheets but missing
    # from the lookup get placeholder rows (english_name = code) so the FKs below always hold.
    code = db.Column(db.String(255), primary_key = True)
    # english_name is the source's full name, which can embed synonym lists after semicolons
    # ("Psilocybin;(3-[2-(dimethylamino)ethyl]-...)"); display_name is its primary segment (fallback:
    # the code), computed at ingest -- what the explorer table and pivot labels show.
    display_name = db.Column(db.String(255), nullable = True)
    english_name = db.Column(db.String(500), nullable = True)
    french_name = db.Column(db.String(500), nullable = True)
    english_legal_name = db.Column(db.String(500), nullable = True)
    french_legal_name = db.Column(db.String(500), nullable = True)
    pharm_class = db.Column(db.String(255), nullable = True)
    pharm_subclass = db.Column(db.String(255), nullable = True)
    cas = db.Column(db.String(255), nullable = True)
    act = db.Column(db.String(255), nullable = True)
    schedule = db.Column(db.String(255), nullable = True)
    item = db.Column(db.String(255), nullable = True)

    def __repr__(self):
        return f"<DasDrugCode {self.code}: {self.english_name}>"

class DasSamples(db.Model):
    __tablename__ = "das_samples"

    sample_number = db.Column(db.String(255), primary_key = True)
    public_health = db.Column(db.Boolean, nullable = True)
    contains_nps = db.Column(db.Boolean, nullable = True)
    date_received = db.Column(db.Date, nullable = True, index = True)
    date_returned = db.Column(db.Date, nullable = True, index = True)
    city = db.Column(db.String(255), nullable = True)
    province = db.Column(db.String(50), nullable = True, index = True)
    description = db.Column(db.Text, nullable = True)
    # Denormalized "Psilocybin; Fentanyl" list of resolved drug names -- the table's display/substring-
    # filter column. The per-drug rows live in das_sample_drugs for pivot joins.
    drugs_identified = db.Column(db.Text, nullable = True)
    # Which monthly file the row came from (the filename's data-until month), for provenance.
    source_month = db.Column(db.Date, nullable = True, index = True)

    def __repr__(self):
        return f"<DasSample {self.sample_number} ({self.province})>"

class DasSampleDrugs(db.Model):
    __tablename__ = "das_sample_drugs"
    __table_args__ = (db.UniqueConstraint("sample_number", "position", name = "uq_das_sample_drug_position"),)

    id = db.Column(db.Integer, primary_key = True)
    sample_number = db.Column(db.String(255),
                              db.ForeignKey("das_samples.sample_number", ondelete = "CASCADE"),
                              nullable = False)
    drug_code = db.Column(db.String(255), db.ForeignKey("das_drug_codes.code"), nullable = False, index = True)
    position = db.Column(db.Integer, nullable = False)   # Drug ID 1..20 column the code came from

    def __repr__(self):
        return f"<DasSampleDrug {self.sample_number} #{self.position}: {self.drug_code}>"

class DasQuant(db.Model):
    __tablename__ = "das_quant"

    id = db.Column(db.Integer, primary_key = True)
    # Not an FK -- quantitation sample numbers aren't guaranteed to appear in the ID All sheet. And
    # no (sample, drug) unique constraint: one sample can carry multiple quantitations of one drug
    # (e.g. different units). Idempotency is by source_month -- each monthly file owns its month.
    sample_number = db.Column(db.String(255), nullable = False, index = True)
    public_health = db.Column(db.Boolean, nullable = True)
    date_received = db.Column(db.Date, nullable = True)
    date_returned = db.Column(db.Date, nullable = True)
    city = db.Column(db.String(255), nullable = True)
    province = db.Column(db.String(50), nullable = True, index = True)
    description = db.Column(db.Text, nullable = True)
    drug_code = db.Column(db.String(255), db.ForeignKey("das_drug_codes.code"), nullable = True)
    quantity = db.Column(db.Float, nullable = True)
    units = db.Column(db.String(50), nullable = True)
    source_month = db.Column(db.Date, nullable = True, index = True)

    def __repr__(self):
        return f"<DasQuant {self.sample_number}: {self.drug_code} {self.quantity} {self.units}>"

class DasNps(db.Model):
    __tablename__ = "das_nps"

    id = db.Column(db.Integer, primary_key = True)
    # Uncertified findings all share the literal sample number "N/A*", so there is no usable unique
    # key here; idempotency is by source_month, like das_quant.
    sample_number = db.Column(db.String(255), nullable = False, index = True)
    drug_code = db.Column(db.String(255), db.ForeignKey("das_drug_codes.code"), nullable = True)
    substance_name = db.Column(db.String(500), nullable = True)
    other_name = db.Column(db.Text, nullable = True)
    province = db.Column(db.String(50), nullable = True, index = True)
    finding_date = db.Column(db.Date, nullable = True)
    description = db.Column(db.Text, nullable = True)
    source_month = db.Column(db.Date, nullable = True, index = True)

    def __repr__(self):
        return f"<DasNps {self.sample_number}: {self.substance_name}>"