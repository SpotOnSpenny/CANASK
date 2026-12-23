"""data_scraping/compare.py (the file half) and data_scraping/values.py: what a new version of a
source file changes, cell by cell -- and the one comparison rule tier 2's settled-revision check
shares with it."""
import datetime
import math

import pandas
import pytest

from data_scraping import checks, compare
from data_scraping.checks import ActiveVersion
from data_scraping.contracts import FileContract, SheetContract
from data_scraping.values import same_value, show
from tests.scrape_fixtures import fake_spec, write_csv

D = datetime.date


def rows(*triples):
    return [{"Region": region, "Year": year, "Value": value} for region, year, value in triples]


LIVE = rows(("Alberta", "2022", 10), ("Alberta", "2023", 20), ("Alberta", "2024", 30),
            ("Ontario", "2022", 5), ("Ontario", "2023", "Suppr."), ("Ontario", "2024", None))


def changes_between(tmp_path, old, new, spec=None):
    return compare.file_changes(spec or fake_spec(), write_csv(tmp_path / "old.csv", old),
                                write_csv(tmp_path / "new.csv", new))


class TestSameValue:
    @pytest.mark.parametrize("old, new", [
        (None, None), (None, ""), (float("nan"), None), (pandas.NA, float("nan")), ("  ", None),
        (5, 5.0), ("5", 5), ("5.0", "5"), (" Suppr.", "Suppr."), ("1\xa0000", "1 000"),
    ])
    def test_equal(self, old, new):
        assert same_value(old, new)

    @pytest.mark.parametrize("old, new", [
        (None, 0), (0, ""), (5, 6), ("Suppr.", 3), ("Suppr.", None), (float("nan"), "x"), ("a", "b"),
    ])
    def test_different(self, old, new):
        assert not same_value(old, new)

    def test_shown_without_a_trailing_point_zero(self):
        assert show(5.0) == "5" and show(21.94) == "21.94" and show(None) == "" and show("Suppr.") == "Suppr."
        assert show(float("nan")) == ""


