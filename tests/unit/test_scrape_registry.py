import glob
import json
import os
import shutil

import pytest

from data_scraping import registry, checks
from data_viz import generate_visuals as gv

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUTPUT = os.path.join(REPO, "output")


def test_registry_keys_match_spec_keys():
    assert all(k == s.key for k, s in registry.SOURCES.items())


def test_every_target_source_is_registered():
    declared = {s for sources in gv.TARGET_SOURCES.values() for s in sources}
    assert declared <= set(registry.SOURCES)


class TestRegistryProblems:
    """registry.registry_problems runs when the module is imported, so a bad entry stops the app at
    start. The real list has none (the import above would have raised)."""

    @staticmethod
    def _spec(key, kind="v1"):
        return registry.SourceSpec(key, key, kind, f"{key} source", 30)

    def test_the_real_registry_has_none(self):
        assert registry.registry_problems(registry._SPECS) == []
        assert len(registry._SPECS) == len(registry.SOURCES)

    def test_a_kind_nothing_rebuilds(self):
        assert registry.registry_problems([self._spec("alpha", kind="V1")]) == [
            "alpha: kind 'V1' is not one of v1, das"]

    @pytest.mark.parametrize("key", ["source2", "bc_coroners", "bc-coroners", "sourcé"])
    def test_a_key_the_file_name_reader_would_not_match(self, key):
        problems = registry.registry_problems([self._spec(key)])
        assert problems == [f"{key}: a key is letters only (it is the token in the file name)"]

    def test_every_real_key_is_read_by_the_bootstrap_pattern(self):
        from data_scraping.orchestrator import _BOOTSTRAP_NAME
        for key in registry.SOURCES:
            assert _BOOTSTRAP_NAME.fullmatch(f"20260101_20260101_{key}.csv").group(3) == key

    def test_a_key_inside_another_key(self):
        problems = registry.registry_problems([self._spec("onOttawa"), self._spec("onOttawaPolice")])
        assert problems == ["onOttawa: is part of the key onOttawaPolice, so their files would be mixed up"]

    def test_a_key_registered_twice(self):
        assert registry.registry_problems([self._spec("alpha"), self._spec("alpha")]) == [
            "alpha: registered 2 times"]


def test_every_restricted_source_is_a_registered_source_by_exactly_its_name():
    """The Data Updates page hides a restricted source from a site admin outside its agreement by
    matching SourceSpec.data_source_name to the DataSources row's name (keys_outside_agreements).
    The row's name comes from the manifest, so the two strings must be the same one: a rename on
    either side would make the match fail and the page, run log, Compare, Download, the nightly
    report and Notifications would all show the source again, with nothing else failing."""
    manifests = os.path.join(REPO, "app_config", "visuals")
    restricted = set()
    for path in sorted(glob.glob(os.path.join(manifests, "*.json"))):
        with open(path, encoding="utf-8") as handle:
            data_source = json.load(handle).get("data_source") or {}
        if data_source.get("restricted") is True:
            restricted.add(data_source["name"])
    assert restricted, "no manifest declares a restricted source: the loop found nothing"
    by_name = {spec.data_source_name: spec.key for spec in registry.SOURCES.values()}
    assert restricted <= set(by_name), f"restricted source(s) with no registry entry of that name: {restricted - set(by_name)}"
    assert by_name[registry.get_source("drugChecking").data_source_name] == "drugChecking"
    assert registry.get_source("drugChecking").data_source_name in restricted


def test_scrape_paths_are_strings_not_imports():
    # web must be able to import the registry without Selenium installed
    assert all(s.scrape is None or ":" in s.scrape for s in registry.SOURCES.values())


def test_national_das_has_extended_time_limit_for_a_full_replay():
    # A rollback ("replay to here") re-ingests every published DAS workbook up to the target,
    # oldest first, in one transaction -- that can run long as history accumulates.
    assert registry.get_source("nationalDAS").time_limit == 1800


@pytest.mark.skipif(not os.path.isdir(OUTPUT), reason="needs the local output/ snapshot")
class TestRealFilesPassTier1:
    @pytest.mark.parametrize("key", [k for k, s in registry.SOURCES.items() if s.contract])
    def test_current_file_passes(self, key):
        spec = registry.get_source(key)
        files = sorted(f for f in os.listdir(OUTPUT) if f.endswith(f"_{key}.{spec.contract.ext}"))
        if not files:
            pytest.skip(f"no {key} file in output/")
        assert checks.tier1(os.path.join(OUTPUT, files[-1]), spec.contract).ok


