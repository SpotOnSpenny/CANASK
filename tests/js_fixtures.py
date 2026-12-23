"""Fixtures the JavaScript tests read that are made from Python definitions.

tests/js/fixtures/municipal_pages.json is every city's report as municipal.py describes it to the
page (its measures, tabs, sources and wording, with and without the seized-drug data), so
tests/js/municipal.dom.test.js draws the real descriptions with invented figures.
tests/unit/test_municipal_units.py fails when the committed file no longer matches the
definitions. To rewrite it after changing data_viz/municipal_cities.py:

    python -m tests.js_fixtures        (inside a container that has the app, e.g. the test image)
"""

import json
import pathlib

MUNICIPAL_PAGES = pathlib.Path(__file__).resolve().parent / "js" / "fixtures" / "municipal_pages.json"


def municipal_pages():
    from data_viz import municipal
    pages = {}
    for slug, city in municipal.CITIES.items():
        pages[slug] = {
            "name": city.name,
            "with_das": municipal._page(city, True),
            "without_das": municipal._page(city, False),
            "sources": {key: {"who": s.who, "what": s.what, "via": s.via, "url": s.url, "cadence": s.cadence}
                        for key, s in city.sources.items()},
            "series": {key: spec.grain for key, spec in city.series.items()},
            "layers": [{"key": layer.key, "label": layer.label, "short": layer.short, "src": layer.src,
                        "note": layer.note, "domain": layer.domain, "timed": layer.timed, "floor": layer.floor,
                        "bases": [{"key": b.key, "label": b.label, "unit": b.unit.format(years=5)} for b in layer.bases]}
                       for layer in city.layers],
            "breakdowns": [{"key": b.key, "label": b.label, "unit": b.unit, "src": b.src,
                            "rows": [label for label, _ in city.age_groups], "cols": list(city.genders)}
                           for b in city.breakdowns],
        }
    return pages


def write_municipal_pages():
    MUNICIPAL_PAGES.write_text(json.dumps(municipal_pages(), indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    write_municipal_pages()
    print(f"wrote {MUNICIPAL_PAGES}")
