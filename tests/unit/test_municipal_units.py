"""Municipal reports, the parts that need no database: the week and window period keys, which
rebuilds may go ahead without one of their sources, how a window reads on the page, and that
each city's description, the script and the map geometry name the same things."""
import json
import pathlib
import re

import pytest

from data_scraping import registry
from data_viz import generate_visuals as gv
from data_viz import municipal
from data_viz.municipal_spec import hood_slug

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = (ROOT / "data_viz" / "static" / "js" / "municipal.js").read_text()
GEO = json.loads((ROOT / "data_viz" / "static" / "assets" / "municipal_geo.json").read_text())


class TestPeriodKeys:
    @pytest.mark.parametrize("key, grain", [
        ("2026-11-16", "week"),            # a Monday
        ("2021/2025", "window"),
        ("2025-11/2026-10", "window"),
        ("2025/2025", "window"),           # a single year is still a window
    ])
    def test_canonical_keys_pass(self, key, grain):
        assert gv.period_key_problem(key, grain) is None

    @pytest.mark.parametrize("key, grain, why", [
        ("2026-11-17", "week", "Monday"),              # a Tuesday
        ("2026-02-30", "week", "not a date"),
        ("2026-W47", "week", "not a valid"),
        ("2025/2021", "window", "earlier period"),     # backwards
        ("2021/2025-10", "window", "same kind"),       # a year to a month
        ("2021-2025", "window", "not a valid"),        # the source's own spelling
        ("2026-11-16", "fortnight", "not a valid"),    # an unknown grain
    ])
    def test_other_keys_are_refused_with_the_reason(self, key, grain, why):
        assert why in gv.period_key_problem(key, grain)

    def test_the_older_grains_are_unchanged(self):
        assert gv.period_key_problem("2025", "year") is None
        assert gv.period_key_problem("2025-Q2", "quarter") is None
        assert gv.period_key_problem("2025-04", "month") is None
        assert gv.period_key_problem("2025-13", "month") is not None

    def test_a_week_or_a_window_is_never_an_incomplete_month(self):
        # completeness.py reasons about months; these two grains must stay out of it.
        from data_viz.completeness import last_month_of
        assert last_month_of("2026-11-16") is None
        assert last_month_of("2021/2025") is None


class TestSourcesARebuildCanDoWithout:
    @pytest.mark.parametrize("city", sorted(municipal.CITIES))
    def test_any_one_of_a_citys_files_can_be_missing(self, city):
        for source in gv.TARGET_SOURCES[city]:
            assert gv.may_be_missing(source, [city])

    def test_a_province_cleaner_still_needs_all_of_its_sources(self):
        for target, sources in gv.TARGET_SOURCES.items():
            if target in gv.SEPARABLE_TARGETS:
                continue
            for source in sources:
                assert not gv.may_be_missing(source, [target]), (target, source)

    def test_a_source_nothing_in_the_rebuild_reads_is_not_excused(self):
        assert not gv.may_be_missing("onOttawaPolice", ["ottawa"])

    def test_a_shared_source_is_needed_while_any_reader_needs_it(self, monkeypatch):
        monkeypatch.setitem(gv.TARGET_SOURCES, "elsewhere", ("onOttawaParamedic",))
        assert not gv.may_be_missing("onOttawaParamedic", ["ottawa", "elsewhere"])


class TestWindowsAndMonths:
    def test_a_window_of_years_reads_as_a_range_and_knows_its_length(self):
        assert municipal._window_label("2021/2025") == ("2021 to 2025", 5)

    def test_a_window_of_months_names_the_months(self):
        assert municipal._window_label("2025-11/2026-10") == ("Nov 2025 to Oct 2026", None)

    def test_month_keys_run_across_a_year_end(self):
        assert municipal._month_keys((2025, 11), (2026, 2)) == ["2025-11", "2025-12", "2026-01", "2026-02"]

    def test_month_keys_of_one_month(self):
        assert municipal._month_keys((2026, 6), (2026, 6)) == ["2026-06"]


EACH_CITY = pytest.mark.parametrize("city", list(municipal.CITIES.values()), ids=list(municipal.CITIES))
MANIFESTS = {"ottawa": "onOttawa.json", "winnipeg": "mbWinnipeg.json"}


def _items(city, kind=None):
    return [item for tab in city.tabs for section in tab.sections for item in section.items
            if kind is None or item["type"] == kind]


