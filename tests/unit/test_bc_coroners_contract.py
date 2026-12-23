# BC Coroners' tier-1 contract: the title-keyed structural check in registry._coroners_validate.
# (The real workbook is covered by test_scrape_registry.TestRealFilesPassTier1[bcCoronersReport].)

import pandas
import pytest

from data_scraping import checks, registry
from data_scraping.sources.bcCoronersReport import index_tables, write_workbook

HAS = ("Interior", "Fraser", "Vancouver Coastal", "Island", "Northern", "British Columbia")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _frame(rows, headers):
    return pandas.DataFrame([[f"row {i}", *([1] * len(headers))] for i in range(rows)],
                            columns=["Label", *headers], dtype=object)


YEARS = [str(y) for y in range(2015, 2027)]
MONTH_HEADERS = [f"{2025 + (i + 3) // 12} {MONTHS[(i + 3) % 12]}" for i in range(13)]   # 2025 Apr .. 2026 Apr


def good_tables():
    ha = "Unregulated Drug Deaths by Health Authority of Injury"
    ha_rates = "Unregulated Drug Death Rates per 100,000 by Health Authority of Injury"
    age = "Unregulated Drug Deaths by Age Group"
    rate = "Age-Specific Unregulated Drug Death Rates per 100,000"
    tables = []
    for title, rows in ((ha, 6), (ha_rates, 6), (age, 10), (rate, 7)):
        tables.append((title, _frame(rows, YEARS)))
        tables.append((title, _frame(rows, MONTH_HEADERS)))
    for title, frame in tables:
        if title in (ha, ha_rates):
            frame["Label"] = list(HAS)
    for name in HAS:
        tables.append((f"{name} Health Authority: Unregulated Drug Deaths by Sex", _frame(3, YEARS)))
        tables.append((f"{name} Health Authority: Sex-Specific Unregulated Drug Death Rates per 100,000",
                       _frame(2, YEARS)))
    tables.append(("Unregulated Drug Deaths by Drug Types Relevant to Death", _frame(7, YEARS)))
    return tables


def _write(tmp_path, tables):
    path = str(tmp_path / "20260529_20260401_bcCoronersReport.xlsx")
    write_workbook(path, tables)
    return path


def _contract():
    return registry.get_source("bcCoronersReport").contract


def _tier1(tmp_path, tables):
    return checks.tier1(_write(tmp_path, tables), _contract())


def _message(outcome):
    return " | ".join(r.message for r in outcome.results)


def _without(tables, title, grain_cols):
    return [(t, f) for t, f in tables if not (t == title and len(f.columns) - 1 == grain_cols)]


def test_bc_coroners_is_onboarded_with_scraper():
    spec = registry.get_source("bcCoronersReport")
    assert registry.onboarded(spec)
    assert spec.scrape == "data_scraping.sources.bcCoronersReport:scrape"
    assert spec.time_limit == 1800
    assert registry.resolve_scrape(spec).__name__ == "scrape"


def test_complete_synthetic_workbook_passes(tmp_path):
    outcome = _tier1(tmp_path, good_tables())
    assert outcome.ok, _message(outcome)


def test_missing_monthly_ha_table_is_rejected_naming_the_title(tmp_path):
    title = "Unregulated Drug Deaths by Health Authority of Injury"
    outcome = _tier1(tmp_path, _without(good_tables(), title, 13))
    assert not outcome.ok
    assert title in _message(outcome) and "month" in _message(outcome)


def test_every_problem_is_listed_in_one_error(tmp_path):
    tables = _without(good_tables(), "Unregulated Drug Deaths by Age Group", 12)
    tables = [(t, f) for t, f in tables if not t.startswith("Island Health Authority: Unregulated Drug Deaths by Sex")]
    rate_title = "Age-Specific Unregulated Drug Death Rates per 100,000"
    drug_title = "Unregulated Drug Deaths by Drug Types Relevant to Death"
    for t, f in tables:
        if t == drug_title:
            f.iloc[0, 1] = "see note"
    tables = [(t, f.head(2) if (t == rate_title and len(f.columns) == 13) else f) for t, f in tables]
    message = _message(_tier1(tmp_path, tables))
    assert "Unregulated Drug Deaths by Age Group" in message
    assert "Island Health Authority: Unregulated Drug Deaths by Sex" in message
    assert f"'{rate_title}': 2 rows" in message          # row-count problem ...
    assert f"'{drug_title}': 1 non-numeric" in message   # ... and a cell problem, one message


