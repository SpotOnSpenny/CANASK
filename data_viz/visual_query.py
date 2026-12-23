###########################################################################################
#                      Per-visual access (RBAC/visibility) + menu config                  #
# allowed_visuals() filters a province's Visuals by each visual's visibility level and the #
# drill hierarchy; build_province_menu() serves the menu config. The visual data itself is #
# served as normalized facts by visual_generic.build_province_generic().                  #
###########################################################################################

from collections import defaultdict

from flask import g
from sqlalchemy import case, or_

from data_viz.database import db
from data_viz.database.models import (Visuals, VisualQuery, DataPoints, DataSources, Groups,
                                       UserGroups, GroupVisuals, GroupDataSources,
                                       GroupLandingVisuals, UserLandingChoices)
from data_viz.auth.role_hierarchy import ROLE_HIERARCHY
from data_viz.auth.restricted import uncovered_source_ids


def _request_cache():
    """A per-request memo dict on flask.g (created lazily). Returns a throwaway dict outside an app
    context (CLI / tests) so callers never need to special-case it."""
    try:
        cache = getattr(g, "_visual_query_cache", None)
        if cache is None:
            cache = g._visual_query_cache = {}
        return cache
    except RuntimeError:   # working outside of application context
        return {}


def _viewer_context(user):
    """Precompute, once per call (allowed_visuals / accessible_provinces each build their own;
    nothing here is cached), what `user` is allowed to leverage for the per-visual visibility
    test below: whether they are signed in / a site admin, the data_source_ids they own (Data
    Owner+ in a group with the source), the visual ids granted to their groups (GroupVisuals),
    and the restricted sources they are NOT covered for (data_viz/auth/restricted.py) -- which no
    other entry in this tuple can override. The last is a DENY set sitting next to two ALLOW
    sets; for an anonymous viewer it is every restricted source, so it fails closed even for a
    caller that skips _can_see's signed-in test."""
    signed_in = user is not None and getattr(user, "is_authenticated", False)
    site_admin = signed_in and getattr(user, "site_admin", False)
    owned_sources, granted = set(), set()
    uncovered = uncovered_source_ids(user)
    if signed_in and not site_admin:
        memberships = UserGroups.query.filter_by(user_id=user.id).all()
        group_ids = [m.group_id for m in memberships]
        if group_ids:
            granted = {gv.visual_id for gv in
                       GroupVisuals.query.filter(GroupVisuals.group_id.in_(group_ids)).all()}
        owner_level = ROLE_HIERARCHY["Data Owner"]
        owner_group_ids = [m.group_id for m in memberships
                           if ROLE_HIERARCHY.get(m.role, -1) >= owner_level]
        if owner_group_ids:
            owned_sources = {gds.data_source_id for gds in GroupDataSources.query.filter(
                GroupDataSources.group_id.in_(owner_group_ids)).all()}
    return signed_in, site_admin, owned_sources, granted, uncovered


def _can_see(visual, signed_in, site_admin, owned_sources, granted, uncovered):
    """Whether a single visual passes its own visibility level for this viewer (ignoring the drill
    hierarchy, which allowed_visuals enforces separately)."""
    if visual.visibility == "public":
        return True
    if not signed_in:
        return False
    # A restricted source (data sharing agreement) is closed to everyone who isn't a member of a
    # group that holds it -- site admins included, and regardless of any GroupVisuals grant sitting
    # on some other group. Checked before every rule below so none of them can open it back up.
    if visual.data_source_id is not None and visual.data_source_id in uncovered:
        return False
    if site_admin:
        return True
    # A Data Owner of the visual's source sees it at any level (private or group).
    if visual.data_source_id is not None and visual.data_source_id in owned_sources:
        return True
    if visual.visibility == "group":
        return visual.id in granted
    return False   # private, and the viewer is neither site admin nor an owner of the source


def _prune_orphans(visuals, kept):
    """Remove from `kept` (a set of visual ids) any drill-child whose in-province parent chain is not
    also kept, so a child is never shown without its parent. Mutates and returns `kept`."""
    by_name = {v.name: v for v in visuals}
    changed = True
    while changed:
        changed = False
        for v in visuals:
            if v.id in kept and v.vis_parent_name:
                parent = by_name.get(v.vis_parent_name)
                if parent is None or parent.id not in kept:
                    kept.discard(v.id)
                    changed = True
    return kept


