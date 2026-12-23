"""ingest_das end-to-end against generated workbooks: parse -> replace-by-sample-number /
replace-by-source-month semantics -> FK cascade cleanup. Workbooks are built in-test
(openpyxl) with the bilingual banner + header shapes _promote_header expects."""
from datetime import date

import pandas
import pytest

from data_viz import das_ingest
from data_viz.das_ingest import DAS_SOURCE_NAME, ingest_das, ingest_das_file
from data_viz.database.models import (
    DasDrugCodes,
    DasNps,
    DasQuant,
    DasSampleDrugs,
    DasSamples,
    DataSources,
)

BANNER = ["Drug Analysis Service / Service d'analyse des drogues"]

ID_ALL_HEADER = ["Sample #", "Public Health Sample", "Contains NPS",
                 "Date Returned to Client", "Received Date", "Customer City",
                 "Prov/Terr", "Description", "Drug ID 1", "Drug ID 2"]
QUANT_HEADER = ["Sample #", "Public Health Sample", "Date Returned to Client",
                "Received Date", "Customer City", "Prov/Terr", "Description",
                "Drug Code", "Numeric Quantity", "Units"]
NPS_HEADER = ["Sample #", "Drug Code", "Substance name", "Other name", "Prov/Terr",
              "Finding Date", "Description"]
DRUG_ID_HEADER = ["Drug Code", "English legal drug name", "French legal drug name",
                  "English Name", "French Name", "English Pharmacological Class",
                  "English sub-class", "CAS Number", "Act", "Schedule", "Item"]


def sample_row(number, drugs=("COC", None), city="Toronto", province="ON",
               returned="2026-06-10"):
    d1, d2 = (list(drugs) + [None, None])[:2]
    return [number, "Y", "N", returned, "2026-06-01", city, province, "powder", d1, d2]


def quant_row(number, code="COC", quantity=42.5, units="%"):
    return [number, "N", "2026-06-10", "2026-06-01", "Toronto", "ON", "powder",
            code, quantity, units]


def nps_row(number="N/A*", code="NPS1", name="Novel One"):
    return [number, code, name, "aka-one", "QC", "2026-06-05", "crystal"]


def drug_row(code, english="Cocaine"):
    return [code, f"{english} (legal en)", f"{english} (legal fr)", english,
            f"{english} (fr)", "Stimulant", "Sub", "50-36-2", "CDSA", "I", "1"]


# The Drug Id sheet as it was written through November 2024: legal names and scheduling only.
LEGACY_DRUG_ID_HEADER = ["DRUG CODE / CODE DE LA DROGUE", "ENGLISH LEGAL DRUG NAME / NOM LÉGAL ANGLAIS",
                         "FRENCH LEGAL DRUG NAME / NOM LÉGAL FRANÇAIS", "CAS NUMBER / NUMÉRO DE CAS",
                         "ACT/LOI", "SCHEDULE / ANNEXE", "Item"]


def legacy_drug_row(code, legal="Cocaine (benzoylmethylecgonine)"):
    return [code, legal, f"{legal} (fr)", "50-36-2", "CDSA", "I", "1"]


def build_workbook(path, id_all, quant, nps, drugs, legacy=False):
    """Each sheet: one bilingual banner row, the real header, then data rows. `legacy`: the layout
    of the months through November 2024 (`nps` = None: from before that sheet existed)."""
    sheets = {
        "DAS ID All": [BANNER + [None] * 9, ID_ALL_HEADER, *id_all],
        "DAS QUANT": [BANNER + [None] * 9, QUANT_HEADER, *quant],
        "NPS": [BANNER + [None] * 6, NPS_HEADER, *(nps or [])],
        "Drug Id": [BANNER + [None] * 10, LEGACY_DRUG_ID_HEADER if legacy else DRUG_ID_HEADER, *drugs],
    }
    if nps is None:
        del sheets["NPS"]
    with pandas.ExcelWriter(path, engine="openpyxl") as writer:
        for name, rows in sheets.items():
            width = max(len(r) for r in rows)
            padded = [list(r) + [None] * (width - len(r)) for r in rows]
            pandas.DataFrame(padded).to_excel(writer, sheet_name=name,
                                              header=False, index=False)
    return str(path)


