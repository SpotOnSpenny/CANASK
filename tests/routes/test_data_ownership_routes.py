"""Data-ownership bulk routes: per-source visibility and group visual grants (the
reconcile the modal's select-all controls rely on)."""
from data_viz.database.models import GroupVisuals, Visuals

from tests.factories import (
    grant_data_source,
    grant_visual,
    make_data_source,
    make_group,
    make_user,
    make_visual,
    unique,
)


def _owned_source(role="Data Owner"):
    """A data source + a group granted it + a user with `role` in that group."""
    source = make_data_source()
    group = make_group()
    grant_data_source(group, source)
    user = make_user(group=group, role=role)
    return source, group, user


class TestBulkSetVisibility:
    def test_owner_sets_all_visuals(self, client, db_session, login_as):
        source, _, owner = _owned_source()
        visuals = [make_visual(visibility="public", data_source=source),
                   make_visual(visibility="group", data_source=source)]
        login_as(owner)
        response = client.post(f"/v1/sources/{source.id}/visibility",
                               data={"visibility": "private"})
        assert response.status_code == 200
        assert f'id="vis-section-{source.id}"' in response.get_data(as_text=True)
        assert all(v.visibility == "private" for v in visuals)

    def test_non_owner_is_redirected_without_change(self, client, db_session, login_as):
        source, _, _ = _owned_source()
        visual = make_visual(visibility="public", data_source=source)
        outsider_group = make_group()
        login_as(make_user(group=outsider_group, role="Data Owner"))
        response = client.post(f"/v1/sources/{source.id}/visibility",
                               data={"visibility": "private"})
        assert response.status_code == 302
        assert visual.visibility == "public"

    def test_invalid_level_flashes_and_rerenders_unchanged(self, client, db_session,
                                                           login_as):
        source, _, owner = _owned_source()
        visual = make_visual(visibility="public", data_source=source)
        login_as(owner)
        response = client.post(f"/v1/sources/{source.id}/visibility",
                               data={"visibility": "banana"})
        assert response.status_code == 200
        assert visual.visibility == "public"

    def test_unknown_source_redirects(self, client, db_session, login_as):
        login_as(make_user(site_admin=True))
        response = client.post("/v1/sources/999999/visibility",
                               data={"visibility": "private"})
        assert response.status_code == 302

    def test_htmx_permission_failure_sends_hx_redirect(self, client, db_session, login_as):
        # An HTMX post must not get a 302 (it would swap the full dashboard into the partial
        # target) -- the bounce is an HX-Redirect full-page navigation instead.
        source, _, _ = _owned_source()
        visual = make_visual(visibility="public", data_source=source)
        login_as(make_user(group=make_group(), role="Data Owner"))
        response = client.post(f"/v1/sources/{source.id}/visibility",
                               data={"visibility": "private"},
                               headers={"HX-Request": "true"})
        assert response.status_code == 204
        assert response.headers["HX-Redirect"] == "/v1/data-ownership"
        assert visual.visibility == "public"
        # The 204 body is discarded by htmx, so the flash must NOT be consumed into it -- it
        # stays queued and renders on the follow-up full-page load the redirect triggers.
        assert b"do not have permission" not in response.data
        followup = client.get("/v1/data-ownership").get_data(as_text=True)
        assert "do not have permission" in followup

    def test_all_bulk_levels_require_confirm(self, client, db_session, login_as):
        # Every Set-all level -- including Public, the riskiest direction -- carries hx-confirm.
        source, _, owner = _owned_source()
        make_visual(visibility="private", data_source=source)
        login_as(owner)
        body = client.post(f"/v1/sources/{source.id}/visibility",
                           data={"visibility": "group"}).get_data(as_text=True)
        buttons = [chunk for chunk in body.split("<button")[1:]
                   if f"/v1/sources/{source.id}/visibility" in chunk]
        assert len(buttons) == 3
        assert all("hx-confirm=" in chunk for chunk in buttons)


class TestGroupSourceVisualsModal:
    def test_modal_renders_select_all_controls(self, client, db_session, login_as):
        source, group, owner = _owned_source()
        province = unique("prov")
        make_visual(province=province, data_source=source)
        login_as(owner)
        body = client.get(f"/v1/groups/{group.id}/sources/{source.id}/visuals"
                          ).get_data(as_text=True)
        assert 'data-scope="all"' in body
        assert f'data-scope="{province}"' in body
        assert f'data-province="{province}"' in body

    def test_modal_renders_province_accordions(self, client, db_session, login_as):
        source, group, owner = _owned_source()
        province = unique("prov")
        make_visual(province=province, data_source=source)
        login_as(owner)
        body = client.get(f"/v1/groups/{group.id}/sources/{source.id}/visuals"
                          ).get_data(as_text=True)
        assert f'data-bs-target="#visuals-acc-{province}"' in body
        assert f'id="visuals-acc-{province}"' in body
        # Collapsed by default: the collapse pane must NOT carry the "show" class.
        assert f'id="visuals-acc-{province}" class="accordion-collapse collapse"' in body
        assert f'data-count-for="{province}"' in body
        # The per-province bulk buttons survive the restructure.
        assert f'data-scope="{province}"' in body