def _filter_visible(visuals, ctx):
    """Filter one province's Visuals to the visible set, given a precomputed viewer context `ctx`
    (from _viewer_context): apply each visual's visibility level, then prune any drill-child whose
    in-province parent chain was filtered out (no orphaned children in the menu)."""
    visible = {v.id for v in visuals if _can_see(v, *ctx)}
    _prune_orphans(visuals, visible)
    return [v for v in visuals if v.id in visible]


def allowed_visuals(user, province):
    """The Visuals in `province` a user may see, per each visual's visibility level (public / group /
    private). A drill-child is only reachable if its parent chain is also visible, so any visual whose
    in-province parent was filtered out is pruned (no orphaned children in the menu)."""
    # Order by id (insertion / "first appearance" order) so the menu config and its derived category
    # dropdowns stay in a stable order -- without an explicit sort Postgres returns rows in an unstable
    # physical order that drifts after UPDATEs (e.g. a visibility change), reordering the menu.
    visuals = Visuals.query.filter_by(province=province).order_by(Visuals.id).all()
    return _filter_visible(visuals, _viewer_context(user))


def geo_predicates_for(visuals):
    """{visual id: [its geo predicate values]} for `visuals`, in one query -- what
    _visual_has_data would otherwise look up one visual at a time."""
    ids = [v.id for v in visuals]
    geo_preds = defaultdict(list)
    if ids:
        for row in VisualQuery.query.filter(VisualQuery.filter_type == "geo",
                                            VisualQuery.for_visual_id.in_(ids)).all():
            geo_preds[row.for_visual_id].append(row.filter_value)
    return geo_preds


def reported_facts_for(visuals):
    """Everything _visual_has_data needs to answer for `visuals` without a query each: which
    combinations of (source, metric, second dimension) -- on their own, per geo type, and per
    province geo -- have at least one reported, non-zero fact. One DISTINCT query over those
    sources' facts; pass the result as `reported`. The filters here and the keys read in
    _visual_has_data are one rule written twice, pinned together by
    tests/integration/test_visual_query_db.py::TestBatchedHasData."""
    with_data = [v for v in visuals if v.metric]
    if not with_data:
        return set()
    source_ids = {v.data_source_id for v in with_data}
    in_sources = DataPoints.data_source_id.in_(source_ids - {None})
    if None in source_ids:
        in_sources = or_(in_sources, DataPoints.data_source_id.is_(None))
    province_geo = case((DataPoints.geo_type == "province", DataPoints.geo), else_=None)
    rows = db.session.query(
        DataPoints.data_source_id, DataPoints.data_metric, DataPoints.dimension2_type,
        DataPoints.geo_type, province_geo,
    ).filter(
        in_sources,
        DataPoints.data_metric.in_({v.metric for v in with_data}),
        DataPoints.data_type != "additional_rows",
        DataPoints.data_value.isnot(None),
        DataPoints.data_value != 0,
    ).distinct().all()
    reported = set()
    for source_id, metric, dimension2_type, geo_type, geo in rows:
        key = (source_id, metric, dimension2_type)
        reported.add(key)
        reported.add(key + (geo_type,))
        if geo is not None:
            reported.add(key + ("province", geo))
    return reported


