"""RBAC visibility matrix + menu building against real rows. Uses structural visuals
(metric=None, always 'has data') for the visibility matrix, and metric visuals with
DataPoints for the has-data rules."""
from data_viz.visual_query import (
    accessible_provinces,
    allowed_visuals,
    build_province_menu,
    displayable_by_province,
    displayable_visuals,
)

from tests.factories import (
    grant_data_source,
    grant_visual,
    make_data_source,
    make_datapoint,
    make_group,
    make_user,
    make_visual,
    make_visual_query,
    unique,
)


def names(visuals):
    return [v.name for v in visuals]


class TestVisibilityMatrix:
    def test_anonymous_sees_only_public(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="pub", visibility="public")
        make_visual(province=province, name="grp", visibility="group")
        make_visual(province=province, name="priv", visibility="private")
        assert names(allowed_visuals(None, province)) == ["pub"]

    def test_signed_in_without_grants_sees_only_public(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="pub", visibility="public")
        make_visual(province=province, name="grp", visibility="group")
        user = make_user()
        assert names(allowed_visuals(user, province)) == ["pub"]

    def test_group_grant_reveals_group_visual(self, db_session):
        province = unique("prov")
        visual = make_visual(province=province, name="grp", visibility="group")
        group = make_group()
        grant_visual(group, visual)
        member = make_user(group=group, role="Data Viewer")
        outsider = make_user()
        assert names(allowed_visuals(member, province)) == ["grp"]
        assert names(allowed_visuals(outsider, province)) == []

    def test_data_owner_of_source_sees_private(self, db_session):
        province = unique("prov")
        source = make_data_source()
        make_visual(province=province, name="priv", visibility="private", data_source=source)
        group = make_group()
        grant_data_source(group, source)
        owner = make_user(group=group, role="Data Owner")
        viewer = make_user(group=group, role="Data Viewer")  # below Data Owner: no ownership
        assert names(allowed_visuals(owner, province)) == ["priv"]
        assert names(allowed_visuals(viewer, province)) == []

    def test_site_admin_sees_everything(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="priv", visibility="private")
        admin = make_user(site_admin=True)
        assert names(allowed_visuals(admin, province)) == ["priv"]

    def test_orphaned_drill_child_pruned(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="parent", visibility="private",
                    next_vis_name="child")
        make_visual(province=province, name="child", visibility="public",
                    vis_parent_name="parent")
        # Child is public but its parent is hidden from anonymous -> pruned.
        assert names(allowed_visuals(None, province)) == []


class TestHasData:
    def _metric_visual(self, province, **kw):
        source = make_data_source()
        visual = make_visual(province=province, visibility="public", metric="deaths",
                             geo_type="province", data_source=source, **kw)
        return visual, source

    def test_visual_with_nonzero_fact_displays(self, db_session):
        province = unique("prov")
        visual, source = self._metric_visual(province)
        make_datapoint(source, geo=province, data_metric="deaths", data_value=5.0)
        from data_viz.database.models import VisualQuery
        from data_viz.database import db
        db.session.add(VisualQuery(filter_type="geo", filter_value=province,
                                   for_visual_id=visual.id))
        db.session.flush()
        assert names(displayable_visuals(None, province)) == [visual.name]

    def test_province_visual_without_geo_predicate_hidden(self, db_session):
        province = unique("prov")
        visual, source = self._metric_visual(province)
        make_datapoint(source, geo=province, data_metric="deaths", data_value=5.0)
        # No VisualQuery geo predicate -> not scoped to a geo -> no data of its own.
        assert names(displayable_visuals(None, province)) == []

    def test_all_zero_series_hidden(self, db_session):
        province = unique("prov")
        visual, source = self._metric_visual(province)
        make_datapoint(source, geo=province, data_metric="deaths", data_value=0.0)
        from data_viz.database.models import VisualQuery
        from data_viz.database import db
        db.session.add(VisualQuery(filter_type="geo", filter_value=province,
                                   for_visual_id=visual.id))
        db.session.flush()
        assert names(displayable_visuals(None, province)) == []

    def test_structural_visual_always_displays(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="map", visibility="public", metric=None,
                    data_shape="map_none")
        assert names(displayable_visuals(None, province)) == ["map"]