class TestACityIsOneDescription:
    """data_viz/municipal_cities.py describes a city; the cleaner writes what it names and the
    page draws it. Every name one part uses must be one another part defines."""

    @EACH_CITY
    def test_every_file_is_a_registered_source_the_cleaner_reads(self, city):
        assert set(city.files) <= set(registry.SOURCES)
        assert set(city.files) == set(gv.TARGET_SOURCES[city.slug])
        assert city.slug in gv.V1_DIRECT and city.slug in gv.SEPARABLE_TARGETS

    @EACH_CITY
    def test_every_source_is_read_from_one_of_the_citys_files(self, city):
        for key, source in city.sources.items():
            assert source.file in (*city.files, "das"), key
            assert source.url.startswith("https://"), key

    @EACH_CITY
    def test_every_measure_names_a_series_and_a_source_the_city_has(self, city):
        keys = [measure.key for measure in city.measures]
        assert len(keys) == len(set(keys))
        for measure in city.measures:
            assert measure.series in (*city.series, "das_monthly"), measure.key
            assert measure.src in city.sources, measure.key
            assert measure.domain in {"harm", "supply", "int"}, measure.key
            assert measure.layer is None or measure.layer in {layer.key for layer in city.layers}, measure.key
        assert set(city.lead) <= set(keys) and city.range_measure in keys
        assert city.series[city.measures[keys.index(city.range_measure)].series].grain == "week"

    @EACH_CITY
    def test_every_tab_item_names_something_the_city_has(self, city):
        measures = {measure.key for measure in city.measures}
        layers = {layer.key for layer in city.layers}
        breakdowns = {spec.key for spec in city.breakdowns}
        for tab in city.tabs:
            assert tab.layer in (None, "", *layers), tab.key
            for section in tab.sections:
                assert section.dot is None or section.dot in measures, section.heading
        for item in _items(city):
            assert item.get("measure") is None or item["measure"] in measures, item
            assert item.get("layer") is None or item["layer"] in layers, item
            assert item.get("scrub") is None or item["scrub"] in layers, item
            assert set(item.get("keys", ())) <= breakdowns, item
            assert {measure for _, measure in item.get("levels", ())} <= measures, item

    @EACH_CITY
    def test_every_layer_and_breakdown_cites_a_source_the_city_has(self, city):
        for part in (*city.layers, *city.breakdowns):
            assert part.src in city.sources, part.key
        for entry in city.about:
            assert entry[1] in ({m.key for m in city.measures} if len(entry) == 2 else city.sources), entry
            assert len(entry) == 2 or entry[2] in {layer.key for layer in city.layers}, entry

    @EACH_CITY
    def test_a_breakdown_chart_is_offered_only_where_the_city_has_breakdowns(self, city):
        assert bool(_items(city, "breakdown")) == bool(city.breakdowns)
        if city.breakdowns:
            assert city.age_groups and len(city.genders) == 2     # the chart has two sides
            bands = [band for _, some in city.age_groups for band in some]
            assert len(bands) == len(set(bands))

    @EACH_CITY
    def test_the_script_can_draw_every_kind_of_item(self, city):
        drawn = SCRIPT[SCRIPT.index("var ITEMS = {"):]
        for kind in {item["type"] for item in _items(city)}:
            assert re.search(r"\b%s: function" % kind, drawn), kind

    def test_the_script_names_no_city(self):
        for word in ("Ottawa", "Winnipeg", "Manitoba", "Ontario", "needle", "naloxone", "opioid"):
            assert word.lower() not in SCRIPT.lower(), word

    def test_which_layers_are_added_up_where(self):
        # A layer with a floor is added up on the server; one without ships its months to the page.
        layers = {city.slug: [(layer.key, layer.timed, layer.floor) for layer in city.layers]
                  for city in municipal.CITIES.values()}
        assert [entry for entry in layers["ottawa"] if entry[1]] == [("needles", True, 0)]
        # Winnipeg has no floor: its source publishes every patient row with the neighbourhood.
        assert layers["winnipeg"] == [("opioids", True, 0), ("naloxone", True, 0), ("meth", True, 0),
                                      ("alcohol", True, 0)]

    @EACH_CITY
    def test_the_manifest_declares_the_reports_one_access_row(self, city):
        manifest = json.loads((ROOT / "app_config" / "visuals" / MANIFESTS[city.slug]).read_text())
        assert manifest["data_source"]["name"] in {spec.source for spec in city.series.values()}
        [entry] = manifest["visuals"]
        assert (entry["province"], entry["visual_id"]) == (city.slug, city.report)
        assert entry["metric"] is None
        # Left undeclared on purpose: define-visuals resets declared options, and the cleaner
        # stores each file's dates there.
        assert entry["visual_options"] is None

    @EACH_CITY
    def test_the_city_scope_is_not_a_province_or_national_page(self, city):
        # It must stay out of starting charts, group picks and Confluence, which list page scopes.
        from data_viz.provinces import PROVINCE_CODES
        assert city.slug not in PROVINCE_CODES

    def test_the_pages_test_fixture_is_the_current_descriptions(self):
        # tests/js/municipal.dom.test.js draws from this file. After changing a city's
        # description: python -m tests.js_fixtures
        from tests import js_fixtures
        assert json.loads(js_fixtures.MUNICIPAL_PAGES.read_text()) == json.loads(
            json.dumps(js_fixtures.municipal_pages())), "run: python -m tests.js_fixtures"