def _visual_has_data(visual, geo_values=None, reported=None):
    """Whether a visual has anything to show. Structural visuals (no metric -- maps / drill headings /
    sourceless scaffolding) always count. A data-bearing visual counts only if it has at least one
    REPORTED, non-zero fact -- matching the frontend, which hides series that are entirely zero,
    suppressed, or not reported. So e.g. a territory whose every breakdown is suppressed is dropped
    from the menu instead of opening to an empty chart.

    `geo_values` is this visual's geo predicate list; pass it pre-loaded (e.g. batched in one query by
    accessible_provinces) to avoid a per-visual `_predicates` round-trip, else it's looked up here.
    `reported` is reported_facts_for's answer for a batch that includes this visual: with it there
    is no query here at all (the account page checks every page a user can open in one go)."""
    if not visual.metric:
        return True
    if geo_values is None:
        geo_values = _predicates(visual.id).get("geo", [])
    if visual.geo_type == "province" and not geo_values:
        return False   # province-level visual not scoped to a geo -> no data of its own
    if reported is not None:
        key = (visual.data_source_id, visual.metric, visual.dimension2_type)
        if visual.geo_type == "province":
            return key + ("province", geo_values[0]) in reported
        return (key + (visual.geo_type,) if visual.geo_type else key) in reported
    query = DataPoints.query.filter(
        DataPoints.data_source_id == visual.data_source_id,
        DataPoints.data_metric == visual.metric,
        DataPoints.data_type != "additional_rows",
        DataPoints.data_value.isnot(None),   # suppressed / not-reported have no numeric value
        DataPoints.data_value != 0,          # all-zero series are hidden, like the frontend does
    )
    if visual.geo_type:
        query = query.filter(DataPoints.geo_type == visual.geo_type)
    if visual.dimension2_type is not None:
        query = query.filter(DataPoints.dimension2_type == visual.dimension2_type)
    else:
        query = query.filter(DataPoints.dimension2_type.is_(None))
    if visual.geo_type == "province":
        query = query.filter(DataPoints.geo == geo_values[0])
    return query.first() is not None


def displayable_visuals(user, province):
    """`allowed_visuals` (visibility) further filtered to the visuals that actually have data to show
    (structural maps kept), with orphaned drill-children pruned. The single source the menu and the
    fact payload share, so they never disagree -- a visual the menu hides is never in the data."""
    allowed = allowed_visuals(user, province)
    geo_preds = geo_predicates_for(allowed)
    kept = {v.id for v in allowed if _visual_has_data(v, geo_preds.get(v.id, []))}
    _prune_orphans(allowed, kept)
    return [v for v in allowed if v.id in kept]


def displayable_by_province(user, provinces):
    """displayable_visuals for several provinces at once: {province: [Visuals]}, the same lists
    in the same order. A handful of queries in total (the viewer's context, the visuals, their
    geo predicates, one pass over the facts), where a displayable_visuals call per province
    costs a query per visual -- the account page's Starting charts tab lists every page a user
    can open and is re-rendered on every change."""
    provinces = list(provinces)
    if not provinces:
        return {}
    ctx = _viewer_context(user)
    by_province = defaultdict(list)
    for visual in Visuals.query.filter(Visuals.province.in_(provinces)).order_by(Visuals.id).all():
        by_province[visual.province].append(visual)
    visible = {province: _filter_visible(visuals, ctx) for province, visuals in by_province.items()}
    everything = [v for visuals in visible.values() for v in visuals]
    geo_preds = geo_predicates_for(everything)
    reported = reported_facts_for(everything)
    result = {}
    for province in provinces:
        allowed = visible.get(province, [])
        kept = {v.id for v in allowed if _visual_has_data(v, geo_preds.get(v.id, []), reported)}
        _prune_orphans(allowed, kept)
        result[province] = [v for v in allowed if v.id in kept]
    return result


def visible_scopes_by_source(user):
    """{data_source_id: {province scope, ...}} over every visual `user` may see: which sources they
    have any access to, and on which pages. The same per-visual rule as allowed_visuals (visibility
    level, grants, restricted sources, no orphaned drill children), for all provinces in one query.
    Whether a page has data is not checked here; intersect with accessible_provinces for that."""
    ctx = _viewer_context(user)
    by_province = defaultdict(list)
    for visual in Visuals.query.order_by(Visuals.id).all():
        by_province[visual.province].append(visual)
    scopes = defaultdict(set)
    for province, visuals in by_province.items():
        for visual in _filter_visible(visuals, ctx):
            if visual.data_source_id is not None:
                scopes[visual.data_source_id].add(province)
    return dict(scopes)