class TestGroupSourceVisualsBulkGrant:
    def test_full_grant_across_provinces_and_drill_levels(self, client, db_session,
                                                          login_as):
        source, group, owner = _owned_source()
        province = unique("prov")
        parent = make_visual(province=province, name="parent", data_source=source,
                             next_vis_name="child")
        child = make_visual(province=province, name="child", data_source=source,
                            vis_parent_name="parent")
        other = make_visual(province=unique("prov"), data_source=source)
        login_as(owner)
        response = client.post(
            f"/v1/groups/{group.id}/sources/{source.id}/visuals",
            data={"visual_ids": [str(parent.id), str(child.id), str(other.id)]})
        assert response.status_code == 200
        granted = {gv.visual_id for gv in
                   GroupVisuals.query.filter_by(group_id=group.id).all()}
        assert granted == {parent.id, child.id, other.id}

    def test_orphan_child_is_dropped(self, client, db_session, login_as):
        source, group, owner = _owned_source()
        province = unique("prov")
        parent = make_visual(province=province, name="parent", data_source=source,
                             next_vis_name="child")
        child = make_visual(province=province, name="child", data_source=source,
                            vis_parent_name="parent")
        login_as(owner)
        client.post(f"/v1/groups/{group.id}/sources/{source.id}/visuals",
                    data={"visual_ids": [str(child.id)]})
        assert GroupVisuals.query.filter_by(group_id=group.id).count() == 0

    def test_empty_submit_clears_source_grants_only(self, client, db_session, login_as):
        source, group, owner = _owned_source()
        visual = make_visual(data_source=source)
        grant_visual(group, visual)
        other_source = make_data_source()
        grant_data_source(group, other_source)
        other_visual = make_visual(data_source=other_source)
        grant_visual(group, other_visual)
        login_as(owner)
        client.post(f"/v1/groups/{group.id}/sources/{source.id}/visuals", data={})
        granted = {gv.visual_id for gv in
                   GroupVisuals.query.filter_by(group_id=group.id).all()}
        assert granted == {other_visual.id}


class TestSiteDefaultStar:
    """The page-wide default is a site-admin setting: it is one per page across every source,
    and a Data Owner sees only their own sources, so one moving it would take the page off
    another owner's visual unseen."""

    def test_owner_cannot_set_the_site_default(self, client, db_session, login_as):
        source, _, owner = _owned_source()
        visual = make_visual(visibility="public", data_source=source, level="1")
        login_as(owner)
        response = client.post(f"/v1/visuals/{visual.id}/default")
        assert response.status_code == 302
        assert not visual.is_default

    def test_owner_cannot_clear_the_site_default(self, client, db_session, login_as):
        source, _, owner = _owned_source()
        visual = make_visual(visibility="public", data_source=source, level="1",
                             is_default=True)
        login_as(owner)
        client.post(f"/v1/visuals/{visual.id}/default")
        assert visual.is_default is True

    def test_owner_is_told_why_and_pointed_at_starting_charts(self, client, db_session, login_as):
        source, _, owner = _owned_source()
        visual = make_visual(visibility="public", data_source=source, level="1")
        login_as(owner)
        client.post(f"/v1/visuals/{visual.id}/default")
        followup = client.get("/v1/data-ownership").get_data(as_text=True)
        # The refusal's own words: the page's standing help text also says "Starting charts".
        assert "Only site admins can change a page" in followup

    def test_site_admin_sets_the_site_default(self, client, db_session, login_as):
        source, _, _ = _owned_source()
        visual = make_visual(visibility="public", data_source=source, level="1")
        login_as(make_user(site_admin=True))
        response = client.post(f"/v1/visuals/{visual.id}/default",
                               headers={"HX-Request": "true"})
        assert response.status_code == 200
        assert visual.is_default is True

    def test_owner_page_has_no_default_button(self, client, db_session, login_as):
        source, _, owner = _owned_source()
        visual = make_visual(visibility="public", data_source=source, level="1")
        login_as(owner)
        body = client.get("/v1/data-ownership").get_data(as_text=True)
        assert f"/v1/visuals/{visual.id}/visibility" in body
        assert f"/v1/visuals/{visual.id}/default" not in body

    def test_site_admin_page_has_the_default_button(self, client, db_session, login_as):
        source, _, _ = _owned_source()
        visual = make_visual(visibility="public", data_source=source, level="1")
        login_as(make_user(site_admin=True))
        body = client.get("/v1/data-ownership").get_data(as_text=True)
        assert f"/v1/visuals/{visual.id}/default" in body

    def test_owner_page_has_no_site_default_column(self, client, db_session, login_as):
        """A column of controls only site admins can use has no business on an owner's page."""
        source, _, owner = _owned_source()
        make_visual(visibility="public", data_source=source, level="1", is_default=True)
        login_as(owner)
        body = client.get("/v1/data-ownership").get_data(as_text=True)
        assert "Site default" not in body
        assert "bi-star" not in body

    def test_site_admin_page_has_the_site_default_column(self, client, db_session, login_as):
        source, _, _ = _owned_source()
        make_visual(visibility="public", data_source=source, level="1")
        login_as(make_user(site_admin=True))
        assert "Site default" in client.get("/v1/data-ownership").get_data(as_text=True)

    def test_visibility_change_keeps_the_column_out_for_an_owner(self, client, db_session,
                                                                 login_as):
        """The section is re-rendered by the visibility routes too, not only the page."""
        source, _, owner = _owned_source()
        visual = make_visual(visibility="private", data_source=source, level="1")
        login_as(owner)
        body = client.post(f"/v1/visuals/{visual.id}/visibility", data={"visibility": "public"},
                           headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "Site default" not in body