@pytest.fixture()
def june_file(tmp_path):
    return build_workbook(
        tmp_path / "20260715_20260630_nationalDAS.xlsx",
        id_all=[sample_row("S-1", drugs=("COC", "FEN")), sample_row("S-2", drugs=("COC",))],
        quant=[quant_row("S-1"), quant_row("S-1")],   # exact duplicate collapses in-file
        nps=[nps_row()],
        drugs=[drug_row("COC", "Cocaine"), drug_row("FEN", "Fentanyl")],
    )


class TestIngest:
    def test_first_ingest_populates_all_tables(self, db_session, june_file):
        ingest_das(file=june_file)
        assert DasSamples.query.count() == 2
        assert DasSampleDrugs.query.count() == 3
        assert DasQuant.query.count() == 1      # exact-duplicate quant row collapsed
        assert DasNps.query.count() == 1
        assert DasDrugCodes.query.count() == 3  # COC, FEN + placeholder for NPS1

    def test_display_name_and_denormalized_list(self, db_session, june_file):
        ingest_das(file=june_file)
        s1 = DasSamples.query.get("S-1")
        assert s1.drugs_identified == "Cocaine; Fentanyl"
        assert s1.province == "ON"
        assert s1.date_returned == date(2026, 6, 10)
        assert s1.source_month == date(2026, 6, 1)   # data-until month, day clamped to 1

    def test_placeholder_drug_code_for_unknown_reference(self, db_session, june_file):
        ingest_das(file=june_file)
        placeholder = DasDrugCodes.query.get("NPS1")
        assert placeholder is not None
        assert placeholder.english_name == "NPS1"

    def test_source_row_upserted(self, db_session, june_file):
        ingest_das(file=june_file)
        assert DataSources.query.filter_by(name=DAS_SOURCE_NAME).count() == 1

    def test_reingest_same_file_is_idempotent(self, db_session, june_file):
        ingest_das(file=june_file)
        ingest_das(file=june_file)
        assert DasSamples.query.count() == 2
        assert DasSampleDrugs.query.count() == 3
        assert DasQuant.query.count() == 1
        assert DasNps.query.count() == 1

    def test_later_month_replaces_sample_and_cascades_drug_rows(self, db_session,
                                                                june_file, tmp_path):
        ingest_das(file=june_file)
        july = build_workbook(
            tmp_path / "20260815_20260731_nationalDAS.xlsx",
            # S-1 reappears with only ONE drug now; S-3 is new.
            id_all=[sample_row("S-1", drugs=("COC", None), city="Hamilton"),
                    sample_row("S-3", drugs=("FEN", None))],
            quant=[], nps=[],
            drugs=[drug_row("COC", "Cocaine"), drug_row("FEN", "Fentanyl")],
        )
        ingest_das(file=july)
        assert DasSamples.query.count() == 3            # S-1 replaced, S-2 kept, S-3 new
        assert DasSamples.query.get("S-1").city == "Hamilton"
        # The old (S-1, FEN) join row must be gone - removed by ON DELETE CASCADE when
        # the sample row was replaced, not by any explicit delete.
        s1_drugs = DasSampleDrugs.query.filter_by(sample_number="S-1").all()
        assert [d.drug_code for d in s1_drugs] == ["COC"]
        # June's quant/NPS rows own their month and are untouched by July's file.
        assert DasQuant.query.count() == 1
        assert DasNps.query.count() == 1

    def test_footnote_prose_rows_skipped(self, db_session, tmp_path):
        workbook = build_workbook(
            tmp_path / "20260715_20260630_nationalDAS.xlsx",
            id_all=[sample_row("S-1"),
                    ["Note: these bilingual footnote rows are not samples",
                     None, None, None, None, None, None, None, None, None]],
            quant=[], nps=[], drugs=[drug_row("COC")],
        )
        ingest_das(file=workbook)
        assert DasSamples.query.count() == 1

    def test_bad_filename_rejected(self, db_session, tmp_path):
        with pytest.raises(ValueError, match="nationalDAS"):
            ingest_das(file=str(tmp_path / "wrong-name.xlsx"))