@pytest.mark.parametrize("title", ["Unregulated Drug Deaths by Health Authority of Injury",
                                   "Unregulated Drug Death Rates per 100,000 by Health Authority of Injury"])
@pytest.mark.parametrize("columns", [13, 14])   # year (12 periods) and month (13) tables
def test_dropped_health_authority_row_is_named(tmp_path, title, columns):
    tables = [(t, f.iloc[[i for i, l in enumerate(f["Label"]) if l != "Island"]].reset_index(drop=True)
               if (t == title and len(f.columns) == columns) else f) for t, f in good_tables()]
    outcome = _tier1(tmp_path, tables)
    assert not outcome.ok
    assert f"'{title}': missing row 'Island'" in _message(outcome)


def test_renamed_health_authority_row_is_named(tmp_path):
    title = "Unregulated Drug Deaths by Health Authority of Injury"
    tables = good_tables()
    for t, f in tables:
        if t == title:
            f["Label"] = [("Vancouver\xa0Coastal" if l == "Vancouver Coastal" else "Interior Health" if l == "Interior" else l)
                          for l in f["Label"]]
    message = _message(_tier1(tmp_path, tables))
    assert "missing row 'Interior'" in message and "Vancouver Coastal" not in message


def test_too_few_rows_is_rejected(tmp_path):
    title = "Unregulated Drug Deaths by Drug Types Relevant to Death"
    tables = [(t, f.head(1) if t == title else f) for t, f in good_tables()]
    outcome = _tier1(tmp_path, tables)
    assert not outcome.ok and title in _message(outcome) and "rows" in _message(outcome)


def test_month_table_needs_thirteen_month_columns(tmp_path):
    title = "Unregulated Drug Deaths by Age Group"
    tables = [(t, f.iloc[:, :-1] if (t == title and len(f.columns) == 14) else f) for t, f in good_tables()]
    outcome = _tier1(tmp_path, tables)
    assert not outcome.ok and "12 month columns" in _message(outcome)


def test_unparseable_headers_are_reported_as_such(tmp_path):
    title = "Unregulated Drug Deaths by Health Authority of Injury"
    tables = [(t, f.rename(columns={"2020": "FY2020"}) if (t == title and "2020" in f.columns) else f)
              for t, f in good_tables()]
    outcome = _tier1(tmp_path, tables)
    assert not outcome.ok and title in _message(outcome) and "do not parse as years" in _message(outcome)


def test_non_numeric_cell_is_rejected_but_blank_is_fine(tmp_path):
    title = "Unregulated Drug Deaths by Drug Types Relevant to Death"
    blank, bad = good_tables(), good_tables()
    for tables, value in ((blank, None), (bad, "see note")):
        for t, f in tables:
            if t == title:
                f.iloc[0, 1] = value
    assert _tier1(tmp_path, blank).ok
    outcome = _tier1(tmp_path, bad)
    assert not outcome.ok and "see note" in _message(outcome)


def test_percentage_strings_are_numeric(tmp_path):
    title = "Unregulated Drug Deaths by Drug Types Relevant to Death"
    tables = good_tables()
    for t, f in tables:
        if t == title:
            f.iloc[0, 1] = "28.6%"
    assert _tier1(tmp_path, tables).ok


def test_unreadable_file_is_a_rejection(tmp_path):
    path = tmp_path / "20260529_20260401_bcCoronersReport.xlsx"
    path.write_bytes(b"not a workbook")
    assert not checks.tier1(str(path), _contract()).ok


def test_thousands_separator_is_rejected_by_name(tmp_path):
    # The cleaner's _coroners_clean_cell does not strip commas: "1,234" would become a silent gap.
    title = "Unregulated Drug Deaths by Health Authority of Injury"
    tables = good_tables()
    for t, f in tables:
        if t == title:
            f.iloc[0, 1] = "1,234"
    outcome = _tier1(tmp_path, tables)
    assert not outcome.ok
    assert "'1,234' (thousands separator" in _message(outcome)


def test_coroners_problems_is_pure_over_indexed_tables():
    # The scraper runs this on a fresh scrape before merging history; no file is involved.
    assert registry.coroners_problems(index_tables(good_tables())) == []
    tables = [(t, f[f["Label"] != "Northern"].reset_index(drop=True)) if len(f.columns) == 14 else (t, f)
              for t, f in good_tables()]
    problems = registry.coroners_problems(index_tables(tables))
    assert "month table 'Unregulated Drug Deaths by Health Authority of Injury': missing row 'Northern'" in problems
