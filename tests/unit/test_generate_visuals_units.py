"""Pure cleaning helpers in the V1 generation layer. The 3-state convention is the
load-bearing invariant: reported float (incl. genuine 0) / SUPPRESSED sentinel /
None (not reported -> no fact row). Collapsing any of these into 0 corrupts charts."""
import math

import pandas
import pytest

from data_viz import generate_visuals as gv
from data_viz.generate_visuals import (
    SUPPRESSED,
    _coroners_clean_cell,
    _coroners_frames_from_sheets,
    _coroners_month_key,
    _coroners_month_series,
    _derived_count,
    _derived_rate,
    _emit_fact,
    _emit_month_and_quarter,
    _bccsu_buckets,
    _infobase_cell,
    _period_keys,
    _quarter_of,
    _split_value,
    _sum_complete_quarters,
    additional_metric,
)


class TestInfobaseCell:
    @pytest.mark.parametrize("raw,expected", [
        ("47", 47.0),
        (12, 12.0),
        ("0", 0.0),                    # genuine zero is reported, not a gap
        ("12.5", 12.5),
        ("85%", 85.0),                 # percent sign stripped
        ("1\xa0234".replace("\xa0", ""), 1234.0),
    ])
    def test_reported(self, raw, expected):
        assert _infobase_cell(raw) == expected

    def test_suppressed_sentinel_passes_through(self):
        assert _infobase_cell("Suppr.") == SUPPRESSED

    @pytest.mark.parametrize("raw", [None, "", "   ", "n/a", float("nan")])
    def test_not_reported(self, raw):
        assert _infobase_cell(raw) is None

    def test_nbsp_stripped(self):
        assert _infobase_cell("\xa047\xa0") == 47.0


class TestDerivedCount:
    def test_derives_rounded_count(self):
        assert _derived_count(25.0, 200.0) == 50

    def test_suppression_propagates_from_either_input(self):
        assert _derived_count(SUPPRESSED, 200.0) == SUPPRESSED
        assert _derived_count(25.0, SUPPRESSED) == SUPPRESSED

    def test_none_propagates(self):
        assert _derived_count(None, 200.0) is None
        assert _derived_count(25.0, None) is None

    def test_zero_percent_is_zero_not_gap(self):
        assert _derived_count(0.0, 200.0) == 0


class TestDerivedRate:
    def test_per_100k(self):
        assert _derived_rate(50, 1_000_000) == 5.0

    def test_rounds_to_two_decimals(self):
        assert _derived_rate(7, 3_000_000) == round(7 / 3_000_000 * 100000, 2)

    def test_suppressed_count_propagates(self):
        assert _derived_rate(SUPPRESSED, 1_000_000) == SUPPRESSED

    def test_none_count_or_missing_population_skips(self):
        assert _derived_rate(None, 1_000_000) is None
        assert _derived_rate(50, None) is None
        assert _derived_rate(50, 0) is None  # falsy population must not divide


class TestCoronersCleanCell:
    @pytest.mark.parametrize("raw,expected", [
        ("47", 47.0),
        ("85%", 85.0),
        ("\xa012\xa0", 12.0),
        (3, 3),
        (2.5, 2.5),
    ])
    def test_reported(self, raw, expected):
        assert _coroners_clean_cell(raw) == expected

    @pytest.mark.parametrize("raw", ["", "   ", "n/a", None, float("nan")])
    def test_blank_or_non_numeric_is_none(self, raw):
        # Cell-level: a blank is "no number". Whether it's a 0 depends on its column, which
        # _coroners_frames_from_sheets decides (TestCoronersFramesFromSheets).
        assert _coroners_clean_cell(raw) is None


class TestEmitFact:
    class _StubVisual:
        def __init__(self):
            self.calls = []

        def fact(self, geo, time_frame, value, **kw):
            self.calls.append((geo, time_frame, value, kw))

    def test_none_emits_nothing(self):
        stub = self._StubVisual()
        _emit_fact(stub, "ontario", "2024", None)
        assert stub.calls == []

    def test_zero_and_suppressed_pass_through(self):
        stub = self._StubVisual()
        _emit_fact(stub, "ontario", "2024", 0)
        _emit_fact(stub, "ontario", "2024", SUPPRESSED, dimension="opioids")
        assert stub.calls[0][2] == 0
        assert stub.calls[1][2] == SUPPRESSED
        assert stub.calls[1][3] == {"dimension": "opioids"}


class TestSplitValue:
    def test_numeric_string_fills_both_columns(self):
        assert _split_value("47") == (47.0, "47")

    def test_non_numeric_string_is_text_only(self):
        assert _split_value("n/a") == (None, "n/a")

    def test_number_is_float_only(self):
        assert _split_value(12) == (12.0, None)

    def test_none(self):
        assert _split_value(None) == (None, None)


class TestAdditionalMetric:
    @pytest.mark.parametrize("label,expected", [
        ("Total Deaths", "total_deaths"),
        ("Total Opioid Deaths", "total_opioid_deaths"),
        ("Samples Tested", "total_samples_tested"),
    ])
    def test_stable_names(self, label, expected):
        assert additional_metric(label) == expected


# ---- Drug-checking expected-vs-actual helpers ----
import pandas

from data_viz.generate_visuals import (
    _drugcheck_repair_shifted,
    _norm_substance,
    classify_drugcheck_sample,
)

_STRIP_COLS = [
    "Fentanyl test strip", "Benzodiazepine test strip", "Nitazene test strip",
    "Xylazine test strip", "MDMA Test strip", "Medetomidine test strip",
]


def _sample(expected="Ketamine", **overrides):
    """One checked-sample row: every strip Not done, no FTIR identifications; override per test."""
    row = {"Expected Drug (1)": expected}
    for col in _STRIP_COLS:
        row[col] = "Not done"
    for i in range(1, 6):
        row[f"FTIR ({i})"] = None
    row.update(overrides)
    return row


class TestNormSubstance:
    @pytest.mark.parametrize("raw,expected", [
        ("Kétamine", "ketamine"),                    # accents decomposed and dropped
        ("Cocaïne", "cocaine"),
        ("Para-fluorofentanyl", "parafluorofentanyl"),  # punctuation removed
        ("Désalkylgidazépam", "desalkylgidazepam"),
        ("Cocaine HCl", "cocainehcl"),               # salt form kept, case folded
        ("Crack (cocaïne base)", "crackcocainebase"),
        ("MDMA - (3,4-Methylenedioxymethamphetamine)", "mdma34methylenedioxymethamphetamine"),
    ])
    def test_variants_collapse(self, raw, expected):
        assert _norm_substance(raw) == expected

    @pytest.mark.parametrize("raw", [None, float("nan")])
    def test_missing_is_empty(self, raw):
        assert _norm_substance(raw) == ""


class TestDrugcheckRepairShifted:
    # Column order mirrors the workbook: everything from "Expected Drug (2)" onward is shifted two
    # left in the broken rows, so strip vocab sits in the expected-drug-2 slot and FTIR names
    # pollute the last two strip columns.
    _COLS = (["Expected Drug (1)", "Expected Drug (2)", "Drug Category (2)"]
             + _STRIP_COLS + ["FTIR (1)", "FTIR (1.1) drug category"])

    def _frame(self):
        shifted = ["Speed", "Negative", "Not done", "Not done", "Not done", "Not done",
                   "Not done", "Caféine", "Stimulants", None, None]
        clean = ["MDMA", None, None, "Negative", "Not done", "Not done", "Not done",
                 "Not done", "Not done", "MDMA", "Stimulants"]
        return pandas.DataFrame([shifted, clean], columns=self._COLS)

    def test_shifted_row_realigned(self):
        repaired = _drugcheck_repair_shifted(self._frame())
        row = repaired.iloc[0]
        assert row["Fentanyl test strip"] == "Negative"
        assert row["MDMA Test strip"] == "Not done"        # FTIR name pollution gone
        assert row["Medetomidine test strip"] == "Not done"
        assert row["FTIR (1)"] == "Caféine"
        assert row["FTIR (1.1) drug category"] == "Stimulants"
        assert pandas.isna(row["Expected Drug (2)"])
        assert pandas.isna(row["Drug Category (2)"])

    def test_clean_row_untouched(self):
        repaired = _drugcheck_repair_shifted(self._frame())
        assert list(repaired.iloc[1]) == list(self._frame().iloc[1])

    def test_no_expected2_column_is_noop(self):
        df = pandas.DataFrame([["Ketamine"]], columns=["Expected Drug (1)"])
        assert _drugcheck_repair_shifted(df).equals(df)