class TestFileChanges:
    def test_identical_files_have_no_changes(self, tmp_path):
        out = changes_between(tmp_path, LIVE, LIVE)
        assert out["changes"] == []
        assert out["settled"]["changed"] == 0

    def test_a_revised_value_is_listed_with_both_sides_and_how_far_it_moved(self, tmp_path):
        new = rows(*[(r["Region"], r["Year"], 12 if (r["Region"], r["Year"]) == ("Alberta", "2022") else r["Value"])
                     for r in LIVE])
        out = changes_between(tmp_path, LIVE, new)
        assert out["changes"] == [{"table": "The file", "row": "Alberta", "column": "2022", "old": "10", "new": "12",
                                   "kind": "changed", "settled": True, "difference": "+2 (+20.0%)"}]

    def test_settled_means_older_than_the_newest_recent_periods(self, tmp_path):
        # FAKE_CONTRACT: recent_periods=1, so 2024 is recent and 2022/2023 are settled.
        new = rows(("Alberta", "2022", 11), ("Alberta", "2023", 20), ("Alberta", "2024", 33),
                   ("Ontario", "2022", 5), ("Ontario", "2023", "Suppr."), ("Ontario", "2024", None))
        out = changes_between(tmp_path, LIVE, new)
        assert {(c["column"], c["settled"]) for c in out["changes"]} == {("2022", True), ("2024", False)}
        assert out["settled"] == {"changed": 1, "total": 4, "percent": 25.0, "recent_periods": 1}
        assert out["changes"][0]["column"] == "2022"          # rewritten history is listed first

    def test_a_blank_that_stays_blank_is_not_a_change(self, tmp_path):
        out = changes_between(tmp_path, LIVE, LIVE + rows(("Alberta", "2025", 40), ("Ontario", "2025", 9)))
        assert out["changes"] == []

    def test_a_marker_that_becomes_a_number_is_a_change(self, tmp_path):
        new = [dict(r, Value=4) if r["Value"] == "Suppr." else r for r in LIVE]
        (change,) = changes_between(tmp_path, LIVE, new)["changes"]
        assert (change["old"], change["new"], change["difference"]) == ("Suppr.", "4", "")

    def test_a_new_period_is_counted_not_listed(self, tmp_path):
        out = changes_between(tmp_path, LIVE, LIVE + rows(("Alberta", "2025", 40), ("Ontario", "2025", 9)))
        (table,) = out["tables"]
        assert table["new_columns"] == ["2025"] and table["new_column_cells"] == 2
        assert table["added"] == 0 and out["changes"] == []

    def test_a_row_added_to_an_existing_period_and_one_that_disappears(self, tmp_path):
        new = [r for r in LIVE if (r["Region"], r["Year"]) != ("Ontario", "2022")] + rows(("Quebec", "2023", 7))
        out = changes_between(tmp_path, LIVE, new)
        kinds = {(c["row"], c["column"]): c["kind"] for c in out["changes"]}
        assert kinds == {("Ontario", "2022"): "removed", ("Quebec", "2023"): "added"}
        assert out["settled"]["changed"] == 1                 # a settled value that vanished counts
        (table,) = out["tables"]
        assert (table["added"], table["removed"], table["changed"]) == (1, 1, 0)

    def test_two_rows_that_differ_only_in_which_key_is_blank_stay_two_rows(self, tmp_path):
        from data_scraping.contracts import RevisionConfig
        contract = FileContract(ext="csv", sheets={None: SheetContract(
            required={"A": "any", "B": "any", "Year": "text", "Value": "number"},
            revision=RevisionConfig("Year", "Value", ("A", "B"), 0))})
        old = [{"A": "x", "B": None, "Year": "2023", "Value": 1}, {"A": None, "B": "x", "Year": "2023", "Value": 2}]
        new = [dict(old[0]), dict(old[1], Value=3)]
        out = changes_between(tmp_path, old, new, fake_spec(contract=contract))
        assert [(c["old"], c["new"]) for c in out["changes"]] == [("2", "3")]

    def test_a_sheet_with_no_key_reports_whole_rows(self, tmp_path):
        contract = FileContract(ext="csv", sheets={None: SheetContract(required={"day": "text", "kind": "text"})})
        old = [{"day": "2025-01-01", "kind": "Yes"}, {"day": "2025-01-02", "kind": "No"}]
        new = [old[0], {"day": "2025-01-03", "kind": "No"}]
        out = changes_between(tmp_path, old, new, fake_spec(contract=contract))
        assert out["settled"] is None and out["tables"][0]["whole_rows"]
        assert {(c["row"], c["kind"]) for c in out["changes"]} == {("2025-01-02 · No", "removed"),
                                                                   ("2025-01-03 · No", "added")}

    def test_a_custom_file_is_read_through_its_cells_hook(self, tmp_path):
        tables = {"old": {"Deaths (by month)": {("Fraser", "2025-04"): 12, ("Fraser", "2025-05"): 9}},
                  "new": {"Deaths (by month)": {("Fraser", "2025-04"): 13, ("Fraser", "2025-05"): 9,
                                                ("Fraser", "2025-06"): 4}}}
        contract = FileContract(ext="csv", custom=lambda path: None,
                                cells=lambda path: tables["old" if path.endswith("old.csv") else "new"])
        out = changes_between(tmp_path, LIVE, LIVE, fake_spec(contract=contract))
        assert [(c["row"], c["column"], c["old"], c["new"]) for c in out["changes"]] == [("Fraser", "2025-04", "12", "13")]
        assert out["tables"][0]["new_columns"] == ["2025-06"] and out["settled"] is None

    def test_no_cell_by_cell_reading_is_none_not_an_error(self, tmp_path):
        custom = fake_spec(contract=FileContract(ext="csv", custom=lambda path: None))
        assert changes_between(tmp_path, LIVE, LIVE, custom) is None
        assert changes_between(tmp_path, LIVE, LIVE, fake_spec(contract=None)) is None

    def test_the_real_bc_coroners_hook_keys_tables_by_title_and_grain(self, monkeypatch):
        import importlib
        from data_scraping import registry
        # The module registry will import by name: another test may have re-imported it, leaving
        # the package attribute pointing at an older copy.
        bcCoronersReport = importlib.import_module("data_scraping.sources.bcCoronersReport")
        frame = pandas.DataFrame({"Health Authority": ["Fraser", "Island"], "2025-04": [12, 3], "2025-05": [9, None]})
        monkeypatch.setattr(bcCoronersReport, "read_tables",
                            lambda path: {("Deaths by HA", "month"): frame, ("Notes", "other"): frame})
        cells = registry._coroners_cells("ignored.xlsx")
        assert list(cells) == ["Deaths by HA (by month)"]
        assert cells["Deaths by HA (by month)"][("Fraser", "2025-04")] == 12
        assert math.isnan(cells["Deaths by HA (by month)"][("Island", "2025-05")])