@pytest.fixture()
def january_2023(tmp_path):
    """A month in the legacy layout, from before the NPS sheet existed. S-1 is also in June 2026's
    file; S-9 is only here."""
    return build_workbook(
        tmp_path / "20261203_20230131_nationalDAS.xlsx", legacy=True, nps=None,
        id_all=[sample_row("S-1", drugs=("COC",), city="Old Town", returned="2023-01-10"),
                sample_row("S-9", drugs=("COC", "OLDCODE"), returned="2023-01-12")],
        quant=[quant_row("S-9")],
        drugs=[legacy_drug_row("COC"), legacy_drug_row("OLDCODE", "An old substance; its salts")])


class TestLegacyLayout:
    """The workbook as written through November 2024: no everyday name or class in the drug list,
    and no NPS sheet before September 2023. Read only for a file dated in those months."""

    def test_a_legacy_month_is_read_without_what_it_never_had(self, db_session, january_2023):
        ingest_das(file=january_2023)
        assert DasSamples.query.count() == 2 and DasQuant.query.count() == 1 and DasNps.query.count() == 0
        assert DasSamples.query.get("S-9").source_month == date(2023, 1, 1)
        code = DasDrugCodes.query.get("OLDCODE")
        assert code.english_legal_name == "An old substance; its salts" and code.pharm_subclass is None
        assert code.display_name == "OLDCODE"      # no everyday name to show: the code stands in

    def test_a_current_file_in_that_layout_is_still_refused(self, db_session, tmp_path):
        """The old layout is not a loosening of the reader: a file dated after it must be whole."""
        path = build_workbook(tmp_path / "20260715_20260630_nationalDAS.xlsx", legacy=True, nps=None,
                              id_all=[sample_row("S-1")], quant=[], drugs=[legacy_drug_row("COC")])
        with pytest.raises(ValueError, match="NPS|English Name"):
            ingest_das(file=path)
        assert DasSamples.query.count() == 0

    def test_the_layout_ends_with_november_2024(self):
        assert das_ingest.legacy_layout(date(2024, 11, 29)) and not das_ingest.legacy_layout(date(2024, 12, 2))

    def test_a_history_upload_is_checked_in_the_layout_of_its_month(self, tmp_path, january_2023):
        das_ingest.validate_das_history(january_2023, date(2023, 1, 31))          # legacy month: passes
        with pytest.raises(ValueError):
            das_ingest.validate_das_history(january_2023, date(2025, 1, 31))      # a later month must be whole
        with pytest.raises(ValueError):
            das_ingest.validate_das_workbook(january_2023)                        # and so must a normal upload