def accessible_provinces(user):
    """The set of provinces where the user can see at least one visual that has data -- used to gate
    the province nav links so a province whose every visual is hidden (RBAC) or empty (all
    suppressed / not reported, e.g. a small territory) doesn't show a dead link. Runs on every request
    (nav context processor): the viewer context is derived once and all visuals are loaded in one
    query; the per-visual data check short-circuits on the first visual with data (and a structural
    map returns immediately without a query).

    Memoized per request (it runs in the nav context processor on every render) and the per-visual geo
    predicates are batch-loaded in one query instead of a `_predicates` round-trip per visual."""
    # Cached by (user) for the duration of one request. This is a render-time, read-only helper (the nav
    # context processor), so it assumes no visibility/data mutation happens-then-gets-re-read within the
    # same request -- a POST mutates and only then renders, so the nav recompute already sees the change.
    cache = _request_cache()
    cache_key = ("accessible_provinces",
                 getattr(user, "id", None) if getattr(user, "is_authenticated", False) else None)
    if cache_key in cache:
        return cache[cache_key]

    ctx = _viewer_context(user)
    by_province = defaultdict(list)
    for visual in Visuals.query.all():
        by_province[visual.province].append(visual)
    # Batch every geo predicate up front (one query) so the has-data check below doesn't fire a
    # `_predicates` query per visual. _visual_has_data only reads geo_values[0], and only for province
    # visuals -- which carry a single geo predicate -- so the (unordered) grouping here is deterministic.
    geo_preds = defaultdict(list)
    for row in VisualQuery.query.filter_by(filter_type="geo").all():
        geo_preds[row.for_visual_id].append(row.filter_value)

    result = {province for province, visuals in by_province.items()
              if any(_visual_has_data(v, geo_preds.get(v.id, []))
                     for v in _filter_visible(visuals, ctx))}
    cache[cache_key] = result
    return result


def _menu_level(visual):
    """Parse a visual's free-form `level` string into an int, raising a clear, visual-identifying
    error on a manifest typo (e.g. "1a") instead of a bare ValueError mid-request."""
    if visual.level is None:
        return None
    try:
        return int(visual.level)
    except (TypeError, ValueError):
        raise ValueError(
            f"Visual {visual.province}/{visual.name} has a non-numeric level '{visual.level}'; "
            f"fix the manifest entry.")


def build_province_menu(province, user=None):
    """Return the menu/presentation config for a province plus its default visual, read from the
    Visuals table and filtered to what `user` may see and to visuals that have data. Replaces the
    static visuals.js."""
    allowed = displayable_visuals(user, province)
    config = {}
    for visual in allowed:
        config[visual.name] = {
            "type": visual.chart_type,
            "slug": visual.slug,
            "data-types": visual.data_types.split(",") if visual.data_types else None,
            "menu-parent": visual.menu_parent,
            "menu-name": visual.menu_name,
            "level": _menu_level(visual),
            "vis-parent": visual.vis_parent_name,
            "next-vis": visual.next_vis_name,
        }
    default, landing = landing_for(user, province, allowed)
    # Top-level menu dropdowns, derived from the level-1 visuals' menu_parent (ordered by first
    # appearance) -- the frontend builds its menu categories from this instead of a hard-coded list.
    categories = []
    for visual in allowed:
        if visual.level == "1" and visual.menu_parent and visual.menu_parent not in categories:
            categories.append(visual.menu_parent)
    return {"config": config, "default": default, "categories": categories, "landing": landing}