class TestFileSummary:
    """What one file holds, for a version with nothing to compare it with (the first one)."""

    def test_a_keyed_table_is_counted_by_rows_periods_values_and_blanks(self, tmp_path):
        out = compare.file_summary(fake_spec(), write_csv(tmp_path / "f.csv", LIVE))
        assert len(out) == 1
        table = out[0]
        assert (table["rows"], table["periods"], table["first_period"], table["last_period"]) == (2, 3, "2022", "2024")
        assert (table["values"], table["blank"]) == (5, 1)             # Ontario 2024 is blank; "Suppr." is a value
        assert table["preview"]["columns"] == ["2022", "2023", "2024"]
        assert table["preview"]["rows"] == [["Alberta", "10", "20", "30"], ["Ontario", "5", "Suppr.", ""]]

    def test_the_preview_is_the_first_rows_and_the_newest_periods(self, tmp_path):
        many = rows(*[(f"Region {r:02d}", str(year), r) for r in range(20) for year in range(2010, 2020)])
        table = compare.file_summary(fake_spec(), write_csv(tmp_path / "f.csv", many))[0]
        assert (table["rows"], table["periods"], table["width"]) == (20, 10, 10)
        assert table["preview"]["columns"] == [str(year) for year in range(2014, 2020)]
        assert len(table["preview"]["rows"]) == compare.PREVIEW_ROWS
        assert table["preview"]["rows"][0][0] == "Region 00"

    def test_a_sheet_with_no_key_keeps_its_own_column_headings(self, tmp_path):
        contract = FileContract(ext="csv", sheets={None: SheetContract(required={"day": "text", "kind": "text"})})
        table = compare.file_summary(fake_spec(contract=contract),
                                     write_csv(tmp_path / "f.csv", [{"day": "2025-01-01", "kind": "Yes"},
                                                                    {"day": "2025-01-02", "kind": "No"}]))[0]
        assert (table["rows"], table["periods"], table["values"]) == (2, None, None)
        assert table["preview"] == {"label": "day", "columns": ["kind"], "rows": [["2025-01-01", "Yes"], ["2025-01-02", "No"]]}

    def test_a_custom_file_is_summarised_through_its_cells_hook(self, tmp_path):
        cells = {"Deaths (by month)": {("Fraser", "2025-04"): 12, ("Fraser", "2025-05"): None, ("Island", "2025-04"): 3}}
        contract = FileContract(ext="csv", custom=lambda path: None, cells=lambda path: cells)
        table = compare.file_summary(fake_spec(contract=contract), write_csv(tmp_path / "f.csv", LIVE))[0]
        assert (table["name"], table["rows"], table["values"], table["blank"]) == ("Deaths (by month)", 2, 2, 1)
        assert table["preview"]["rows"] == [["Fraser", "12", ""], ["Island", "3", ""]]

    def test_a_file_read_row_by_row_is_shown_as_it_is(self, tmp_path):
        custom = fake_spec(contract=FileContract(ext="csv", custom=lambda path: None))
        table = compare.file_summary(custom, write_csv(tmp_path / "f.csv", LIVE))[0]
        assert (table["name"], table["rows"], table["width"]) == ("The file", 6, 3)
        assert table["preview"]["label"] == "Region" and table["preview"]["columns"] == ["Year", "Value"]
        assert table["preview"]["rows"][0] == ["Alberta", "2022", "10"]