class TestLayerKinds:
    """A Layer is a window, a monthly series, or a monthly series with a floor; a combination
    that is none of them is refused when the description is written."""

    @staticmethod
    def layer(bases=None, **kind):
        from data_viz.municipal_spec import Basis, Layer
        return Layer("k", "Label", "Short", "src", "Source", "metric",
                     bases or (Basis("count", "Count", "patients"),), "note", "harm", **kind)

    def test_the_three_kinds_are_accepted(self):
        self.layer()
        self.layer(period="latest 12 months")
        self.layer(timed=True)
        self.layer(timed=True, floor=5)

    def test_a_floor_without_timed_is_refused(self):
        # It would take the window branch, which never reads the floor: small counts would be sent.
        with pytest.raises(ValueError, match="needs timed=True"):
            self.layer(floor=5)

    def test_a_negative_floor_is_refused(self):
        with pytest.raises(ValueError, match="cannot be negative"):
            self.layer(timed=True, floor=-1)

    def test_a_floor_with_two_bases_is_refused(self):
        from data_viz.municipal_spec import Basis
        two = (Basis("count", "Total", "needles"), Basis("permonth", "Per month", "needles a month"))
        self.layer(two, timed=True)
        with pytest.raises(ValueError, match="one basis"):
            self.layer(two, timed=True, floor=5)

    def test_a_named_window_on_a_timed_layer_is_refused(self):
        with pytest.raises(ValueError, match="offers its own periods"):
            self.layer(timed=True, period="latest 12 months")

    def test_every_real_layer_is_one_of_the_kinds(self):
        # Building the descriptions ran the checks; this states what they hold today.
        for city in municipal.CITIES.values():
            for layer in city.layers:
                assert not layer.floor and not (layer.period and layer.timed)


class TestPeriodsOnOffer:
    MONTHS = [f"{year}-{month:02d}" for year in (2024, 2025, 2026) for month in range(1, 13)][3:26]   # Apr 2024..Feb 2026

    def test_the_latest_twelve_months_then_each_year_newest_first(self):
        periods = municipal._periods(self.MONTHS)
        assert [(key, label, option) for key, label, option, _ in periods] == [
            ("last12", "Mar 2025 to Feb 2026", "Latest 12 months"),
            ("2026", "Jan 2026 to Feb 2026", "2026 so far"),
            ("2025", "2025", "2025"),
            ("2024", "Apr 2024 to Dec 2024", "2024, in part")]
        assert periods[0][3] == self.MONTHS[-12:] and periods[2][3] == self.MONTHS[9:21]

    def test_a_short_series_offers_what_it_has(self):
        assert [(key, label, option) for key, label, option, _ in municipal._periods(["2026-01"])] == [
            ("last12", "Jan 2026", "Latest 1 months"), ("2026", "Jan 2026", "2026 so far")]

    def test_no_months_no_periods(self):
        assert municipal._periods([]) == []


class TestMapGeometry:
    def test_every_province_and_territory_is_drawn(self):
        assert len(GEO["provinces"]) == 13
        assert all(p["d"].startswith("M") and p["slug"] and set(p["view"]) == {"cx", "cy", "w", "h", "rot"}
                   for p in GEO["provinces"])

    def test_a_city_with_a_report_is_one_the_server_knows(self):
        with_report = {c["id"] for c in GEO["cities"] if c["status"] == "report"}
        assert with_report == set(municipal.CITIES)
        for city in GEO["cities"]:
            assert city["province"] in {p["code"] for p in GEO["provinces"]}
            if city["status"] == "report":
                assert set(city["views"]) == {"whole", "central"}

    def test_every_city_with_a_report_has_its_neighbourhoods(self):
        assert set(GEO["hoods"]) == set(municipal.CITIES)
        for hoods in GEO["hoods"].values():
            assert all(n["name"] and n["d"].startswith("M") and len(n["c"]) == 2 for n in hoods)

    def test_ottawa_has_its_116_neighbourhoods_once_each(self):
        ids = [n["id"] for n in GEO["hoods"]["ottawa"]]
        assert len(ids) == 116 and len(set(ids)) == 116 and all(isinstance(i, int) for i in ids)

    def test_a_winnipeg_neighbourhood_is_known_by_its_name(self):
        # The source's own ids repeat, so the id is the name as a slug: what the cleaner writes
        # as a fact's geo.
        hoods = GEO["hoods"]["winnipeg"]
        ids = [n["id"] for n in hoods]
        assert len(ids) == 237 and len(set(ids)) == 237
        assert all(n["id"] == hood_slug(n["name"]) for n in hoods)

    @pytest.mark.parametrize("name, slug", [("St. John's", "st-john-s"), ("West Broadway", "west-broadway"),
                                            ("  Kil-Cona Park ", "kil-cona-park"), ("Île Rouge", "le-rouge")])
    def test_the_map_builder_and_the_cleaner_slug_a_name_the_same_way(self, name, slug):
        from data_viz import build_municipal_geo
        assert hood_slug(name) == build_municipal_geo.hood_slug(name) == slug

    def test_a_city_keeps_the_same_ids_in_facts_and_on_the_map(self):
        for city in municipal.CITIES.values():
            assert all(isinstance(n["id"], city.hood_id) for n in GEO["hoods"][city.slug]), city.slug

    def test_province_slugs_are_the_sites_own(self):
        from data_viz.provinces import PROVINCE_CODES
        by_code = {p["code"]: p["slug"] for p in GEO["provinces"]}
        for slug, code in PROVINCE_CODES.items():
            assert by_code[code] == slug