def landing_inputs(user):
    """The part of resolve_landing's reading that does not depend on the page: (the user's
    memberships, their groups' picks grouped by province). Load it once and pass it as `inputs`
    when resolving many pages in one request; None for an anonymous viewer."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    memberships = UserGroups.query.filter_by(user_id=user.id).all()
    picks = defaultdict(list)
    if memberships:
        for row in GroupLandingVisuals.query.filter(
                GroupLandingVisuals.group_id.in_([m.group_id for m in memberships])).all():
            picks[row.province].append(row)
    return memberships, picks


def landing_for(user, province, allowed, personal=True, inputs=None):
    """What `province`'s page opens on for `user`: (visual name or None, landing). `allowed` is
    the user's displayable_visuals for the province. In order:
      1. their own starting chart, then their groups' picks (resolve_landing);
      2. the site-wide flagged default, if they can see it;
      3. the first top-level visual they can see, else the shallowest one (a degenerate menu with
         no level-1 visual: never open straight into a deep drill child without its parent).
    `personal=False` skips the user's own choice -- what the page would open on WITHOUT it, which
    the account page shows as the "Default" option. `inputs` is landing_inputs(user), for a
    caller resolving several pages."""
    default, landing = resolve_landing(user, province, allowed, personal=personal, inputs=inputs)
    if default is None:
        default = next((v.name for v in allowed if v.is_default), None)
    if default is None:
        default = next((v.name for v in allowed if v.level == "1"), None)
    if default is None and allowed:
        default = min(allowed, key=lambda v: _menu_level(v) or 99).name
    return default, landing


def resolve_landing(user, province, allowed, personal=True, inputs=None):
    """The starting chart set for `user` on `province` by themselves or their groups:
    (visual name, landing). (None, None) when neither applies -- landing_for then falls back to
    the site-wide default. `allowed` is the user's displayable_visuals for the province, and only
    a level-1 visual in it ever counts: a choice or pick whose grant was removed, whose visibility
    was lowered or whose data is gone is skipped, never served.

    1. The user's OWN choice (UserLandingChoices, set on their account page from any chart they
       can see) wins outright. Skipped when `personal` is False.
    2. Otherwise their groups' picks (GroupLandingVisuals), ranked by the user's role in each
       group (highest first), then by membership row order (oldest first); the top one applies.

    `landing` is only non-None in case 2 when the groups picked DIFFERENT visuals: it is
    {"options": [{group, visual, visual_id, label}], "active": visual name} -- one option per
    visual (the best-ranked group stands for it), in rank order -- and makes the province page
    show its one-time "which chart do you want to see first?" notice. Answering it stores the
    user's own choice, after which this returns None for `landing`."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None, None
    entry_points = {v.id: v for v in allowed if v.level == "1"}
    if personal:
        choice = UserLandingChoices.query.filter_by(user_id=user.id, province=province).first()
        if choice is not None and choice.visual_id in entry_points:
            return entry_points[choice.visual_id].name, None

    if inputs is None:
        inputs = landing_inputs(user)
    memberships, picks_by_province = inputs
    if not memberships:
        return None, None
    picks = {row.group_id: entry_points[row.visual_id]
             for row in picks_by_province.get(province, [])
             if row.visual_id in entry_points}
    if not picks:
        return None, None

    ranked = sorted((m for m in memberships if m.group_id in picks),
                    key=lambda m: (-ROLE_HIERARCHY.get(m.role, -1), m.id))
    by_visual = {}   # visual id -> the best-ranked group that picked it (insertion = rank order)
    for membership in ranked:
        by_visual.setdefault(picks[membership.group_id].id, membership.group_id)
    top = picks[ranked[0].group_id]
    if len(by_visual) == 1:
        return top.name, None

    group_names = dict(Groups.query.with_entities(Groups.id, Groups.name)
                       .filter(Groups.id.in_(by_visual.values())).all())
    options = [{"group": group_names.get(group_id),
                "visual": entry_points[visual_id].name,
                "visual_id": visual_id,
                "label": entry_points[visual_id].menu_name or entry_points[visual_id].name}
               for visual_id, group_id in by_visual.items()]
    return top.name, {"options": options, "active": top.name}


# --------------------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------------------- #

def _predicates(visual_id):
    preds = defaultdict(list)
    for row in VisualQuery.query.filter_by(for_visual_id=visual_id).all():
        preds[row.filter_type].append(row.filter_value)
    return preds


def source_block(source):
    """The data_source dict every visual payload carries (also reused for the DAS source in the
    Confluence payload, so both halves of an overlay describe their source the same way)."""
    return {
        "name": source.name,
        "about": source.about,
        "link": source.link,
        "last_updated": source.last_updated_str,
        "data_until": source.data_until_str,
    }


def _base_block(visual):
    block = {}
    # Maps carry a data_source_id only for ownership/RBAC (drill-heading maps inherit their chain's
    # source); their payload is visual_options-only, so don't emit a data_source block for them.
    if visual.data_source_id and visual.data_shape != "map_none":
        source = DataSources.query.get(visual.data_source_id)
        if source:
            block["data_source"] = source_block(source)
    if visual.visual_options is not None:
        block["visual_options"] = visual.visual_options
    return block


def _value(point):
    """Reproduce the original JSON value type: text cell verbatim, else an int/float."""
    if point.data_value_text is not None:
        return point.data_value_text
    if point.data_value is None:
        return None
    if point.data_value.is_integer():
        return int(point.data_value)
    return point.data_value


