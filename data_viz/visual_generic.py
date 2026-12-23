###########################################################################################
#                          Generic (fact-based) read path                                 #
# build_province_generic() is the V1 fact read path: it selects a visual's DataPoints using  #
# only the columns that actually filter (metric / geo_type / dimension2_type) and returns    #
# {metadata, facts}. key_kind / drill_chain are NOT selectors -- they ride along in each      #
# block for the client, which adapts the facts to Plotly in static/js/visualGeneration.js.    #
###########################################################################################

from flask import g, has_request_context
from sqlalchemy import func

from data_viz.completeness import partial_periods
from data_viz.database import db
from data_viz.database.models import DataPoints
from data_viz.visual_query import displayable_visuals, _predicates, _base_block, _value

# geo_type marking a province-level (flat) fact; province-level visuals share source+metric across
# provinces, so their facts are additionally scoped by geo (the province display name).
PROVINCE_GEO_TYPE = "province"


def build_province_generic(province, user=None):
    """Column-driven generic payload: {visual_id: {chart_type, shape, data_types, geo_type,
    drill_chain, data_source?, visual_options?, partial?, facts: [{dt, geo, t, d, d2, v}, ...]}}."""
    return {visual.name: visual_block(visual) for visual in displayable_visuals(user, province)}


def visual_block(visual):
    """One visual's payload block. Also what Confluence ships for the V1 half of an overlay, so
    the client can adapt it with the very same fact selectors the province page uses."""
    block = _base_block(visual)   # data_source (non-map) + visual_options
    block.update({
        "chart_type": visual.chart_type,
        "shape": visual.data_shape,
        "data_types": visual.data_types.split(",") if visual.data_types else None,
        "geo_type": visual.geo_type,
        "drill_chain": visual.drill_chain,
        "key_kind": visual.key_kind,
        "facts": _visual_facts(visual),
    })
    partial = _partial_periods(visual, block)
    if partial:
        block["partial"] = partial
    return block


def _source_last_months():
    """{data source id: newest "YYYY-MM" it has facts for}, for the sources that publish monthly.
    One grouped query, kept for the rest of the request (a province page builds a dozen blocks)."""
    if has_request_context() and "source_last_months" in g:
        return g.source_last_months
    rows = (db.session.query(DataPoints.data_source_id, func.max(DataPoints.time_frame))
            .filter(DataPoints.time_frame_type == "month").group_by(DataPoints.data_source_id).all())
    last = dict(rows)
    if has_request_context():
        g.source_last_months = last
    return last


def _partial_periods(visual, block):
    """The periods of this visual that are not complete yet (see data_viz/completeness.py), as
    period keys: the ones its facts carry plus the quarters and years that contain them. The client
    draws them apart on every chart; `data_source.data_until` in the same block says why."""
    if not block["facts"] or "data_source" not in block:
        return []
    return partial_periods({fact["t"] for fact in block["facts"]},
                           _source_last_months().get(visual.data_source_id),
                           block["data_source"].get("data_until"))


def visual_facets(visual):
    """(dimension values, (time_frame_type, data_type) pairs) of a visual's main facts, from ONE
    distinct query and without loading the facts: the dimension / dimension2 values as one set of
    strings (Confluence's substance crosswalk input) and the (grain, data type) pairs its facts
    carry (its grain toggle; the data type lets a heatmap count only its counts). Both empty for a
    metric-less visual or a province with no data for it."""
    if not visual.metric:
        return set(), set()
    query = _main_query(visual, _predicates(visual.id))
    if query is None:
        return set(), set()
    values, grain_types = set(), set()
    rows = query.with_entities(DataPoints.dimension_value, DataPoints.dimension2_value,
                               DataPoints.time_frame_type, DataPoints.data_type).distinct()
    for dimension, dimension2, grain, data_type in rows:
        values.update(v for v in (dimension, dimension2) if v is not None)
        grain_types.add((grain, data_type))
    return values, grain_types


def _visual_facts(visual):
    """Select a visual's DataPoints using only its self-describing columns (+ the VisualQuery geo /
    additional-metric predicates), and return them as plain fact dicts."""
    if not visual.metric:
        return []   # map_none: no data
    preds = _predicates(visual.id)
    facts = []
    main = _main_query(visual, preds)
    if main is None:
        return []
    facts.extend(_as_fact(p) for p in main.all())

    add_metrics = preds.get("additional_metric", [])
    if add_metrics:
        add = DataPoints.query.filter(
            DataPoints.data_source_id == visual.data_source_id,
            DataPoints.data_type == "additional_rows",
            DataPoints.data_metric.in_(add_metrics))
        if visual.geo_type:
            add = add.filter_by(geo_type=visual.geo_type)
        if visual.geo_type == PROVINCE_GEO_TYPE and preds.get("geo"):
            add = add.filter(DataPoints.geo == preds["geo"][0])
        facts.extend(_as_fact(p) for p in add.all())
    return facts


def _main_query(visual, preds):
    """The DataPoints query for a visual's main (non-additional) facts, or None when a
    province-level visual has no geo predicate (this province has no data for it). Callers must
    reject metric-less visuals first -- this would query data_metric=None."""
    # Province-level (flat) visuals share source+metric+dimension2_type across ALL provinces, so they
    # are meaningful only when scoped to this province's geo. The write path always emits a "geo"
    # predicate alongside such a visual's facts, so a *missing* geo predicate means this province has
    # no data for the visual (e.g. a territory whose breakdown is privacy-suppressed) -- return None
    # rather than leaking every other province's facts.
    if visual.geo_type == PROVINCE_GEO_TYPE and not preds.get("geo"):
        return None

    main = DataPoints.query.filter_by(data_source_id=visual.data_source_id, data_metric=visual.metric)
    if visual.geo_type:
        main = main.filter_by(geo_type=visual.geo_type)
    if visual.dimension2_type is not None:
        main = main.filter(DataPoints.dimension2_type == visual.dimension2_type)
    else:
        main = main.filter(DataPoints.dimension2_type.is_(None))
    # When the write path recorded the dimension values this visual owns (a "dimension" predicate per
    # emitted fact), scope to them so two visuals sharing every other selector but differing by dimension
    # value -- e.g. opioid vs stimulant harms-by-type -- don't return each other's facts. NULL-dimension
    # rows belong to no specific slice, so they're always kept.
    dims = preds.get("dimension")
    if dims:
        main = main.filter(DataPoints.dimension_value.in_(dims) | DataPoints.dimension_value.is_(None))
    if visual.geo_type == PROVINCE_GEO_TYPE:
        main = main.filter(DataPoints.geo == preds["geo"][0])
    return main


def _as_fact(p):
    return {"dt": p.data_type, "geo": p.geo, "t": p.time_frame, "g": p.time_frame_type,
            "d": p.dimension_value, "d2": p.dimension2_value, "v": _value(p)}