class TestClassifyDrugcheckSample:
    def test_expected_only_via_ftir(self):
        row = _sample("Ketamine", **{"FTIR (1)": "Ketamine HCl"})
        assert classify_drugcheck_sample(row) == ("Ketamine", "expected_only")

    def test_accented_expected_drug(self):
        row = _sample("Kétamine", **{"FTIR (1)": "Kétamine"})
        assert classify_drugcheck_sample(row) == ("Ketamine", "expected_only")

    def test_expected_plus_via_strips(self):
        row = _sample("Fentanyl", **{"Fentanyl test strip": "Positive",
                                     "Benzodiazepine test strip": "Positive"})
        assert classify_drugcheck_sample(row) == ("Fentanyl", "expected_plus")

    def test_expected_plus_via_ftir(self):
        row = _sample("Cocaine", **{"FTIR (1)": "Cocaine HCL", "FTIR (2)": "Carfentanil HCL"})
        assert classify_drugcheck_sample(row) == ("Cocaine", "expected_plus")

    def test_not_expected(self):
        row = _sample("MDMA", **{"MDMA Test strip": "Negative", "FTIR (1)": "Caféine"})
        assert classify_drugcheck_sample(row) == ("MDMA", "not_expected")

    def test_fentanyl_analog_is_a_match_not_an_adulterant(self):
        row = _sample("Fentanyl", **{"FTIR (1)": "Parafluorofentanyl"})
        assert classify_drugcheck_sample(row) == ("Fentanyl", "expected_only")

    def test_fentanyl_found_in_other_drug_is_noteworthy(self):
        row = _sample("Cocaine", **{"FTIR (1)": "Cocaine", "Fentanyl test strip": "Positive"})
        assert classify_drugcheck_sample(row) == ("Cocaine", "expected_plus")

    # Cocaine vs crack match strictly by salt form; a bare "Cocaine" is ambiguous -> both.
    def test_crack_does_not_match_powder_form(self):
        row = _sample("Crack", **{"FTIR (1)": "Cocaine HCL"})
        assert classify_drugcheck_sample(row) == ("Crack cocaine", "not_expected")

    def test_crack_matches_base_form(self):
        row = _sample("Crack", **{"FTIR (1)": "Cocaine freebase"})
        assert classify_drugcheck_sample(row) == ("Crack cocaine", "expected_only")

    def test_cocaine_does_not_match_base_form(self):
        row = _sample("Cocaine", **{"FTIR (1)": "Cocaine freebase"})
        assert classify_drugcheck_sample(row) == ("Cocaine", "not_expected")

    def test_bare_cocaine_matches_both_forms(self):
        assert classify_drugcheck_sample(
            _sample("Crack", **{"FTIR (1)": "Cocaine"})) == ("Crack cocaine", "expected_only")
        assert classify_drugcheck_sample(
            _sample("Cocaine", **{"FTIR (1)": "Cocaine"})) == ("Cocaine", "expected_only")

    @pytest.mark.parametrize("expected", ["LSD", "Speed", "2C-B", "Unknown substance"])
    def test_uncharted_expected_drug_excluded(self, expected):
        assert classify_drugcheck_sample(_sample(expected, **{"FTIR (1)": "Caffeine"})) is None

    def test_no_usable_tests_excluded(self):
        row = _sample("Ketamine", **{"Xylazine test strip": "Not available"})
        assert classify_drugcheck_sample(row) is None

    def test_inconclusive_ftir_alone_excluded(self):
        row = _sample("Ketamine", **{"FTIR (1)": "Inconclusive"})
        assert classify_drugcheck_sample(row) is None

    def test_negative_strip_alone_is_usable(self):
        # The target's own strip that actually ran (Negative) keeps the sample in the denominator.
        row = _sample("Fentanyl", **{"Fentanyl test strip": "Negative"})
        assert classify_drugcheck_sample(row) == ("Fentanyl", "not_expected")

    def test_adulterant_strip_alone_cannot_conclude_not_expected(self):
        # A benzo strip says nothing about cocaine: with no test capable of detecting the
        # expected drug, the sample is excluded rather than counted as "not expected".
        for result in ("Positive", "Negative"):
            row = _sample("Cocaine", **{"Benzodiazepine test strip": result})
            assert classify_drugcheck_sample(row) is None

    def test_ftir_makes_any_target_testable(self):
        # A conclusive FTIR identification can detect every target, so its absence of a cocaine
        # match IS evidence -- the sample stays in the denominator.
        row = _sample("Cocaine", **{"FTIR (1)": "Caffeine"})
        assert classify_drugcheck_sample(row) == ("Cocaine", "not_expected")

    def test_dedicated_strip_makes_its_target_testable(self):
        # MDMA has a dedicated strip: a Negative on it alone concludes not_expected, while the
        # same lone strip result proves nothing about a target it cannot detect (covered above).
        row = _sample("MDMA", **{"MDMA Test strip": "Negative"})
        assert classify_drugcheck_sample(row) == ("MDMA", "not_expected")

    def test_2026_11_expected_spellings_reach_their_target(self):
        # New-cycle spellings: freebase cocaine is crack (as _DRUGCHECK_DRUG_CANON already says),
        # "sel" (salt) is powder cocaine, and the meth / ketamine typos must not drop the sample.
        for expected, target in [("Cocaine freebase", "Crack cocaine"), ("Freebase cocaine", "Crack cocaine"),
                                 ("Crack (Cocaine basée)", "Crack cocaine"), ("Cocaine (sel)", "Cocaine"),
                                 ("Métamphetamine", "Methamphetamine"), ("Ketamie", "Ketamine")]:
            row = _sample(expected, **{"FTIR (1)": "Caffeine"})
            assert classify_drugcheck_sample(row) == (target, "not_expected"), expected

    def test_2026_11_ftir_spellings_match_their_target(self):
        for expected, ftir in [("Cocaine", "Cocaine HCI"), ("Ketamine", "Ketamine HCi"), ("MDMA", "MDMA HCI"),
                               ("Methamphetamine", "Metamphetamine HCl"), ("Heroin", "Heroine HCL"),
                               ("Fentanyl", "Fentanyl HCl"), ("Fentanyl", "Acetylfentanyl base")]:
            row = _sample(expected, **{"FTIR (1)": ftir})
            assert classify_drugcheck_sample(row)[1] == "expected_only", (expected, ftir)
        row = _sample("Cocaine", **{"FTIR (1)": "Cocaine HCL", "FTIR (2)": "Ethylbromazolam"})
        assert classify_drugcheck_sample(row) == ("Cocaine", "expected_plus")

    def test_french_strip_readings_are_folded_by_the_loader(self):
        # classify compares against "Positive"/"Negative" only; _drugcheck_load folds the French
        # readings first (32 "Positif" fentanyl strips in the 2026-11 export were being excluded).
        from data_viz.generate_visuals import _drugcheck_canon_strip_readings
        frame = pandas.DataFrame([_sample("Fentanyl", **{"Fentanyl test strip": "Positif",
                                                       "Benzodiazepine test strip": "Négatif",
                                                       "Xylazine test strip": "Résultat Negative",
                                                       "Medetomidine test strip": "Non réalisé"})])
        row = _drugcheck_canon_strip_readings(frame).to_dict("records")[0]
        assert [row[c] for c in ("Fentanyl test strip", "Benzodiazepine test strip", "Xylazine test strip",
                                 "Medetomidine test strip")] == ["Positive", "Negative", "Negative", "Not done"]
        assert classify_drugcheck_sample(row) == ("Fentanyl", "expected_only")

    def test_every_canon_target_has_ftir_match_entry(self):
        # classify's found-check indexes _DRUGCHECK_FTIR_MATCH by canon target; a new target row
        # without a match set would silently classify everything as not_expected (.get fallback).
        from data_viz.generate_visuals import _DRUGCHECK_FTIR_MATCH, _DRUGCHECK_TARGET_CANON
        assert set(_DRUGCHECK_TARGET_CANON.values()) <= set(_DRUGCHECK_FTIR_MATCH)


class TestDrugcheckMonths:
    def test_normal_dates_parse_to_month(self):
        import pandas
        from data_viz.generate_visuals import _drugcheck_months
        out = _drugcheck_months(pandas.Series(["6/25/2024", "2025-01-15"]))
        assert list(out) == ["2024-06", "2025-01"]

    def test_implausible_dates_dropped(self):
        # format='mixed' happily parses a bare year or a fat-fingered year to a real date;
        # the sanity window turns those into NaN instead of charting them.
        import pandas
        from data_viz.generate_visuals import _drugcheck_months
        out = _drugcheck_months(pandas.Series(["1024", "6/25/2924", "6/25/2024"]))
        assert out.isna().tolist() == [True, True, False]

    def test_unparseable_dates_coerce_to_nan(self):
        import pandas
        from data_viz.generate_visuals import _drugcheck_months
        out = _drugcheck_months(pandas.Series(["not a date", None]))
        assert out.isna().all()


# ---- BC Coroners month / quarter grain helpers ----
class TestCoronersMonthKey:
    @pytest.mark.parametrize("raw,expected", [
        ("2025 Apr", "2025-04"),
        ("2025\xa0Apr", "2025-04"),
        (" 2026\xa0Jan\xa0", "2026-01"),
        ("2025 Dec", "2025-12"),
        ("2025Apr", "2025-04"),          # nbsp stripped upstream leaves no space
        ("2025 April", "2025-04"),
        ("2025 Sept", "2025-09"),
        ("2025 apr", "2025-04"),
        ("2025-04", "2025-04"),  # idempotent
    ])
    def test_normalises(self, raw, expected):
        assert _coroners_month_key(raw) == expected

    @pytest.mark.parametrize("raw", ["2025", "Fentanyl detected", "2023 Number", "2023 Marginal", "2023 Decreased", "2025 Mayhem", "", "2025-13", "2025-Q2", None])
    def test_rejects_non_months(self, raw):
        with pytest.raises(ValueError):
            _coroners_month_key(raw)