@pytest.mark.skipif(not os.path.isdir(OUTPUT), reason="needs the local output/ snapshot")
class TestTargetSourcesCoverage:
    """Each cleaner must succeed with ONLY its declared sources present -- an undeclared read raises
    FileNotFoundError under strict=True. Uses a stub writer so no DB is needed."""

    @pytest.mark.parametrize("target", sorted(gv.TARGET_SOURCES))
    def test_cleaner_reads_only_declared_sources(self, target, tmp_path, monkeypatch):
        for source in gv.TARGET_SOURCES[target]:
            matches = sorted(f for f in os.listdir(OUTPUT) if f"_{source}." in f)
            if not matches:
                pytest.skip(f"no {source} file in output/")
            shutil.copy(os.path.join(OUTPUT, matches[-1]), tmp_path / matches[-1])

        class StubVisual:
            def __getattr__(self, name):
                return lambda *a, **k: self

        class StubWriter:
            def visual(self, *a, **k):
                return StubVisual()

        with gv.use_output_dir(str(tmp_path)):
            gv.V1_DIRECT[target](StubWriter(), target)


def test_context_driver_is_lazy_and_closed(monkeypatch, tmp_path):
    from data_scraping import context
    started = []

    class FakeDriver:
        def quit(self):
            started.append("quit")
    monkeypatch.setattr(context, "_start_driver", lambda download_dir: started.append("start") or FakeDriver())
    ctx = context.ScrapeContext(str(tmp_path), None, None)
    ctx.close()
    assert started == []
    ctx.driver
    ctx.driver
    ctx.close()
    assert started == ["start", "quit"]


def test_context_fetch_active_passes_active_key_and_dest(tmp_path):
    import datetime as dt
    import pytest
    from data_scraping import context
    calls = []
    active = context.ActiveMeta(dt.date(2025, 1, 1), dt.date(2025, 2, 1), "scrapes/k/1_a_b_k.xlsx")
    ctx = context.ScrapeContext(str(tmp_path), active, None, fetch_active=lambda key, dest: calls.append((key, dest)))
    ctx.fetch_active("/tmp/dest.xlsx")
    assert calls == [("scrapes/k/1_a_b_k.xlsx", "/tmp/dest.xlsx")]

    no_active = context.ScrapeContext(str(tmp_path), None, None, fetch_active=lambda *a: calls.append(a))
    with pytest.raises(RuntimeError, match="no active version"):
        no_active.fetch_active("/tmp/dest.xlsx")
    assert len(calls) == 1

    unwired = context.ScrapeContext(str(tmp_path), active, None)
    with pytest.raises(RuntimeError, match="no fetcher"):
        unwired.fetch_active("/tmp/dest.xlsx")


class TestTargetSourcesWithoutFiles:
    """The same question as TestTargetSourcesCoverage, answered from the cleaners' code so it runs
    where there is no output/ folder (CI): every source key a target's cleaner names, in itself or
    in any function it reaches, is declared for that target, and every declared one is named. A
    publish materializes only the declared files, so an undeclared read ends every publish of that
    target as publish_failed."""

    @staticmethod
    def _named_by(cleaner):
        import ast
        import inspect
        import sys
        import textwrap
        from data_viz import municipal_cleaners

        modules = {gv.__name__: gv, municipal_cleaners.__name__: municipal_cleaners}
        keys = set(registry.SOURCES)

        def ours(value):
            return inspect.isfunction(value) and value.__module__ in modules

        # pull_data is the shared reader: it names two sources itself (their own workbook layouts),
        # whoever calls it. What a cleaner reads is what it ASKS pull_data for.
        seen, found, todo = {gv.pull_data}, set(), [cleaner]
        while todo:
            function = todo.pop()
            if function in seen:
                continue
            seen.add(function)
            module = sys.modules[function.__module__]
            for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(function)))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in keys:
                    found.add(node.value)
                    continue
                name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
                if name is None:
                    continue
                value = getattr(module, name, None)
                if value is None:                  # a function imported inside the cleaner, from the other module
                    value = next((getattr(m, name) for m in modules.values() if hasattr(m, name)), None)
                if ours(value):
                    todo.append(value)
                elif isinstance(value, (tuple, list, frozenset, set)):
                    found.update(item for item in value if isinstance(item, str) and item in keys)
                elif isinstance(value, str) and value in keys:
                    found.add(value)
        return found

    @pytest.mark.parametrize("target", sorted(gv.TARGET_SOURCES))
    def test_a_cleaner_names_exactly_its_declared_sources(self, target):
        assert self._named_by(gv.V1_DIRECT[target]) == set(gv.TARGET_SOURCES[target])

    def test_the_reading_finds_a_source_reached_through_another_cleaner(self):
        # British Columbia's cleaner names no national source itself: it calls the national cleaner.
        assert "nationalHealthInfobase" in self._named_by(gv.V1_DIRECT["british-columbia"])