class TestHistory:
    """A file added after newer ones are in: it fills in its month and changes nothing newer."""

    def test_history_keeps_what_newer_files_say(self, db_session, june_file, january_2023):
        ingest_das(file=june_file)
        ingest_das(file=january_2023)
        s1 = DasSamples.query.get("S-1")
        assert (s1.city, s1.source_month) == ("Toronto", date(2026, 6, 1))        # June's record stands
        assert [d.drug_code for d in DasSampleDrugs.query.filter_by(sample_number="S-1").order_by("position")] == ["COC", "FEN"]
        assert DasSamples.query.get("S-9").source_month == date(2023, 1, 1)       # only January has it
        cocaine = DasDrugCodes.query.get("COC")
        assert (cocaine.display_name, cocaine.pharm_class) == ("Cocaine", "Stimulant")   # the newer list still names it
        source = DataSources.query.filter_by(name=DAS_SOURCE_NAME).one()
        assert source.data_until_str == "June 30, 2026"                           # the data still runs to June

    def test_a_substance_is_named_the_way_the_newer_files_name_it(self, db_session, june_file, january_2023):
        ingest_das(file=june_file)
        ingest_das(file=january_2023)
        assert DasSamples.query.get("S-9").drugs_identified == "Cocaine; OLDCODE"

    def test_a_whole_folder_ends_the_same_whatever_the_file_order(self, db_session, june_file, january_2023, monkeypatch):
        """`flask ingest-das` on a fresh database: the legacy months go in after the current ones, so
        their substances carry the names the current list gives them."""
        oldest_first = [(january_2023, date(2026, 12, 3), date(2023, 1, 31)), (june_file, date(2026, 7, 15), date(2026, 6, 30))]
        monkeypatch.setattr(das_ingest, "find_das_files", lambda explicit=None: oldest_first)
        ingest_das()
        assert DasSamples.query.get("S-9").drugs_identified == "Cocaine; OLDCODE"
        assert DasSamples.query.get("S-1").city == "Toronto"
        assert DataSources.query.filter_by(name=DAS_SOURCE_NAME).one().data_until_str == "June 30, 2026"

    def test_an_older_current_layout_file_can_be_added_as_history(self, db_session, june_file, tmp_path):
        ingest_das(file=june_file)
        december = build_workbook(
            tmp_path / "20261203_20241230_nationalDAS.xlsx",
            id_all=[sample_row("S-1", city="Old Town", returned="2024-12-10"), sample_row("S-7", returned="2024-12-11")],
            quant=[], nps=[nps_row()], drugs=[drug_row("COC", "Coke as it was called")])
        ingest_das_file(december, date(2026, 12, 3), date(2024, 12, 30), history=True)
        assert DasSamples.query.get("S-1").city == "Toronto" and DasSamples.query.get("S-7") is not None
        assert DasDrugCodes.query.get("COC").display_name == "Cocaine"
        assert DasSamples.query.get("S-7").drugs_identified == "Cocaine"
        assert DasNps.query.filter_by(source_month=date(2024, 12, 1)).count() == 1
        assert DataSources.query.filter_by(name=DAS_SOURCE_NAME).one().data_until_str == "June 30, 2026"

    def test_two_older_months_that_share_a_sample_end_the_same_in_either_order(self, db_session, june_file, january_2023, tmp_path):
        """S-9 is in January 2023 and in December 2024. Whichever goes in first, the later month's
        record is the one that stands."""
        december = build_workbook(
            tmp_path / "20261203_20241230_nationalDAS.xlsx",
            id_all=[sample_row("S-9", drugs=("COC",), city="Later Town", returned="2024-12-10")],
            quant=[], nps=[], drugs=[drug_row("COC")])
        ends = []
        for order in ([january_2023, december], [december, january_2023]):
            das_ingest.clear_das_tables()
            ingest_das(file=june_file)
            for path in order:
                ingest_das_file(path, *das_ingest.parse_das_filename(path.rsplit("/", 1)[-1]), history=True)
            s9 = DasSamples.query.get("S-9")
            ends.append((s9.city, s9.source_month,
                         [d.drug_code for d in DasSampleDrugs.query.filter_by(sample_number="S-9").order_by("position")]))
        assert ends[0] == ends[1] == ("Later Town", date(2024, 12, 1), ["COC"])

    def test_adding_the_same_history_twice_changes_nothing(self, db_session, june_file, january_2023):
        ingest_das(file=june_file)
        ingest_das(file=january_2023)
        ingest_das(file=january_2023)
        assert DasSamples.query.count() == 3 and DasQuant.query.count() == 2
        assert DasSampleDrugs.query.filter_by(sample_number="S-9").count() == 2

    def test_history_alone_still_gives_the_source_its_dates(self, db_session, january_2023):
        ingest_das(file=january_2023)
        assert DataSources.query.filter_by(name=DAS_SOURCE_NAME).one().data_until_str == "January 31, 2023"