class TestBatchedHasData:
    """displayable_by_province answers "has data" from one pass over the facts
    (reported_facts_for) where displayable_visuals asks per visual. Two spellings of one rule:
    every case here must come out the same from both."""

    def _cases(self):
        """One province per has-data case. Returns {province: expected visual names}."""
        expected = {}

        def province_visual(case, value=5.0, predicate=True, fact_geo=None, data_type="counts",
                            fact_dim2=None, **visual_fields):
            province = unique(case)
            source = make_data_source()
            visual = make_visual(province=province, name=case, visibility="public", level="1",
                                 metric="deaths", geo_type="province", data_source=source,
                                 **visual_fields)
            if predicate:
                make_visual_query(visual, filter_value=province)
            make_datapoint(source, geo=fact_geo or province, data_metric="deaths",
                           data_value=value, data_type=data_type, dimension2_type=fact_dim2)
            return province

        expected[province_visual("reported")] = ["reported"]
        expected[province_visual("all_zero", value=0.0)] = []
        expected[province_visual("suppressed", value=None)] = []
        expected[province_visual("no_predicate", predicate=False)] = []
        expected[province_visual("other_geo", fact_geo="somewhere-else")] = []
        expected[province_visual("additional_only", data_type="additional_rows")] = []
        expected[province_visual("needs_dim2", dimension2_type="age_group")] = []
        expected[province_visual("has_dim2", dimension2_type="age_group",
                                 fact_dim2="age_group")] = ["has_dim2"]
        expected[province_visual("unwanted_dim2", fact_dim2="age_group")] = []

        # A nested geo type: any fact of that type counts, whichever geo it is for.
        province = unique("regional")
        source = make_data_source()
        make_visual(province=province, name="regional", visibility="public", level="1",
                    metric="deaths", geo_type="health_authority", data_source=source)
        make_visual(province=province, name="wrong_type", visibility="public", level="1",
                    metric="deaths", geo_type="city", data_source=source)
        make_datapoint(source, geo="Northern", geo_type="health_authority", data_metric="deaths")
        expected[province] = ["regional"]

        # No geo type at all: any fact of the metric counts.
        province = unique("anygeo")
        source = make_data_source()
        make_visual(province=province, name="anygeo", visibility="public", level="1",
                    metric="samples", geo_type=None, data_source=source)
        make_visual(province=province, name="other_metric", visibility="public", level="1",
                    metric="visits", geo_type=None, data_source=source)
        make_datapoint(source, geo="Northern", geo_type="health_authority", data_metric="samples")
        expected[province] = ["anygeo"]

        # A parent with no data takes its drill-down out with it; a structural map stays.
        province = unique("orphan")
        source = make_data_source()
        make_visual(province=province, name="map", visibility="public", level="1", metric=None)
        make_visual(province=province, name="empty_parent", visibility="public", level="1",
                    metric="deaths", geo_type="health_authority", data_source=source,
                    next_vis_name="child")
        make_visual(province=province, name="child", visibility="public", level="2",
                    metric=None, vis_parent_name="empty_parent")
        expected[province] = ["map"]
        return expected

    def test_every_case_matches_the_per_visual_check(self, db_session):
        expected = self._cases()
        batched = displayable_by_province(None, list(expected))
        for province, wanted in expected.items():
            assert names(displayable_visuals(None, province)) == wanted, province
            assert names(batched[province]) == wanted, province

    def test_visibility_is_applied_per_viewer(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="open", visibility="public", level="1")
        make_visual(province=province, name="closed", visibility="private", level="1")
        assert names(displayable_by_province(make_user(), [province])[province]) == ["open"]
        assert names(displayable_by_province(make_user(site_admin=True), [province])[province]) == ["open", "closed"]

    def test_province_with_no_visuals_is_an_empty_list(self, db_session):
        province = unique("prov")
        assert displayable_by_province(None, [province]) == {province: []}


class TestBuildProvinceMenu:
    def test_menu_config_shape_and_categories(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="v_one", visibility="public",
                    chart_type="bar", slug="v-one", data_types="counts,rates",
                    menu_parent="Deaths", menu_name="Visual One", level="1")
        make_visual(province=province, name="v_two", visibility="public",
                    chart_type="line", menu_parent="Harms", menu_name="Visual Two",
                    level="1")
        menu = build_province_menu(province)
        assert menu["categories"] == ["Deaths", "Harms"]
        entry = menu["config"]["v_one"]
        assert entry["type"] == "bar"
        assert entry["slug"] == "v-one"
        assert entry["data-types"] == ["counts", "rates"]
        assert entry["level"] == 1

    def test_default_prefers_flagged_visual(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="first", visibility="public", level="1")
        make_visual(province=province, name="flagged", visibility="public", level="1",
                    is_default=True)
        assert build_province_menu(province)["default"] == "flagged"

    def test_default_falls_back_to_first_level_one(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="deep", visibility="public", level="2")
        make_visual(province=province, name="shallow", visibility="public", level="1")
        assert build_province_menu(province)["default"] == "shallow"

    def test_default_none_when_empty(self, db_session):
        assert build_province_menu(unique("empty"))["default"] is None

    def test_hidden_visual_absent_from_config_and_data(self, db_session):
        """The single-source guarantee: what the menu hides is not in the payload."""
        from data_viz.visual_generic import build_province_generic
        province = unique("prov")
        make_visual(province=province, name="secret", visibility="private")
        make_visual(province=province, name="open", visibility="public")
        menu = build_province_menu(province)
        data = build_province_generic(province)
        assert "secret" not in menu["config"]
        assert "secret" not in data
        assert "open" in menu["config"]


class TestAccessibleProvinces:
    def test_province_with_public_structural_visual_is_accessible(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="map", visibility="public", metric=None)
        assert province in accessible_provinces(None)

    def test_province_with_only_private_visuals_hidden_from_anonymous(self, db_session):
        province = unique("prov")
        make_visual(province=province, name="priv", visibility="private", metric=None)
        assert province not in accessible_provinces(None)
        admin = make_user(site_admin=True)
        assert province in accessible_provinces(admin)