class TestQuarterOf:
    @pytest.mark.parametrize("month,quarter", [
        ("2025-01", "2025-Q1"), ("2025-03", "2025-Q1"), ("2025-04", "2025-Q2"),
        ("2025-09", "2025-Q3"), ("2025-12", "2025-Q4"),
    ])
    def test_quarter_of(self, month, quarter):
        assert _quarter_of(month) == quarter


def _months(start_year, start_month, values):
    out, y, m = {}, start_year, start_month
    for v in values:
        out[f"{y}-{m:02d}"] = v
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


class TestSumCompleteQuarters:
    def test_thirteen_months_apr_to_apr_is_exactly_four_quarters(self):
        # The workbook's last-13-months window: Apr 2025 .. Apr 2026. The trailing Apr is a partial Q2.
        series = _months(2025, 4, range(1, 14))
        assert _sum_complete_quarters(series) == {
            "2025-Q2": 1 + 2 + 3, "2025-Q3": 4 + 5 + 6, "2025-Q4": 7 + 8 + 9, "2026-Q1": 10 + 11 + 12,
        }

    def test_none_month_drops_its_quarter(self):
        series = _months(2025, 1, [1, None, 3, 4, 5, 6])
        assert _sum_complete_quarters(series) == {"2025-Q2": 15}

    def test_missing_month_is_a_gap_not_a_partial_sum(self):
        series = _months(2025, 1, [1, 2, 3, 4, 5, 6])
        del series["2025-05"]
        assert _sum_complete_quarters(series) == {"2025-Q1": 6}

    def test_zeros_sum_to_zero(self):
        assert _sum_complete_quarters(_months(2025, 1, [0, 0, 0])) == {"2025-Q1": 0}

    def test_empty(self):
        assert _sum_complete_quarters({}) == {}


def _sheet(title, header, rows):
    """A sheet as the workbook reads at header=0: title column, junk index, label column, periods."""
    cols = [title, "Unnamed: 1"] + [f"Unnamed: {i}" for i in range(2, 2 + len(header))]
    body = [[None, None] + header, [None, None] + [None] * len(header)]
    body += [[None, label] + values for label, values in rows]
    return pandas.DataFrame(body, columns=cols[:2 + len(header)])