class TestTier2UsesTheSameRule:
    """The settled-revision warning and the Compare page must agree. They did not: tier 2 compared
    values as strings, where a blank (NaN) never equals a blank, so every empty cell in an older
    period was counted as "changed" -- a 2% revision of Health Infobase was reported as 26.4%."""

    def _tier2(self, tmp_path, old, new):
        old_path, new_path = write_csv(tmp_path / "old.csv", old), write_csv(tmp_path / "new.csv", new)
        active = ActiveVersion(old_path, D(2024, 12, 31), checks.file_hash(old_path))
        return checks.tier2(fake_spec(), new_path, D(2025, 12, 31), checks.file_hash(new_path), active)

    @staticmethod
    def _as_strings(old, new, rev):
        """The comparison tier 2 used to make, kept here to prove the test data reproduces the bug."""
        periods = sorted(old[rev.period_column].dropna().astype(str).unique())
        settled = set(periods[:-rev.recent_periods])
        old_s = old[old[rev.period_column].astype(str).isin(settled)]
        merged = old_s.merge(new, on=list(rev.key_columns) + [rev.period_column], how="left", suffixes=("_old", "_new"))
        return float((merged[f"{rev.value_column}_old"].astype(str) != merged[f"{rev.value_column}_new"].astype(str)).mean())

    def test_blank_cells_in_settled_periods_are_not_revisions(self, tmp_path):
        # A marker ("Suppr.") makes pandas read Value as text, as it does for the real file; that is
        # the column type in which a blank is NA and NA != NA.
        old = rows(*[(f"R{i}", "2023", None) for i in range(20)], ("Alberta", "2023", "Suppr."), ("Alberta", "2024", 2))
        new = old + rows(("Alberta", "2025", 3))
        out = self._tier2(tmp_path, old, new)
        assert not [r for r in out.results if r.check == "settled_revisions"]
        from data_scraping.contracts import read_frames
        spec = fake_spec()
        frames = [read_frames(str(tmp_path / name), spec.contract)[None] for name in ("old.csv", "new.csv")]
        rev = spec.contract.sheets[None].revision
        assert self._as_strings(*frames, rev) > 0.9          # the old rule: 20 of 21 "changed"
        assert checks._settled_change_ratio(*frames, rev) == 0.0

    def test_the_percentage_is_the_one_compare_reports(self, tmp_path):
        old = rows(*[(f"R{i}", "2023", None if i % 2 else i) for i in range(20)], ("R0", "2024", 2))
        new = [dict(r, Value=99) if r["Region"] in ("R2", "R4") and r["Year"] == "2023" else r for r in old]
        new += rows(("R0", "2025", 3))
        out = self._tier2(tmp_path, old, new)
        (warning,) = [r for r in out.results if r.check == "settled_revisions"]
        assert "10.0% of settled values changed" in warning.message
        assert "Compare shows which" in warning.message
        settled = compare.file_changes(fake_spec(), write_csv(tmp_path / "o.csv", old),
                                       write_csv(tmp_path / "n.csv", new))["settled"]
        assert (settled["changed"], settled["total"], settled["percent"]) == (2, 20, 10.0)

    def test_a_settled_row_missing_from_the_new_file_counts(self, tmp_path):
        old = rows(("A", "2023", 1), ("B", "2023", 2), ("A", "2024", 3))
        new = rows(("A", "2023", 1), ("A", "2024", 3), ("A", "2025", 4))
        ratio = checks._settled_change_ratio(pandas.DataFrame(old), pandas.DataFrame(new),
                                             fake_spec().contract.sheets[None].revision)
        assert ratio == 0.5


class TestTier2AndCompareCountTheSameThings:
    """Two files where the two used to disagree: a row with no period, and a key listed twice."""

    @staticmethod
    def _both(tmp_path, old, new):
        from data_scraping.contracts import read_frames
        spec = fake_spec()
        old_path, new_path = write_csv(tmp_path / "old.csv", old), write_csv(tmp_path / "new.csv", new)
        frames = [read_frames(path, spec.contract)[None] for path in (old_path, new_path)]
        ratio = checks._settled_change_ratio(*frames, spec.contract.sheets[None].revision)
        settled = compare.file_changes(spec, old_path, new_path)["settled"]
        return round(ratio * 100, 1), settled["percent"]

    def test_a_row_with_no_period_is_not_a_settled_period(self, tmp_path):
        # Counted as a period, the blank sorts first: 2023 then stops being the newest ("recent")
        # period and its revision is called settled by one side only.
        old = rows(("A", None, 1), ("A", "2022", 5), ("A", "2023", 2))
        new = rows(("A", None, 1), ("A", "2022", 5), ("A", "2023", 9))
        assert self._both(tmp_path, old, new) == (0.0, 0.0)

    def test_a_key_listed_twice_counts_once_on_both_sides(self, tmp_path):
        old = rows(("A", "2022", 1), ("A", "2022", 1), ("B", "2022", 2), ("A", "2023", 3))
        new = rows(("A", "2022", 7), ("A", "2022", 7), ("B", "2022", 2), ("A", "2023", 3))
        assert self._both(tmp_path, old, new) == (50.0, 50.0)