class TestCoronersFramesFromSheets:
    def test_year_and_month_grains_tagged_and_months_normalised(self):
        sheets = {
            "Table 1": _sheet("Deaths by HA", ["2024", "2025"], [("Fraser", [10, 20]), ("Island", [1, 2])]),
            "Table 4": _sheet("Deaths by HA", ["2025\xa0Apr", "2025 May"], [("Fraser", [3, 4])]),
        }
        frames = _coroners_frames_from_sheets(sheets)["Deaths by HA"]
        assert [f["grain"] for f in frames] == ["year", "month"]
        assert frames[0]["periods"] == ["2024", "2025"]
        assert frames[0]["rows"] == {"Fraser": [10, 20], "Island": [1, 2]}
        assert frames[1]["periods"] == ["2025-04", "2025-05"]
        assert frames[1]["rows"] == {"Fraser": [3, 4]}

    @pytest.mark.parametrize("bad_header", ["Total", "nan"])
    def test_partial_month_header_fails_loudly_naming_the_sheet(self, bad_header):
        # First header is a month but a later one drifts: a strict rebuild must not publish partial
        # data, and the error must be traceable to the sheet.
        sheets = {"Table 4": _sheet("Deaths by Sex", ["2025 Apr", "2025 May", bad_header], [("Fraser", [1, 2, 3])])}
        with pytest.raises(ValueError, match="Deaths by Sex") as excinfo:
            _coroners_frames_from_sheets(sheets)
        assert repr(bad_header) in str(excinfo.value)

    def test_category_header_resembling_a_month_prefix_is_other(self):
        sheets = {"T": _sheet("Outcome", ["2023 Marginal", "2023 Decreased"], [("Fraser", [1, 2])])}
        (frame,) = _coroners_frames_from_sheets(sheets)["Outcome"]
        assert frame["grain"] == "other"

    def test_non_period_sheet_is_not_tagged_month(self):
        sheets = {"T": _sheet("Route of use", ["Injection", "Oral"], [("2025", [1, 2])])}
        (frame,) = _coroners_frames_from_sheets(sheets)["Route of use"]
        assert frame["grain"] == "other"
        assert frame["periods"] == ["Injection", "Oral"]

    def test_short_or_untitled_sheets_skipped(self):
        short = pandas.DataFrame([[None, None, "2024"]], columns=["Title", "Unnamed: 1", "Unnamed: 2"])
        untitled = pandas.DataFrame([[None] * 3] * 3, columns=["Unnamed: 0", "Unnamed: 1", "Unnamed: 2"])
        assert _coroners_frames_from_sheets({"a": short, "b": untitled}) == {}

    @staticmethod
    def _read(sheets, title, grain):
        from data_viz.generate_visuals import _coroners_frame
        return _coroners_frame({"frames": _coroners_frames_from_sheets(sheets)}, title, grain)

    def test_blank_in_a_reported_column_is_a_zero(self):
        # The real monthly age table: 2025-09's 0-18 cell is blank and the other bands sum to Total.
        sheets = {"T": _sheet("Age", ["2025 Aug", "2025 Sep"],
                              [("0-18", [1, "\xa0"]), ("19-29", [16, 26]), ("80+", [None, float("nan")]),
                               ("Total", [17, 26])])}
        frame = self._read(sheets, "Age", "month")
        assert frame["rows"] == {"0-18": [1, 0], "19-29": [16, 26], "80+": [0, 0], "Total": [17, 26]}

    def test_reader_keeps_cells_raw(self):
        # The fill happens on lookup, so a table no cleaner reads is never zero-filled.
        sheets = {"T": _sheet("Age", ["2025 Aug"], [("0-18", ["\xa0"]), ("19-29", [16])])}
        (frame,) = _coroners_frames_from_sheets(sheets)["Age"]
        assert frame["rows"]["0-18"] == ["\xa0"]

    def test_unreported_column_stays_blank(self):
        sheets = {"T": _sheet("Deaths by HA", ["2024", "2025"], [("Fraser", [10, None]), ("Island", [1, "\xa0"])])}
        frame = self._read(sheets, "Deaths by HA", "year")
        assert pandas.isna(frame["rows"]["Fraser"][1]) and frame["rows"]["Island"][1] == "\xa0"

    def test_non_numeric_text_is_not_zeroed(self):
        sheets = {"T": _sheet("Deaths by HA", ["2024"], [("Fraser", [10]), ("Island", ["n/a"])])}
        assert self._read(sheets, "Deaths by HA", "year")["rows"]["Island"] == ["n/a"]

    def test_month_history_before_the_live_window_is_not_zero_filled(self):
        # A history-merged workbook: 15 months, a row with no history before the 13-month window.
        months = [f"2025 {m}" for m in ("Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                        "Dec")] + [f"2026 {m}" for m in ("Jan", "Feb", "Mar", "Apr")]
        sheets = {"T": _sheet("Age", months, [("19-29", list(range(1, 16))), ("80+", [None] * 15)])}
        rows = self._read(sheets, "Age", "month")["rows"]["80+"]
        assert all(pandas.isna(v) for v in rows[:2]) and rows[2:] == [0] * 13

    def test_first_header_drift_is_tagged_other(self):
        # Not a parse error here -- the cleaner refuses the missing month table instead
        # (TestCoronersCleanerMonthQuarter.test_month_header_drift_fails_the_build).
        sheets = {"T": _sheet("Deaths by HA", ["Apr 2025", "May 2025"], [("Fraser", [1, 2])])}
        (frame,) = _coroners_frames_from_sheets(sheets)["Deaths by HA"]
        assert frame["grain"] == "other"

    def test_coroners_frame_lookup_still_works(self):
        from data_viz.generate_visuals import _coroners_frame
        sheets = {"Table 4": _sheet("T", ["2025 Apr"], [("Fraser", [3])]),
                  "Table 1": _sheet("T", ["2025"], [("Fraser", [9])])}
        workbook = {"frames": _coroners_frames_from_sheets(sheets)}
        assert _coroners_frame(workbook, "T")["periods"] == ["2025"]
        assert _coroners_frame(workbook, "T", "month")["periods"] == ["2025-04"]
        assert _coroners_frame(workbook, "missing") is None


class TestCoronersMonthSeries:
    FRAME = {"grain": "month", "periods": ["2025-04", "2025-05", "2025-06"],
             "rows": {"Fraser": [3, "\xa0", "5"], "Island": [0, 0, 0]}}

    def test_cleans_cells_and_keeps_gaps_as_none(self):
        assert _coroners_month_series(self.FRAME, "Fraser") == {
            "2025-04": 3, "2025-05": None, "2025-06": 5.0}

    def test_zero_is_reported(self):
        assert _coroners_month_series(self.FRAME, "Island") == {
            "2025-04": 0, "2025-05": 0, "2025-06": 0}

    def test_missing_frame_or_label_is_empty(self):
        assert _coroners_month_series(None, "Fraser") == {}
        assert _coroners_month_series(self.FRAME, "Northern") == {}


class TestEmitMonthAndQuarter:
    class _Stub:
        def __init__(self):
            self.calls = []

        def fact(self, geo, time_frame, value, **kw):
            self.calls.append((geo, time_frame, value, kw))

    def test_months_then_complete_quarters_with_grain_tags(self):
        stub = self._Stub()
        _emit_month_and_quarter(stub, "Fraser", _months(2025, 4, [1, 2, 3, 4, None, 6, 7]), dimension2="Male")
        grains = [(c[1], c[3]["time_frame_type"]) for c in stub.calls]
        assert grains == [
            ("2025-04", "month"), ("2025-05", "month"), ("2025-06", "month"), ("2025-07", "month"),
            ("2025-09", "month"), ("2025-10", "month"),   # 2025-08 is None -> no fact, never a 0
            ("2025-Q2", "quarter"),                       # Q3 has a gap, Q4 only has 1 of 3 months
        ]
        assert stub.calls[-1][2] == 6
        assert all(c[0] == "Fraser" and c[3]["dimension2"] == "Male" and c[3]["data_type"] == "counts"
                   for c in stub.calls)

    def test_data_type_passed_through(self):
        stub = self._Stub()
        _emit_month_and_quarter(stub, "BC", _months(2025, 1, [1, 2, 3]), data_type="counts")
        assert [c[3]["data_type"] for c in stub.calls] == ["counts"] * 4
        assert stub.calls[-1][1:3] == ("2025-Q1", 6)

    def test_quarter_rates_are_rounded_against_float_noise(self):
        stub = self._Stub()
        _emit_month_and_quarter(stub, "BC", _months(2025, 1, [0.1, 0.2, 0.3]), data_type="rates")
        assert [c[2] for c in stub.calls[:3]] == [0.1, 0.2, 0.3]   # months are emitted untouched
        assert stub.calls[-1][1] == "2025-Q1"
        assert stub.calls[-1][2] == 0.6   # raw sum is 0.6000000000000001


class TestCoronersCleanerMonthQuarter:
    """v1_coroners_export_clean driven by a stub writer over a tiny synthetic workbook: the heatmap and
    age visuals gain month + complete-quarter facts; the yearly facts are unchanged."""

    HEAT = "Unregulated Drug Deaths by Health Authority of Injury"
    HEAT_RATES = "Unregulated Drug Death Rates per 100,000 by Health Authority of Injury"
    AGE = "Unregulated Drug Deaths by Age Group"
    AGE_RATES = "Age-Specific Unregulated Drug Death Rates per 100,000"
    MONTHS = ["2025-04", "2025-05", "2025-06", "2025-07", "2025-08", "2025-09"]   # Q2 whole, Q3 has a gap

    class _Visual:
        def __init__(self):
            self.facts = []        # (geo, time_frame, value, time_frame_type, data_type, dimension2)
            self.additionals = []  # (geo, time_frame, label, value, time_frame_type)
            self.source = None

        def use_source(self, source):
            self.source = source

        def fact(self, geo, time_frame, value, *, data_type="counts", dimension=None, dimension2=None,
                 time_frame_type=None):
            self.facts.append((geo, time_frame, value, time_frame_type or "year", data_type, dimension2))

        def additional(self, geo, time_frame, label, value, *, time_frame_type=None):
            self.additionals.append((geo, time_frame, label, value, time_frame_type or "year"))

    class _Writer:
        def __init__(self, visuals):
            self.visuals = visuals

        def visual(self, province, visual_id):
            return self.visuals.get(visual_id)

    @classmethod
    def _workbook(cls):
        def frame(grain, periods, rows):
            return {"grain": grain, "periods": periods, "rows": rows}
        return {
            "date_updated": "May 29, 2026", "data_until": "April 01, 2026",
            "frames": {
                cls.HEAT: [
                    frame("year", ["2024"], {"Fraser": [10], "British Columbia": [40]}),
                    # 2025-08 is wholly unreported (a true gap, unlike a blank beside reported cells)
                    frame("month", cls.MONTHS, {"Fraser": [1, 2, 3, 4, None, 6],
                                                "British Columbia": [5, 5, 5, 6, None, 6]}),
                ],
                cls.HEAT_RATES: [
                    frame("year", ["2024"], {"Fraser": [33.3], "British Columbia": [47.0]}),
                    # Fraser's blank 2025-05 sits beside a reported BC cell -> a genuine 0.0 rate
                    frame("month", cls.MONTHS, {"Fraser": [0.1, None, 0.3, 0.4, None, 0.6],
                                                "British Columbia": [0.2, 0.2, 0.2, 0.25, None, 0.25]}),
                ],
                cls.AGE: [
                    frame("year", ["2024"], {"20-29": [7], "Not available": [1], "Total": [8]}),
                    frame("month", cls.MONTHS, {"20-29": [1, 1, 1, 2, 2, 2], "Not available": [0, 0, 1, 0, 0, 0],
                                                "Total": [1, 1, 2, 2, 2, None]}),
                ],
                cls.AGE_RATES: [
                    frame("year", ["2024"], {"20-29": [30.5], "Not available": [0]}),
                    frame("month", cls.MONTHS, {"20-29": [0.5, 0.25, 0.25, 1, 1, 1],
                                                "Not available": [0, 0, 0, 0, 0, 0]}),
                ],
            },
        }

    @pytest.fixture
    def run(self, monkeypatch):
        import data_viz.generate_visuals as gv
        monkeypatch.setattr(gv, "_read_coroners_workbook", self._workbook)
        visuals = {"drug_death_heatmap": self._Visual(), "drug_toxicity_deaths_by_age": self._Visual()}
        gv.v1_coroners_export_clean(self._Writer(visuals), "british-columbia")
        return visuals

    @staticmethod
    def _grain(facts, grain):
        return [f for f in facts if f[3] == grain]

    def test_heatmap_months_quarters_and_unchanged_year(self, run):
        facts = [f for f in run["drug_death_heatmap"].facts if f[4] == "counts"]
        assert self._grain(facts, "year") == [
            ("Fraser", "2024", 10, "year", "counts", None),
            ("British Columbia", "2024", 40, "year", "counts", None)]
        fraser_months = [(f[1], f[2]) for f in self._grain(facts, "month") if f[0] == "Fraser"]
        # 2025-08 is unreported in every row -> no fact (never a 0)
        assert fraser_months == [("2025-04", 1), ("2025-05", 2), ("2025-06", 3), ("2025-07", 4),
                                 ("2025-09", 6)]
        quarters = {(f[0], f[1]): f[2] for f in self._grain(facts, "quarter")}
        assert quarters == {("Fraser", "2025-Q2"): 6, ("British Columbia", "2025-Q2"): 15}   # Q3 has a gap

    def test_heatmap_rates_at_every_grain(self, run):
        rates = [f for f in run["drug_death_heatmap"].facts if f[4] == "rates"]
        assert self._grain(rates, "year") == [
            ("Fraser", "2024", 33.3, "year", "rates", None),
            ("British Columbia", "2024", 47.0, "year", "rates", None)]
        fraser_months = [(f[1], f[2]) for f in self._grain(rates, "month") if f[0] == "Fraser"]
        assert fraser_months == [("2025-04", 0.1), ("2025-05", 0), ("2025-06", 0.3), ("2025-07", 0.4),
                                 ("2025-09", 0.6)]
        # Quarter rate = sum of its per-month rates (rounded); Q3 has the unreported 2025-08 -> no fact.
        quarters = {(f[0], f[1]): f[2] for f in self._grain(rates, "quarter")}
        assert quarters == {("Fraser", "2025-Q2"): 0.4, ("British Columbia", "2025-Q2"): 0.6}

    def test_age_counts_months_quarters_and_relabel(self, run):
        v = run["drug_toxicity_deaths_by_age"]
        counts = [f for f in v.facts if f[4] == "counts"]
        assert [(f[1], f[2]) for f in self._grain(counts, "month") if f[5] == "20-29"] == [
            ("2025-04", 1), ("2025-05", 1), ("2025-06", 1), ("2025-07", 2), ("2025-08", 2), ("2025-09", 2)]
        quarters = {(f[1], f[5]): f[2] for f in self._grain(counts, "quarter")}
        assert quarters == {("2025-Q2", "20-29"): 3, ("2025-Q3", "20-29"): 6,
                            ("2025-Q2", "Age Unavailable"): 1, ("2025-Q3", "Age Unavailable"): 0}
        assert not any(f[5] in ("Not available", "Total") for f in v.facts)
        assert self._grain(counts, "year")[0] == ("British Columbia", "2024", 7, "year", "counts", "20-29")

    def test_age_total_row_becomes_additional_at_both_grains(self, run):
        v = run["drug_toxicity_deaths_by_age"]
        assert v.additionals == [
            ("British Columbia", "2024", "Total Deaths", 8, "year"),
            ("British Columbia", "2025-04", "Total Deaths", 1, "month"),
            ("British Columbia", "2025-05", "Total Deaths", 1, "month"),
            ("British Columbia", "2025-06", "Total Deaths", 2, "month"),
            ("British Columbia", "2025-07", "Total Deaths", 2, "month"),
            ("British Columbia", "2025-08", "Total Deaths", 2, "month"),
            # Total's 2025-09 is blank beside reported age rows -> a 0, so Q3 is complete
            ("British Columbia", "2025-09", "Total Deaths", 0, "month"),
            ("British Columbia", "2025-Q2", "Total Deaths", 4, "quarter"),
            ("British Columbia", "2025-Q3", "Total Deaths", 4, "quarter"),
        ]

    def test_age_rates_pass_through_monthly_and_sum_per_quarter(self, run):
        rates = [f for f in run["drug_toxicity_deaths_by_age"].facts if f[4] == "rates"]
        assert [(f[1], f[2]) for f in self._grain(rates, "month") if f[5] == "20-29"] == [
            ("2025-04", 0.5), ("2025-05", 0.25), ("2025-06", 0.25), ("2025-07", 1), ("2025-08", 1),
            ("2025-09", 1)]
        quarters = {(f[1], f[5]): f[2] for f in self._grain(rates, "quarter")}
        assert quarters[("2025-Q2", "20-29")] == 1.0      # 0.5 + 0.25 + 0.25
        assert quarters[("2025-Q3", "20-29")] == 3
        assert ("2025-Q2", "Age Unavailable") in quarters
        assert self._grain(rates, "year")[0][5:] == ("20-29",) and self._grain(rates, "year")[0][2] == 30.5


    @pytest.mark.parametrize("title,grain", [
        (HEAT, "year"), (HEAT, "month"), (HEAT_RATES, "year"), (HEAT_RATES, "month"),
        (AGE, "year"), (AGE, "month"),
        (AGE_RATES, "year"), (AGE_RATES, "month"),
    ])
    def test_missing_required_table_fails_the_build(self, monkeypatch, title, grain):
        import data_viz.generate_visuals as gv
        workbook = self._workbook()
        workbook["frames"][title] = [f for f in workbook["frames"][title] if f["grain"] != grain]
        monkeypatch.setattr(gv, "_read_coroners_workbook", lambda: workbook)
        visuals = {"drug_death_heatmap": self._Visual(), "drug_toxicity_deaths_by_age": self._Visual()}
        with pytest.raises(ValueError, match=f"no {grain} table titled {title!r}"):
            gv.v1_coroners_export_clean(self._Writer(visuals), "british-columbia")

    @classmethod
    def _sheets(cls, month_header):
        """The eight required tables as the workbook reads them, monthly headers built by month_header."""
        months = [month_header(m) for m in ("Apr", "May", "Jun")]
        return {
            "t1": _sheet(cls.HEAT, ["2024"], [("Fraser", [10]), ("British Columbia", [40])]),
            "t4": _sheet(cls.HEAT, months, [("Fraser", [1, 2, 3]), ("British Columbia", [5, 5, 5])]),
            "t2": _sheet(cls.HEAT_RATES, ["2024"], [("Fraser", [33.3]), ("British Columbia", [47.0])]),
            "t3": _sheet(cls.HEAT_RATES, months, [("Fraser", [0.1, 0.2, 0.3]),
                                                  ("British Columbia", [0.2, 0.2, 0.2])]),
            "t5": _sheet(cls.AGE, ["2024"], [("20-29", [7]), ("80+", [1]), ("Total", [8])]),
            "t6": _sheet(cls.AGE, months, [("20-29", [3, 4, 5]), ("80+", ["\xa0", 1, "\xa0"]),
                                           ("Total", [3, 5, 5])]),
            "t7": _sheet(cls.AGE_RATES, ["2024"], [("20-29", [30.5]), ("80+", [1.0])]),
            "t8": _sheet(cls.AGE_RATES, months, [("20-29", [0.5, 0.5, 0.5]), ("80+", ["\xa0", 0.4, "\xa0"])]),
        }

    def _run_sheets(self, monkeypatch, sheets):
        import data_viz.generate_visuals as gv
        workbook = {"date_updated": "x", "data_until": "y", "frames": _coroners_frames_from_sheets(sheets)}
        monkeypatch.setattr(gv, "_read_coroners_workbook", lambda: workbook)
        visuals = {"drug_death_heatmap": self._Visual(), "drug_toxicity_deaths_by_age": self._Visual()}
        gv.v1_coroners_export_clean(self._Writer(visuals), "british-columbia")
        return visuals

    def test_month_header_drift_fails_the_build(self, monkeypatch):
        # "Apr 2025" instead of "2025 Apr": the table reads as 'other', and the build refuses to
        # publish the heatmap/age visuals without their monthly grain.
        with pytest.raises(ValueError, match="no month table"):
            self._run_sheets(monkeypatch, self._sheets(lambda m: f"{m} 2025"))

    def test_blank_age_cells_are_zeros_so_quarters_survive(self, monkeypatch):
        # 80+ is blank in two of the three months (a 0 the dashboard leaves empty): its quarter must
        # still be emitted, and the bands must add up to the quarterly Total.
        v = self._run_sheets(monkeypatch, self._sheets(lambda m: f"2025 {m}"))["drug_toxicity_deaths_by_age"]
        quarters = {(f[5], f[4]): f[2] for f in self._grain(v.facts, "quarter")}
        assert quarters[("80+", "counts")] == 1 and quarters[("20-29", "counts")] == 12
        assert quarters[("80+", "rates")] == 0.4
        assert [a for a in v.additionals if a[4] == "quarter"] == [
            ("British Columbia", "2025-Q2", "Total Deaths", 13, "quarter")]
        assert quarters[("80+", "counts")] + quarters[("20-29", "counts")] == 13
        months_80 = [(f[1], f[2]) for f in self._grain(v.facts, "month") if f[5] == "80+" and f[4] == "counts"]
        assert months_80 == [("2025-04", 0), ("2025-05", 1), ("2025-06", 0)]


class TestBccsuPeriodKeys:
    DATES = pandas.Series(["2024-12-31", "2025-01-01", "2025-04-15", "not a date", "2025-09-30"])

    def test_year_quarter_month_keys(self):
        assert _period_keys(self.DATES, "year").tolist()[:3] == ["2024", "2025", "2025"]
        quarters = _period_keys(self.DATES, "quarter")
        assert quarters.tolist()[:3] == ["2024-Q4", "2025-Q1", "2025-Q2"]   # Dec -> Q4, Jan -> Q1
        assert quarters.iloc[4] == "2025-Q3"                                 # Sep is the last month of Q3
        assert _period_keys(self.DATES, "month").tolist()[:3] == ["2024-12", "2025-01", "2025-04"]

    def test_unparseable_date_is_missing(self):
        for grain in ("year", "quarter", "month"):
            assert pandas.isna(_period_keys(self.DATES, grain).iloc[3])

    def test_unknown_grain_raises(self):
        with pytest.raises(ValueError):
            _period_keys(self.DATES, "week")


class TestBccsuBuckets:
    DF = pandas.DataFrame({
        "Visit Date": ["2025-02-10", "2024-12-31", "2025-01-05", "bad", "2025-05-01"],
        "Category": ["Opioid", "Opioid", "Stimulant", "Opioid", "Opioid"],
    })

    def test_buckets_ordered_and_totals_preserved(self):
        for grain, expected in (("year", ["2024", "2025"]),
                                ("quarter", ["2024-Q4", "2025-Q1", "2025-Q2"]),
                                ("month", ["2024-12", "2025-01", "2025-02", "2025-05"])):
            buckets = _bccsu_buckets(self.DF, grain)
            assert list(buckets) == expected
            assert sum(len(b) for b in buckets.values()) == 4     # the unparseable row is dropped

    def test_bucket_contents(self):
        buckets = _bccsu_buckets(self.DF, "quarter")
        assert buckets["2025-Q1"]["Category"].tolist() == ["Opioid", "Stimulant"]


class TestBccsuCleanerGrains:
    """v1_BCCSU_export_clean driven by a stub writer over a tiny synthetic visit frame."""

    VISUALS = ("drug_supply_by_year", "fent_benz_by_year", "opioid_types_by_year")

    @pytest.fixture
    def run(self, monkeypatch):
        import data_viz.generate_visuals as gv
        frame = pandas.DataFrame({
            "Visit Date": ["2024-12-20", "2025-01-10", "2025-01-20", "2025-02-03", "2025-04-02", "garbage"],
            "Category": ["Opioid", "Opioid", "Stimulant", "Opioid", "Stimulant", "Opioid"],
            "Fentanyl Strip": ["Pos", "Pos", "Neg", "Neg", "Pos", "Pos"],
            "Benzo Strip": ["Neg", "Pos", "Neg", "Neg", "Neg", "Neg"],
            "Medetomidine Strip": ["Neg", "Neg", "Neg", "Pos", "Neg", "Neg"],
            "Spectrometer": ["Fentanyl; Heroin", "Fentanyl", None, "Morphine", None, "Fentanyl"],
        })
        monkeypatch.setattr(gv, "pull_data", lambda names: {
            "bcDrugSense": {"dataframe": frame, "date_updated": "x", "data_until": "y"}})
        make = TestCoronersCleanerMonthQuarter._Visual
        visuals = {name: make() for name in self.VISUALS}
        gv.v1_BCCSU_export_clean(TestCoronersCleanerMonthQuarter._Writer(visuals), "british-columbia")
        return visuals

    @staticmethod
    def _by(facts, grain, period):
        return [f for f in facts if f[3] == grain and f[1] == period]

    def test_all_three_grains_emitted_per_visual(self, run):
        for name in self.VISUALS:
            grains = {f[3] for f in run[name].facts}
            assert grains == {"year", "quarter", "month"}, name

    def test_drug_supply_counts_and_rates_per_period(self, run):
        facts = run["drug_supply_by_year"].facts
        year = {(f[4], f[5]): f[2] for f in self._by(facts, "year", "2025")}
        assert year == {("counts", "Opioid"): 2, ("rates", "Opioid"): 50.0,
                        ("counts", "Stimulant"): 2, ("rates", "Stimulant"): 50.0}
        quarter = {(f[4], f[5]): f[2] for f in self._by(facts, "quarter", "2025-Q1")}
        assert quarter[("counts", "Opioid")] == 2 and quarter[("counts", "Stimulant")] == 1
        assert quarter[("rates", "Stimulant")] == 33.33
        month = {(f[4], f[5]): f[2] for f in self._by(facts, "month", "2025-04")}
        assert month[("counts", "Opioid")] == 0 and month[("rates", "Stimulant")] == 100.0

    def test_drug_supply_rates_sum_to_100_per_grain_period(self, run):
        facts = run["drug_supply_by_year"].facts
        periods = {(f[3], f[1]) for f in facts}
        assert len(periods) == 2 + 3 + 4      # 2 years, 3 quarters, 4 months
        for grain, period in periods:
            total = sum(f[2] for f in self._by(facts, grain, period) if f[4] == "rates")
            assert total == pytest.approx(100, abs=0.02), (grain, period)

    def test_strips_use_period_total_as_denominator(self, run):
        facts = run["fent_benz_by_year"].facts
        q1 = {(f[4], f[5]): f[2] for f in self._by(facts, "quarter", "2025-Q1")}
        assert q1[("counts", "Fentanyl")] == 1 and q1[("rates", "Fentanyl")] == 33.33
        assert q1[("counts", "Benzodiazepines")] == 1 and q1[("counts", "Medetomidine")] == 1

    def test_opioid_types_denominator_is_opioid_samples_of_the_period(self, run):
        v = run["opioid_types_by_year"]
        jan = {(f[4], f[5]): f[2] for f in self._by(v.facts, "month", "2025-01")}
        assert jan[("counts", "Fentanyl")] == 1 and jan[("rates", "Fentanyl")] == 100.0
        year = {(f[4], f[5]): f[2] for f in self._by(v.facts, "year", "2025")}
        assert year[("counts", "Fentanyl")] == 1 and year[("rates", "Fentanyl")] == 50.0
        # a period with no opioid samples: zero counts and rates, no divide-by-zero
        apr = {(f[4], f[5]): f[2] for f in self._by(v.facts, "month", "2025-04")}
        assert apr[("rates", "Fentanyl")] == 0

    def test_additional_totals_at_every_grain(self, run):
        adds = run["opioid_types_by_year"].additionals
        assert ("British Columbia", "2025", "Total Opioid Samples", 2, "year") in adds
        assert ("British Columbia", "2025-Q1", "Total Samples", 3, "quarter") in adds
        assert ("British Columbia", "2025-04", "Total Samples", 1, "month") in adds
        assert ("British Columbia", "2024", "Total Samples", 1, "year") in adds
        drug_adds = run["drug_supply_by_year"].additionals
        assert ("British Columbia", "2025-02", "Total Samples", 1, "month") in drug_adds


class TestNsHealthZoneHeatmap:
    """v1_ns_rates_fatalities_export_clean's heatmap carries each zone's annual count AND the source's
    published rate per 100,000 (the province-wide row and per-drug / per-sex rows stay out of it)."""

    _Visual = TestCoronersCleanerMonthQuarter._Visual
    _Writer = TestCoronersCleanerMonthQuarter._Writer

    @staticmethod
    def _row(zone, year, frequency, rate, drug="Total - all substances", quarter="All", sex="Total"):
        return {"year": year, "health_zone_of_residence": zone, "quarter": quarter, "sex": sex,
                "drug_type": drug, "manner_of_death": "All manners", "frequency": frequency,
                "rate_per_100_000_population_annualized_for_quarterly_data": rate}

    @pytest.fixture
    def heatmap(self, monkeypatch):
        import data_viz.generate_visuals as gv
        frame = pandas.DataFrame([
            self._row("Central", 2025, 42, 7.8),
            self._row("Eastern", 2025, 24, 13.5),
            self._row("Northern", 2025, 6, None),                  # rate not reported -> no rates fact
            self._row("Nova Scotia", 2025, 90, 8.6),               # province total: not a map zone
            self._row("Western", 2025, 11, 5.1, drug="Cocaine"),   # one drug, not the all-substance total
            self._row("Western", 2025, 3, 2.0, sex="Male"),        # a sex stratum, not the total
        ])
        monkeypatch.setattr(gv, "pull_data", lambda names: {"nsRatesFatalities": {
            "dataframe": frame, "date_updated": "x", "data_until": "y"}})
        visuals = {"deaths_by_health_zone": self._Visual()}
        gv.v1_ns_rates_fatalities_export_clean(self._Writer(visuals), "nova-scotia")
        return visuals["deaths_by_health_zone"].facts

    def test_counts_per_zone(self, heatmap):
        assert sorted((f[0], f[2]) for f in heatmap if f[4] == "counts") == [
            ("Central", 42), ("Eastern", 24), ("Northern", 6)]

    def test_rates_per_zone(self, heatmap):
        assert sorted((f[0], f[1], f[2]) for f in heatmap if f[4] == "rates") == [
            ("Central", "2025", 7.8), ("Eastern", "2025", 13.5)]


# ---- Drug-checking "What's in the Sample?" emitter ----

class _FactRecorder:
    """Stand-in VisualWriter: records fact()/options() calls as plain tuples."""
    def __init__(self):
        self.facts = []
        self.opts = {}

    def fact(self, geo, time_frame, value, *, data_type="counts", dimension=None, dimension2=None,
             time_frame_type=None):
        self.facts.append((geo, time_frame, value, dimension, dimension2, time_frame_type))

    def options(self, opts):
        self.opts.update(opts)


class TestEmitDrugcheckFoundSubstances:
    def _frame(self):
        from data_viz.drugcheck_substances import STRIP_COLS
        base = {col: "Not done" for col in STRIP_COLS}
        for i in range(1, 6):
            base[f"FTIR ({i})"] = None
            base[f"FTIR ({i}) Drug Category"] = None

        def row(prov, site, expected, month, **over):
            r = dict(base, **{"Province": prov, "Site/Organization": site,
                              "Expected Drug (1)": expected, "_month": month})
            r.update(over)
            return r
        return pandas.DataFrame([
            # two spellings of erythritol + caffeine, fentanyl strip, medetomidine strip
            row("Alberta", "QTHC", "Fentanyl", "2026-01", **{
                "FTIR (1)": "Caffeine", "FTIR (1) Drug Category": "Other drug",
                "FTIR (2)": "Erythritol", "FTIR (3)": "Meso-Erythitol",
                "Fentanyl test strip": "Positive", "Medetomidine test strip": "Positive"}),
            row("Alberta", "QTHC", "Fentanyl", "2026-02", **{
                "FTIR (1)": "Parafluorofentanyl", "FTIR (1) Drug Category": "Opioids",
                "Fentanyl test strip": "Positive"}),
            row("Quebec", "Oasis", "Cocaïne", "2026-01", **{"FTIR (1)": "Cocaine HCL"}),     # canon -> Cocaine
            row("Alberta", "QTHC", "Unknown substance", "2026-01", **{"FTIR (1)": "Caffeine"}),  # canon -> Unknown
            row("Alberta", "QTHC", None, "2026-01", **{"FTIR (1)": "Caffeine"}),             # no expected drug: dropped
            row("Alberta", "QTHC", "Ketamine", None, **{"FTIR (1)": "Ketamine"}),            # unparseable date: dropped
        ])

    def _emit(self):
        from data_viz.generate_visuals import _emit_drugcheck_found_substances
        v = _FactRecorder()
        _emit_drugcheck_found_substances(v, self._frame())
        return v

    def test_totals_per_geo_period_expected_at_both_grains(self):
        facts = set(self._emit().facts)
        assert ("Alberta", "2026-01", 1, "Fentanyl", "__total__", "month") in facts
        assert ("Alberta", "2026-02", 1, "Fentanyl", "__total__", "month") in facts
        assert ("Alberta", "2026-Q1", 2, "Fentanyl", "__total__", "quarter") in facts
        assert ("Quebec", "2026-01", 1, "Cocaine", "__total__", "month") in facts
        assert ("Alberta", "2026-01", 1, "Unknown", "__total__", "month") in facts
        assert not any(f[3] is None or f[3] == "Unknown substance" or f[3] == "Ketamine" for f in facts)

    def test_group_any_counts_a_sample_once(self):
        facts = set(self._emit().facts)
        # one sample, two cutting agents (and two spellings of one of them) -> any = 1
        assert ("Alberta", "2026-01", 1, "Fentanyl", "cutting_agents|__any__", "month") in facts
        assert ("Alberta", "2026-01", 1, "Fentanyl", "cutting_agents|Caffeine", "month") in facts
        assert ("Alberta", "2026-01", 1, "Fentanyl", "cutting_agents|Erythritol", "month") in facts
        # the quarter rolls both fentanyl samples up: both carried fentanyl, one also its analogue
        assert ("Alberta", "2026-Q1", 2, "Fentanyl", "fentanyl_analogues|__any__", "quarter") in facts
        assert ("Alberta", "2026-Q1", 2, "Fentanyl", "fentanyl_analogues|Fentanyl", "quarter") in facts
        assert ("Alberta", "2026-Q1", 1, "Fentanyl", "fentanyl_analogues|Para-fluorofentanyl", "quarter") in facts
        assert ("Alberta", "2026-Q1", 1, "Fentanyl", "medetomidine|__any__", "quarter") in facts

    def test_method_breakdown_keys(self):
        facts = set(self._emit().facts)
        # Jan fentanyl: strip only; Feb fentanyl: strip + FTIR para-fluorofentanyl -> the quarter has
        # 2 fentanyl samples overall, 2 by strip, 0 by FTIR; the analogue 1 by FTIR.
        assert ("Alberta", "2026-Q1", 2, "Fentanyl", "fentanyl_analogues|Fentanyl|strip", "quarter") in facts
        assert not any(f[4] == "fentanyl_analogues|Fentanyl|ftir" for f in facts)
        assert ("Alberta", "2026-Q1", 1, "Fentanyl", "fentanyl_analogues|Para-fluorofentanyl|ftir", "quarter") in facts
        assert ("Alberta", "2026-01", 1, "Fentanyl", "cutting_agents|Caffeine|ftir", "month") in facts
        assert ("Alberta", "2026-01", 1, "Fentanyl", "medetomidine|Medetomidine|strip", "month") in facts

    def test_strip_and_ftir_hits_land_in_their_groups(self):
        facts = set(self._emit().facts)
        assert ("Alberta", "2026-01", 1, "Fentanyl", "medetomidine|Medetomidine", "month") in facts
        assert ("Quebec", "2026-01", 1, "Cocaine", "cocaine|Cocaine", "month") in facts

    def test_sites_of_a_province_are_added_up_and_never_named(self):
        """Facts are keyed by province only: two sites in one province land in ONE fact, and no
        fact carries a site name (the browser must not be able to tell the sites apart)."""
        from data_viz.generate_visuals import _emit_drugcheck_found_substances
        frame = self._frame()
        other_site = frame.iloc[[0]].assign(**{"Site/Organization": "Second Site"})
        v = _FactRecorder()
        _emit_drugcheck_found_substances(v, pandas.concat([frame, other_site], ignore_index=True))
        facts = set(v.facts)
        assert ("Alberta", "2026-01", 2, "Fentanyl", "__total__", "month") in facts
        assert ("Alberta", "2026-01", 2, "Fentanyl", "cutting_agents|Caffeine", "month") in facts
        assert {f[0] for f in facts} == {"Alberta", "Quebec"}

    def test_publishes_group_order_as_an_option(self):
        from data_viz.drugcheck_substances import group_order
        assert self._emit().opts["found_groups"] == group_order()
        assert self._emit().opts["found_groups"][0] == {"key": "fentanyl_analogues", "label": "Fentanyl & analogues"}

    def test_no_sentinel_collides_with_a_real_label(self):
        from data_viz.drugcheck_substances import load_found_groups
        for group in load_found_groups()["groups"].values():
            for label in group["substances"]:
                assert "|" not in label and label != "__any__" and label != "__total__"


class TestDrugcheckFactsAreKeyedByProvince:
    """The treemap and the expected-vs-actual bar, like the found-substance lines above: a fact's
    geo is the province, the sites inside it are added up, and a site's name is in no fact."""

    def _frame(self):
        from data_viz.drugcheck_substances import FTIR_COLS, STRIP_COLS
        base = {col: "Not done" for col in STRIP_COLS}
        base.update({col: None for col in FTIR_COLS})
        base.update({"Expected Drug Category (1)": "Opioids", "Expected Drug (1)": "Fentanyl",
                     "FTIR (1)": "Fentanyl", "_month": "2026-01"})
        return pandas.DataFrame([
            dict(base, **{"Province": "Quebec", "Site/Organization": "Site A"}),
            dict(base, **{"Province": "Quebec", "Site/Organization": "Site B"}),
            dict(base, **{"Province": "Alberta", "Site/Organization": "Site C"}),
            dict(base, **{"Province": "Alberta", "Site/Organization": None}),   # no site: not counted
        ])

    def _facts(self, emitter):
        import data_viz.generate_visuals as gv
        v = _FactRecorder()
        getattr(gv, emitter)(v, self._frame())
        return v.facts

    def test_treemap(self):
        assert sorted(self._facts("_emit_drugcheck_treemap")) == [
            ("Alberta", "2026-01", 1, "Opioids", "Fentanyl", "month"),
            ("Quebec", "2026-01", 2, "Opioids", "Fentanyl", "month"),
        ]

    def test_expected_vs_actual(self):
        assert sorted(self._facts("_emit_drugcheck_expected_actual")) == [
            ("Alberta", "2026-01", 1, "Fentanyl", "expected_only", "month"),
            ("Quebec", "2026-01", 2, "Fentanyl", "expected_only", "month"),
        ]

    @pytest.mark.parametrize("emitter", ["_emit_drugcheck_treemap", "_emit_drugcheck_expected_actual",
                                         "_emit_drugcheck_found_substances"])
    def test_no_fact_names_a_site(self, emitter):
        for fact in self._facts(emitter):
            assert not any("Site" in str(part) or "||" in str(part) for part in fact), fact

    def test_the_manifest_offers_a_province_filter_and_nothing_narrower(self):
        import json
        import os

        from data_viz.visual_definitions import MANIFEST_DIR
        with open(os.path.join(MANIFEST_DIR, "drugchecking.json")) as handle:
            visuals = json.load(handle)["visuals"]
        assert len(visuals) == 3
        for entry in visuals:
            assert entry["geo_type"] == "sample_province", entry["visual_id"]
            levels = entry["visual_options"].get("geo_levels")
            assert levels in (None, ["Province"]), entry["visual_id"]
            assert "site" not in json.dumps(entry["visual_options"]).lower(), entry["visual_id"]


class TestDrugcheckWithheldSites:
    """The Friendship Centre's samples are in the workbook but in no chart (Indigenous data whose
    handling is still being discussed with its owners). Lifting this is a deliberate, reviewed
    change to _DRUGCHECK_WITHHELD_SITE_FRAGMENTS, not a refactoring accident."""

    @pytest.mark.parametrize("name", [
        "Nēwo Yōtina Friendship Centre",      # the workbook's spelling
        "Nïwo Yëtina Friendship Centre",      # an earlier guess at the accents
        "N?wo Y?tina Friendship Centre",      # the CSV export's lost accents
        "  newo yotina  FRIENDSHIP   centre ",
        "Some Other Friendship Center",
    ])
    def test_every_spelling_is_withheld(self, name):
        from data_viz.generate_visuals import _drugcheck_site_withheld
        assert _drugcheck_site_withheld(name) is True

    @pytest.mark.parametrize("name", ["QTHC", "Prairie Harm Reduction", "PACT de rue", "L'Anonyme",
                                      "Dopamine", "Oasis", "", None, float("nan")])
    def test_other_sites_are_not(self, name):
        from data_viz.generate_visuals import _drugcheck_site_withheld
        assert _drugcheck_site_withheld(name) is False

    def test_the_loader_drops_the_rows_before_any_chart_counts_them(self, monkeypatch, capsys):
        import data_viz.generate_visuals as gv
        from data_viz.drugcheck_substances import FTIR_COLS, STRIP_COLS
        row = {col: "Not done" for col in STRIP_COLS}
        row.update({col: None for col in FTIR_COLS})
        row.update({f"{col} Drug Category": None for col in FTIR_COLS})
        row.update({"Visit Date": "2026-01-15", "Expected Drug Category (1)": "Opioids",
                    "Expected Drug (1)": "Fentanyl", "Expected Drug (2)": None,
                    "Expected Drug Category (2)": None, "FTIR (1)": "Fentanyl"})
        frame = pandas.DataFrame([
            dict(row, **{"Province": "Saskatchewan", "Site/Organization": "Nēwo Yōtina Friendship Centre"}),
            dict(row, **{"Province": "Saskatchewan", "Site/Organization": "N?wo Y?tina Friendship Centre "}),
            dict(row, **{"Province": "Sask", "Site/Organization": "Prairie Harm Reduction"}),
        ])
        monkeypatch.setattr(gv, "pull_data", lambda keys: {"drugChecking": {
            "dataframe": frame, "date_updated": "x", "data_until": "y"}})
        _, loaded = gv._drugcheck_load()
        assert list(loaded["Site/Organization"]) == ["Prairie Harm Reduction"]
        assert "2 drugChecking row(s) left out" in capsys.readouterr().out
        for emitter in (gv._emit_drugcheck_treemap, gv._emit_drugcheck_expected_actual,
                        gv._emit_drugcheck_found_substances):
            v = _FactRecorder()
            emitter(v, loaded)
            totals = [f for f in v.facts if f[4] in ("Fentanyl", "expected_only", "__total__") and f[5] == "month"]
            assert [(f[0], f[2]) for f in totals] == [("Saskatchewan", 1)], emitter.__name__


class TestDrugcheckExpectedCanon:
    def test_unknown_spellings_fold_onto_one_label(self):
        from data_viz.generate_visuals import _DRUGCHECK_DRUG_CANON as canon
        assert {canon.get(v, v) for v in ["Unknown", "Unknown substance", "Substance inconnue",
                                          "substance inconnue", "Inconnu", "Inconnue",
                                          "Unknown Drug", "Unknown subtance"]} == {"Unknown"}

    def test_2026_11_spellings_fold(self):
        from data_viz.generate_visuals import _DRUGCHECK_CATEGORY_CANON as cat, _DRUGCHECK_DRUG_CANON as canon
        assert {canon.get(v, v) for v in ["Crack", "Crack (Cocaine base)", "Crack (Cocaine basée)",
                                          "Freebase cocaine", "Cocaine freebase"]} == {"Crack"}
        assert {canon.get(v, v) for v in ["Methamphetamine", "Metamphetamine", "MethAmphetamine",
                                          "Métamphetamine", "Methamphetemine"]} == {"Methamphetamine"}
        assert {cat.get(v, v) for v in ["Sedatives/Hypnotics", "Sedatives/Hypnotics/Hypnotics",
                                        "Sedatives/Hypnotics/Hypnotics/Hypnotics",
                                        "Sedatives/Hypnotics/Hypnotics/hypnotiques",
                                        "Sédatif/hypnotiques"]} == {"Sedatives/Hypnotics"}
        assert {cat.get(v, v) for v in ["Unknown drug", "Unknown Drug", "Unknown subtance"]} == {"Unknown drug"}
        assert {cat.get(v, v) for v in ["Other", "Other drug", "Other substances"]} == {"Other substances"}


class TestDrugcheckColumnRenames:
    def test_cycle5_headers_map_onto_internal_names(self):
        # The Cycle 1-5 cumulative export's spellings (verified against the real workbook header row);
        # the found-substance fallback reads the per-FTIR category columns, so those must land too.
        from data_viz.generate_visuals import DRUGCHECK_COLUMN_RENAMES as ren
        from data_viz.drugcheck_substances import FTIR_COLS, STRIP_COLS
        assert ren["Expected Drug 1"] == "Expected Drug (1)"
        assert ren["Drug Category 1"] == "Expected Drug Category (1)"
        assert [ren[f"FTIR {i}"] for i in range(1, 6)] == FTIR_COLS
        assert [ren[f"FTIR {i} Drug Category"] for i in range(1, 6)] == [f"{c} Drug Category" for c in FTIR_COLS]
        assert [ren[f"FTIR ({i}.1) drug category"] for i in range(1, 6)] == [f"{c} Drug Category" for c in FTIR_COLS]
        assert sorted(ren[c] for c in ["Fentanyl Test Strip", "Benzodiazepine Test Strip", "Nitazene Test Strip",
                                       "Xylazine Test Strip", "MDMA Test Strip", "Medetomidine Test Strip"]) == sorted(STRIP_COLS)


class TestDrugcheckSourceName:
    def test_cleaner_writes_under_the_manifests_source_name(self, monkeypatch):
        """The drug checking source is restricted through its manifest, and the restriction
        lives on the DataSources row of that NAME. The cleaner names the source in a dict
        literal of its own (there is no shared constant), so a drift between the two would
        write the facts under a second, unrestricted row."""
        import json
        import os

        import data_viz.generate_visuals as gv
        from data_viz.visual_definitions import MANIFEST_DIR

        used = []

        class _Recorder:
            def use_source(self, source):
                used.append(source)

            def retire_geos_like(self, pattern):
                pass

        class _Writer:
            def visual(self, province, visual_id):
                return _Recorder()

        monkeypatch.setattr(gv, "_drugcheck_load",
                            lambda: ({"date_updated": "x", "data_until": "y"}, None))
        for emitter in ("_emit_drugcheck_treemap", "_emit_drugcheck_expected_actual",
                        "_emit_drugcheck_found_substances"):
            monkeypatch.setattr(gv, emitter, lambda visual, frame: None)
        gv.v1_drugchecking_export_clean(_Writer(), "canada")

        with open(os.path.join(MANIFEST_DIR, "drugchecking.json")) as handle:
            manifest = json.load(handle)
        assert len(used) == len(manifest["visuals"]) == 3
        assert {source["name"] for source in used} == {manifest["data_source"]["name"]}


class TestOutputDir:
    def test_pull_data_reads_from_active_dir(self, tmp_path):
        (tmp_path / "20260101_20251231_fakeSrc.csv").write_text("a,b\n1,2\n")
        with gv.use_output_dir(str(tmp_path)):
            got = gv.pull_data(["fakeSrc"])["fakeSrc"]
        assert list(got["dataframe"].columns) == ["a", "b"]
        assert got["data_until"] == "December 31, 2025"

    def test_default_dir_restored(self, tmp_path):
        before = gv.output_dir()
        with gv.use_output_dir(str(tmp_path)):
            assert gv.output_dir() == str(tmp_path)
        assert gv.output_dir() == before

    def test_strict_export_raises_on_missing_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gv, "V1_DIRECT", {"canada": lambda w, p: gv.pull_data(["nope"])})
        monkeypatch.setattr(gv, "FactWriter", lambda *a, **k: type("W", (), {"finish": lambda s: None})())
        with gv.use_output_dir(str(tmp_path)), pytest.raises(FileNotFoundError):
            gv.export_data_to_db(only=["canada"], strict=True)

    # Merge guard: _read_coroners_workbook has its own reader (not pull_data) and must read the
    # ContextVar directory too -- a publish materializes the active BC Coroners file into a temp dir.
    # Keep `folder = output_dir()` when merging other edits to that function.
    def test_coroners_reader_uses_active_dir_when_empty(self, tmp_path):
        with gv.use_output_dir(str(tmp_path)), pytest.raises(FileNotFoundError):
            gv._read_coroners_workbook()

    def test_coroners_reader_reads_from_active_dir(self, tmp_path):
        from data_scraping.sources.bcCoronersReport import write_workbook
        frame = pandas.DataFrame([["Fraser", "1"]], columns=["HA_Name", "2026"], dtype=object)
        write_workbook(str(tmp_path / "20990101_20981201_bcCoronersReport.xlsx"),
                       [("Unregulated Drug Deaths by Health Authority of Injury", frame)])
        with gv.use_output_dir(str(tmp_path)):
            workbook = gv._read_coroners_workbook()
        assert workbook["date_updated"] == "January 01, 2099"
        assert "Unregulated Drug Deaths by Health Authority of Injury" in workbook["frames"]


class TestTargetSources:
    def test_every_v1_target_declares_sources(self):
        assert set(gv.TARGET_SOURCES) == set(gv.V1_DIRECT)

    def test_inverse(self):
        assert "ontario" in gv.targets_for_source("onODPRN")
        assert "alberta" in gv.targets_for_source("nationalHealthInfobase")
        assert gv.targets_for_source("drugChecking") == ["canada"]

    def test_union(self):
        assert gv.sources_for_targets(["ontario"]) == {
            "nationalHealthInfobase", "nationalPopulationData", "onODPRN"}


def test_drugcheck_header_normalization():
    df = pandas.DataFrame(columns=["Visit Date ", "Expected Drug 1", "FTIR 1"])
    assert list(gv.normalize_drugcheck_headers(df).columns) == ["Visit Date", "Expected Drug (1)", "FTIR (1)"]
