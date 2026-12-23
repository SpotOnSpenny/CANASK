# The static description of every data source the pipeline knows about. Mutable switches (scheduled
# scraping, auto-publish, pause state) live in the SourceSettings table instead. Scrape callables are
# dotted-path strings resolved lazily so the web image (no Selenium) can import this module.

import importlib
from dataclasses import dataclass, field

from data_scraping.contracts import FileContract, RevisionConfig, SheetContract


@dataclass(frozen=True)
class Thresholds:
    row_drop_pct: float = 10.0
    revision_warn_pct: float = 5.0


@dataclass(frozen=True)
class SourceSpec:
    key: str
    label: str
    kind: str                       # "v1" -> export_data_to_db; "das" -> DAS ingest/replay
    data_source_name: str           # DataSources.name (Data Owner scoping)
    expected_cycle_days: int        # staleness threshold in the nightly report
    scrape: str | None = None       # "package.module:function"; None = upload-only
    contract: FileContract | None = None   # None = registered but not onboarded yet
    time_limit: int = 900           # seconds (soft limit; hard = +60)
    thresholds: Thresholds = field(default_factory=Thresholds)


def _drugcheck_normalize(frame):
    from data_viz.generate_visuals import normalize_drugcheck_headers
    return normalize_drugcheck_headers(frame)


def _das_validate(path):
    from data_viz.das_ingest import validate_das_workbook
    validate_das_workbook(path)


def _das_validate_history(path, data_until):
    from data_viz.das_ingest import validate_das_history
    validate_das_history(path, data_until)


# drugChecking's harmonized export: headers vary by cycle (see DRUGCHECK_COLUMN_RENAMES in
# generate_visuals.py), so the contract normalizes through the same renames the cleaner uses before
# checking columns. "Visit Date" is "any" because it's mixed strings/datetimes by design (see
# _drugcheck_months). Verified against output/20260908_20260813_drugChecking.xlsx (sheet "Sheet1").
DRUGCHECK_CONTRACT = FileContract(ext="xlsx", normalize=_drugcheck_normalize, sheets={
    "Sheet1": SheetContract(required={
        "Visit Date": "any", "Province": "text", "Site/Organization": "text",
        "Expected Drug (1)": "any", "Expected Drug Category (1)": "any", "Expected Drug (2)": "any",
        "FTIR (1)": "any", "FTIR (2)": "any", "FTIR (3)": "any", "FTIR (4)": "any", "FTIR (5)": "any",
        "Fentanyl test strip": "any", "Benzodiazepine test strip": "any", "Nitazene test strip": "any",
        "Xylazine test strip": "any", "MDMA Test strip": "any", "Medetomidine test strip": "any",
    }, min_rows=50),
})


# Health Infobase's quarterly export: verified against output/20260611_20260101_nationalHealthInfobase.csv.
# known_values is the set the cleaner maps *today*; "Source" is deliberately not listed -- the cleaner
# reads only Deaths/Hospitalizations, and the other sources are already present, so listing it adds no signal.
INFOBASE_CONTRACT = FileContract(ext="csv", sheets={None: SheetContract(
    required={"Substance": "text", "Source": "text", "Specific_Measure": "text", "Region": "text",
              "PRUID": "number", "Time_Period": "text", "Year_Quarter": "text", "Aggregator": "any",
              "Disaggregator": "any", "Unit": "text", "Value": "number"},
    markers=frozenset({"Suppr."}),
    known_values={
        "Substance": frozenset({"Opioids", "Stimulants"}),
        "Region": frozenset({"Alberta", "British Columbia", "Canada", "Manitoba", "New Brunswick",
                             "Newfoundland and Labrador", "Northern and rural Manitoba", "Northwest Territories",
                             "Nova Scotia", "Nunavut", "Ontario", "Prince Edward Island", "Quebec", "Saskatchewan",
                             "Territories", "Whitehorse, Yukon", "Winnipeg, Manitoba",
                             "Yellowknife, Northwest Territories", "Yukon"}),
        "Specific_Measure": frozenset({"Age group", "Intent", "Involving opioids", "Involving other psychoactive substances",
                                       "Involving stimulants", "Manner of death", "Origin of opioid(s)", "Overall numbers",
                                       "Sex", "Sex and age group", "Type of opioids", "Type of stimulants"}),
        "Unit": frozenset({"Crude rate", "Number", "Percent"}),
    },
    min_rows=10000,
    revision=RevisionConfig(period_column="Year_Quarter", value_column="Value",
                            key_columns=("Substance", "Source", "Specific_Measure", "Region", "Time_Period",
                                         "Aggregator", "Disaggregator", "Unit"),
                            recent_periods=8),
)})


# BC Coroners' workbook is title-keyed, not column-keyed: the scraper writes one positional "Table N"
# sheet per Power BI table, so the contract is the set of (title, grain) tables the cleaner reads
# (read_tables in the scraper is the single reader). Each entry: (title, grain) -> min data rows;
# minimums sit at or just under the current real workbook so a truncated scrape trips them.
_CORONERS_HAS = ("Interior", "Fraser", "Vancouver Coastal", "Island", "Northern", "British Columbia")
_CORONERS_MONTH_COLUMNS = 13   # the dashboard's rolling window; merge_monthly only ever adds to it


def _coroners_required():
    """(title, grain) -> min rows. The monthly-history titles are spelled once, in the scraper module
    (imported lazily, like read_tables, so this module stays importable anywhere)."""
    from data_scraping.sources import bcCoronersReport as bcc
    required = {}
    for title, rows in ((bcc.HA_COUNTS_TITLE, len(_CORONERS_HAS)), (bcc.HA_RATES_TITLE, len(_CORONERS_HAS)),
                        (bcc.AGE_COUNTS_TITLE, 8), (bcc.AGE_RATES_TITLE, 5)):
        required[(title, "year")] = rows
        required[(title, "month")] = rows
    for name in _CORONERS_HAS:
        required[(f"{name} Health Authority: Unregulated Drug Deaths by Sex", "year")] = 3
        required[(f"{name} Health Authority: Sex-Specific Unregulated Drug Death Rates per 100,000", "year")] = 2
    required[("Unregulated Drug Deaths by Drug Types Relevant to Death", "year")] = 5
    return required


def _coroners_row_labels():
    """Tables whose row labels are a fixed set (tier 2's row-drop check is skipped for this contract,
    so a dropped region must be caught here, by name)."""
    from data_scraping.sources import bcCoronersReport as bcc
    return {(title, grain): _CORONERS_HAS
            for title in (bcc.HA_COUNTS_TITLE, bcc.HA_RATES_TITLE) for grain in ("year", "month")}


def _coroners_cell_problem(value):
    """None for a number, a percentage string ("28.6%", how the drug-types table ships) or a blank
    cell, else what is wrong with it. A thousands separator ("1,234") is a problem: the cleaner's
    _coroners_clean_cell does not strip commas, so it would read the cell as a silent gap."""
    if value is None or (isinstance(value, float) and value != value):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return None
    text = str(value).replace("\xa0", " ").strip()
    if not text:
        return None
    if "," in text:
        return f"{text!r} (thousands separator -- the cleaner would read it as a gap)"
    try:
        float(text.removesuffix("%"))
    except ValueError:
        return repr(text)
    return None


def coroners_problems(tables):
    """Every tier-1 problem (strings; empty = pass) in a BC Coroners table set -- {(title, grain):
    frame} as read_tables() returns for a workbook or index_tables() for a fresh scrape: a required
    (title, grain) table that is missing (or present but with headers that parse as neither "YYYY"
    nor "YYYY Mon"), too few rows, a missing fixed row label (a health authority), a month table with
    under 13 month columns, or a data cell that is neither numeric nor blank. Pure: no file I/O, and
    no Selenium (the scraper module it reads titles from imports that lazily)."""
    problems = []
    row_labels = _coroners_row_labels()
    for (title, grain), min_rows in _coroners_required().items():
        frame = tables.get((title, grain))
        if frame is None:
            other = sorted({g for t, g in tables if t == title} - {grain}, key=str)
            hint = (f" (found with grain {other[0]!r} -- headers do not parse as years or 'YYYY Mon')"
                    if other else "")
            problems.append(f"missing {grain} table '{title}'{hint}")
            continue
        if len(frame) < min_rows:
            problems.append(f"{grain} table '{title}': {len(frame)} rows, expected at least {min_rows}")
        expected = row_labels.get((title, grain), ())
        present = {str(label).replace("\xa0", " ").strip() for label in frame.iloc[:, 0]}
        for label in expected:
            if label not in present:
                problems.append(f"{grain} table '{title}': missing row '{label}'")
        if grain == "month" and frame.shape[1] - 1 < _CORONERS_MONTH_COLUMNS:
            problems.append(f"month table '{title}': {frame.shape[1] - 1} month columns, "
                            f"expected at least {_CORONERS_MONTH_COLUMNS}")
        bad = [(column, text) for column in frame.columns[1:] for text in
               (_coroners_cell_problem(v) for v in frame[column]) if text]
        if bad:
            examples = ", ".join(f"{text} in '{column}'" for column, text in bad[:3])
            problems.append(f"{grain} table '{title}': {len(bad)} non-numeric cell(s), e.g. {examples}")
    return problems


def _coroners_validate(path):
    """Tier-1 check for the BC Coroners workbook: raises one ValueError listing every
    coroners_problems() of the file as read_tables() reads it.

    The scraper also runs coroners_problems() on the FRESH tables before merging history
    (bcCoronersReport.fresh_problems): this post-merge check alone cannot see a row the fresh scrape
    lost, because the merge back-fills it from the previous version. Trade-off: because this is a
    `custom` contract, tier 2 skips its row-drop/revision checks (they need column-keyed frames);
    the hash and data_until checks still apply. For SCHEDULED scrapes monthly history only grows by
    construction (merge_monthly) and a vanished table is a reject (here, and in accumulate_history),
    so a silent shrink is covered there. An Upload skips the merge, so an uploaded raw 13-month
    workbook would replace the accumulated history: tier 2's history check
    (_coroners_history_compare, the contract's `compare`) holds such a file (see the warning in
    bcCoronersReport's module docstring). Lazy import keeps Selenium-free web images importing this
    module."""
    from data_scraping.sources.bcCoronersReport import read_tables
    problems = coroners_problems(read_tables(path))
    if problems:
        raise ValueError("BC Coroners workbook: " + "; ".join(problems))


# Ottawa Public Health's weekly ED visits + deaths, as the scraper's tidy file (week_start, measure,
# count -- see data_scraping/sources/onOttawaPublicHealth.py). A week with no row is a gap, so
# min_rows sits under today's ~507 rather than at weeks x measures. Recent weeks are revised as
# suspected cases are confirmed; the newest 12 are treated as unsettled.
OTTAWA_OPH_CONTRACT = FileContract(ext="csv", sheets={None: SheetContract(
    required={"week_start": "date", "measure": "text", "count": "number"},
    known_values={"measure": frozenset({"ed_visits", "deaths"})},
    min_rows=450,
    revision=RevisionConfig(period_column="week_start", value_column="count", key_columns=("measure",),
                            recent_periods=12),
)})

# Ottawa Police's overdose calls line list (one row per call, 2017 on; ~6,800 rows today). No
# revision config: a call has no key to compare across versions (OBJECTID is unstable and dropped).
OTTAWA_POLICE_CONTRACT = FileContract(ext="csv", sheets={None: SheetContract(
    required={"reported_date": "date", "day_of_week": "text", "year": "number", "narcan_administered": "text"},
    known_values={"narcan_administered": frozenset({"Yes", "No", "N/A"})},
    min_rows=6000,
)})


# Open Ottawa's slower tables as one workbook, a sheet per table (the scraper's TABLES is the field
# mapping -- data_scraping/sources/onOttawaOpenData.py). Minimums sit just under today's row counts
# so a truncated table trips them; "number" columns may be blank where the source suppresses.
_NEIGHBOURHOOD = {"years": "text", "neighbourhood_id": "number", "neighbourhood_name": "text",
                  "yearly_average": "number", "rate_per_100k": "number"}
_MENTAL_HEALTH_RATES = (
    *(f"any_condition_rate{suffix}" for suffix in ("", "_lb95", "_ub95", "_05_14", "_15_24", "_25_44", "_45_64",
                                                   "_65_plus")),
    *(f"self_harm_rate{suffix}" for suffix in ("", "_lb95", "_ub95", "_female_05_14", "_female_15_24",
                                               "_female_25_plus", "_male_05_14", "_male_15_24", "_male_25_plus")),
)
OTTAWA_OPEN_DATA_CONTRACT = FileContract(ext="xlsx", sheets={
    "confirmed_opioid_ed_visits": SheetContract(
        required={"month": "text", "visits": "number"}, min_rows=60,
        revision=RevisionConfig(period_column="month", value_column="visits", key_columns=(), recent_periods=6)),
    "confirmed_opioid_deaths": SheetContract(
        required={"quarter": "text", "deaths": "number"}, min_rows=28,
        revision=RevisionConfig(period_column="quarter", value_column="deaths", key_columns=(), recent_periods=4)),
    "ed_visits_by_neighbourhood": SheetContract(required={**_NEIGHBOURHOOD, "visits": "number"}, min_rows=100),
    "opioid_deaths_by_neighbourhood": SheetContract(required={**_NEIGHBOURHOOD, "deaths": "number"}, min_rows=80),
    "recovered_needles": SheetContract(
        required={"source": "text", "month": "text", "needles": "number", "glass_pipes": "number",
                  "intersection": "text", "longitude": "number", "latitude": "number", "ward_id": "number",
                  "ward_name": "text", "neighbourhood_id": "number", "neighbourhood_name": "text"},
        known_values={"source": frozenset({"City Staff", "Needle Hunters", "Residents/Businesses"})},
        min_rows=10000),
    "needle_drop_boxes": SheetContract(
        required={"source": "text", "month": "text", "weight_kg": "number", "estimated_needles": "number"},
        known_values={"source": frozenset({"Needle Drop Box"})}, min_rows=55),
    "mental_health_ed_rates": SheetContract(
        required={"year": "number", **{column: "number" for column in _MENTAL_HEALTH_RATES}}, min_rows=12),
})

# Ottawa Paramedic Service overdose calls as the OPH dashboard shows them, history merged across
# scrapes (data_scraping/sources/onOttawaParamedic.py). The weekly sheet starts at the dashboard's
# ~52-week window and only grows; blank calls / rate cells are the dashboard's suppression.
OTTAWA_PARAMEDIC_CONTRACT = FileContract(ext="xlsx", sheets={
    "weekly": SheetContract(
        required={"week_start": "date", "calls": "number"}, min_rows=40,
        revision=RevisionConfig(period_column="week_start", value_column="calls", key_columns=(), recent_periods=8)),
    "monthly": SheetContract(required={"month": "text", "calls": "number"}, min_rows=12),
    "neighbourhoods": SheetContract(
        required={"period_start": "text", "period_end": "text", "neighbourhood_id": "number",
                  "neighbourhood_name": "text", "calls": "number", "rate_per_100k": "number",
                  # When the row's figures were first read as they stand; blank = not known (a
                  # window pulled before the column existed).
                  "pulled_on": "date"}, min_rows=100),
})


# The Winnipeg Fire Paramedic Service's two substance tables, row by row from 2023 (the scraper's
# TABLES is the field mapping -- data_scraping/sources/mbWinnipegOpenData.py). No revision config:
# a sheet is a list of patients, not a series. Age, ward and neighbourhood may be blank on a row.
_WFPS_ROW = {"incident_number": "number", "patient_number": "number", "dispatch_date": "date",
             "dispatch_time": "text", "age": "text", "gender": "text", "ward": "text",
             "neighbourhood_id": "text", "neighbourhood": "text"}
_WFPS_GENDERS = frozenset({"Male", "Female", "Unknown"})
WINNIPEG_OPEN_DATA_CONTRACT = FileContract(ext="xlsx", sheets={
    "substance_use": SheetContract(
        required={**_WFPS_ROW, "substance": "text"},
        known_values={"substance": frozenset({"Alcohol", "Cocaine", "Crystal Meth", "Marijuana", "Opioids"}),
                      "gender": _WFPS_GENDERS},
        min_rows=40000),
    "naloxone": SheetContract(
        required={**_WFPS_ROW, "naloxone_administrations": "number"},
        known_values={"gender": _WFPS_GENDERS}, min_rows=12000),
})

# Alberta's substance use surveillance dashboard: one sheet per chart, at every choice its dropdowns
# offer, plus an index. The sheets, their columns and their row floors are the source's own list
# (data_scraping/sources/abSubstanceSurveillance.py::SHEETS; that module imports nothing the web
# image lacks). A chart Alberta adds arrives as an extra sheet, which passes with a notice. No
# revision config: the sheets differ too much for one, and nothing reads them yet.
def _alberta_contract():
    from data_scraping.sources import abSubstanceSurveillance as alberta
    index = SheetContract(
        required={column: "number" if column == "rows" else "text" for column in alberta.INDEX_COLUMNS},
        min_rows=len(alberta.SHEETS))
    return FileContract(ext="xlsx", sheets={
        alberta.INDEX: index,
        **{name: SheetContract(required=dict(sheet.columns), min_rows=sheet.min_rows)
           for name, sheet in alberta.SHEETS.items()}})


ALBERTA_CONTRACT = _alberta_contract()

# Manitoba Health's quarterly harms report: the numbers behind seven of its charts as one tidy
# table (data_scraping/sources/mbHarmsReport.py). The report revises its recent quarters.
MANITOBA_REPORT_CONTRACT = FileContract(ext="csv", sheets={None: SheetContract(
    required={"figure": "text", "series": "text", "quarter": "text", "value": "number"},
    known_values={"figure": frozenset({"deaths", "hospitalizations", "ed_visits", "overdose_ed_visits",
                                       "wfps_incidents", "wfps_naloxone_patients", "take_home_naloxone_kits"})},
    min_rows=350,
    revision=RevisionConfig(period_column="quarter", value_column="value", key_columns=("figure", "series"),
                            recent_periods=4),
)})


def _coroners_cells(path):
    """The BC Coroners workbook cell by cell for the Compare view: one table per (title, grain) the
    scraper reads as a time series, rows by their label, columns by period."""
    from data_scraping.sources.bcCoronersReport import read_tables
    tables = {}
    for (title, grain), frame in read_tables(path).items():
        if grain not in ("year", "month"):
            continue
        cells = {}
        for row in frame.itertuples(index=False):
            label = str(row[0]).replace("\xa0", " ").strip()
            for column, value in zip(frame.columns[1:], row[1:]):
                cells[(label, str(column))] = value
        tables[f"{title} (by {grain})"] = cells
    return tables


def _coroners_history_compare(active_path, candidate_path):
    """Tier 2 for the BC Coroners workbook: what the candidate would lose or rewrite of the monthly
    history the live version holds (bcCoronersReport.history_losses). The dashboard shows a rolling
    13 months, so a raw workbook -- an Upload, a manual run without --history -- would otherwise
    replace everything older; with this it is HELD for a person to decide."""
    from data_scraping.sources.bcCoronersReport import history_losses, read_tables
    return history_losses(read_tables(active_path), read_tables(candidate_path))


# StatCan population estimates (table 17-10-0005-01) cut down to all ages, all genders, 2007 on:
# one row per place per year. Verified against output/20260619_20250701_nationalPopulationData.csv
# and the 2026-09-23 release. StatCan revises the last few years with every release, so only years
# older than the newest six count as settled.
_PROVINCES_AND_TERRITORIES = frozenset({
    "Alberta", "British Columbia", "Canada", "Manitoba", "New Brunswick", "Newfoundland and Labrador",
    "Northwest Territories", "Nova Scotia", "Nunavut", "Ontario", "Prince Edward Island", "Quebec",
    "Saskatchewan", "Yukon"})
POPULATION_CONTRACT = FileContract(ext="csv", sheets={None: SheetContract(
    required={"REF_DATE": "number", "GEO": "text", "VALUE": "number"},
    known_values={"GEO": _PROVINCES_AND_TERRITORIES},
    ignored=frozenset({"DGUID", "Gender", "Age group", "UOM", "UOM_ID", "SCALAR_FACTOR", "SCALAR_ID", "VECTOR",
                       "COORDINATE", "STATUS", "SYMBOL", "TERMINATED", "DECIMALS"}),
    min_rows=250,
    revision=RevisionConfig(period_column="REF_DATE", value_column="VALUE", key_columns=("GEO",), recent_periods=6),
)})

# Nova Scotia's substance-related fatalities table: one long table at several grains (year, quarter,
# month; by zone, drug type, manner, sex...). Verified against output/20260619_20260401_nsRatesFatalities.csv
# and the portal on 2026-12-08. The key below identifies a row uniquely (checked on both files).
_NS_RATE = "rate_per_100_000_population_annualized_for_quarterly_data"
NS_FATALITIES_CONTRACT = FileContract(ext="csv", sheets={None: SheetContract(
    required={"year": "number", "health_zone_of_residence": "text", "quarter": "any", "year_month": "any",
              "drug_type": "text", "manner_of_death": "any", "sex": "any", "frequency": "number", _NS_RATE: "number",
              # Not read by the cleaner, but part of what makes a row unique (the revision key below).
              "month": "any", "living_situation": "any", "place_of_event": "any", "others_present_aware": "any",
              "opioids_stimulants_other": "any"},
    ignored=frozenset({"percent"}),
    known_values={
        "health_zone_of_residence": frozenset({"Nova Scotia", "Central", "Eastern", "Northern", "Western"}),
        "manner_of_death": frozenset({"All manners", "Accident", "Suicide"}),
        "sex": frozenset({"Female", "Male", "Total"}),
        "quarter": frozenset({"All", "Q1", "Q2", "Q3", "Q4"}),
        "drug_type": frozenset({
            "Antidepressant", "Benzodiazepine - nonpharmaceutical", "Benzodiazepine - pharmaceutical", "Cocaine",
            "Ethanol", "Gabapentinoid", "Hydromorphone", "Methadone", "Methamphetamine",
            "Nonpharmaceutical drug (any)", "Opioid - nonpharmaceutical", "Opioid - pharmaceutical",
            "Opioid - total", "Stimulant - other", "Total - all substances",
            "Total - all substances (plus suspect cases)", "Z drug"}),
    },
    min_rows=5000,
    revision=RevisionConfig(
        period_column="year", value_column="frequency",
        key_columns=("health_zone_of_residence", "quarter", "month", "drug_type", "manner_of_death", "sex",
                     "living_situation", "place_of_event", "others_present_aware", "opioids_stimulants_other"),
        recent_periods=2),
)})

# ODPRN's monthly workbook AFTER data_scraping.sources.onODPRN has reshaped it (upload-only: see
# that module). Every public health unit is required by name because the cleaner emits each column
# as a map region keyed to ontario.geojson: a renamed unit must stop here with a hint, not vanish
# from the map. "*" is the source's "not published yet". Verified against output/20260619_20260501_onODPRN.xlsx.
_ONTARIO_HEALTH_UNITS = (
    "Algoma Public Health", "Brant County Health Unit", "Chatham-Kent Public Health",
    "City of Hamilton Public Health Services", "Durham Region Health Department", "Eastern Ontario Health Unit",
    "Grey Bruce Health Unit", "Haldimand-Norfolk Health Unit",
    "Haliburton, Kawartha, Pine Ridge District Health Unit", "Halton Region Public Health",
    "Hastings Prince Edward Public Health", "Huron Perth Health Unit",
    "Kingston, Frontenac and Lennox & Addington Health Unit", "Lambton Public Health",
    "Leeds, Grenville & Lanark District Health Unit", "Middlesex-London Health Unit",
    "Niagara Region Public Health", "North Bay Parry Sound District Health Unit", "Northwestern Health Unit",
    "Ottawa Public Health", "Peel Public Health", "Peterborough Public Health", "Porcupine Health Unit",
    "Region of Waterloo Public Health", "Renfrew County and District Health Unit",
    "Simcoe Muskoka District Health Unit", "Southwestern Public Health", "Sudbury and District Health",
    "Thunder Bay District Health Unit", "Timiskaming Health Unit", "Toronto Public Health",
    "Wellington-Dufferin-Guelph Public Health", "Windsor-Essex County Health Unit", "York Region Public Health")
ODPRN_CONTRACT = FileContract(ext="xlsx", sheets={
    "Provincial Substance Toxicity": SheetContract(
        required={"year": "number", "month": "number", "opioid confirmed": "number", "opioid probable": "number",
                  "stimulant": "number", "other drug": "number"},
        markers=frozenset({"*"}), min_rows=90),
    "PHU Confirmed & Probable": SheetContract(
        required={"date": "number", "All": "number", **{unit: "number" for unit in _ONTARIO_HEALTH_UNITS}},
        markers=frozenset({"*"}), min_rows=90,
        revision=RevisionConfig(period_column="date", value_column="All", key_columns=(), recent_periods=12)),
})

# BCCSU DrugSense results table: one row per sample checked (about 199,000 rows in Dec 2026, and
# it only grows). The strips are blank when a strip was not used. "Health Authority" and "LSD Strip"
# joined the site's table in 2026; they are collected but not required, so the file scraped before
# then (output/20260619_20260614_bcDrugSense.csv) still passes. No revision check: a sample has no key.
_STRIP_READINGS = frozenset({"Pos", "Neg", "Inv", "Pos, Pos", "Neg, Neg", "Inv, Inv"})
DRUGSENSE_CONTRACT = FileContract(ext="csv", sheets={None: SheetContract(
    required={"Visit Date": "date", "Expected Drug": "text", "Category": "text", "Colour": "any", "Texture": "any",
              "Fentanyl Strip": "any", "Benzo Strip": "any", "Medetomidine Strip": "any", "Spectrometer": "any"},
    known_values={
        "Category": frozenset({"Opioid", "Psychedelic", "Stimulant", "Unknown", "Depressant", "Other", "Polysubstance"}),
        "Fentanyl Strip": _STRIP_READINGS, "Benzo Strip": _STRIP_READINGS, "Medetomidine Strip": _STRIP_READINGS,
    },
    ignored=frozenset({"Health Authority", "LSD Strip"}),
    min_rows=150000,
)})


# Saskatchewan Coroners' report: a workbook of tables keyed by TITLE (a title cell, a heading row,
# then rows), so it is checked by title through the scraper's own test, like BC Coroners. Because
# the contract is `custom`, tier 2 is hash + data-until only.
def _sk_validate(path):
    from data_scraping.sources.skPubCentre import validate
    validate(path)


def _sk_cells(path):
    from data_scraping.sources.skPubCentre import cells
    return cells(path)

_SPECS = (
    SourceSpec("nationalHealthInfobase", "Health Infobase (national)", "v1",
               "Health Infobase - Health data in Canada", 92,
               scrape="data_scraping.sources.nationalHealthInfobase:scrape",
               contract=INFOBASE_CONTRACT),
    # No cleaner writes a dedicated DataSources row for population estimates (it's read straight
    # into rate calculations), so there's no real name to scope a Data Owner grant to. Site admins
    # still see it regardless.
    SourceSpec("nationalPopulationData", "StatCan population estimates", "v1",
               "Statistics Canada population estimates", 366, time_limit=600,
               scrape="data_scraping.sources.nationalPopulationData:scrape",
               contract=POPULATION_CONTRACT),
    SourceSpec("nsRatesFatalities", "Nova Scotia fatalities", "v1",
               "Nova Scotia Numbers and Rates of Substance-Related Fatalities", 92, time_limit=300,
               scrape="data_scraping.sources.nsRatesFatalities:scrape",
               contract=NS_FATALITIES_CONTRACT),
    # Upload-only: odprn.ca turns automated browsers away (see data_scraping/sources/onODPRN.py,
    # which reshapes a workbook downloaded by hand into the file this contract describes).
    SourceSpec("onODPRN", "Ontario ODPRN", "v1", "Ontario Drug Policy Research Network (ODPRN)", 31,
               contract=ODPRN_CONTRACT),
    # The table only grows (the source also back-fills older visits), so a 2% row drop is held.
    SourceSpec("bcDrugSense", "BC DrugSense", "v1", "British Columbia Centre for Substance Use (BCCSU)", 14,
               scrape="data_scraping.sources.bcDrugSense:scrape",
               contract=DRUGSENSE_CONTRACT, thresholds=Thresholds(row_drop_pct=2.0)),
    SourceSpec("skPubCentre", "Saskatchewan Coroners", "v1", "Saskatchewan Coroners Service", 92, time_limit=300,
               scrape="data_scraping.sources.skPubCentre:scrape",
               contract=FileContract(ext="xlsx", custom=_sk_validate, cells=_sk_cells)),
    SourceSpec("bcCoronersReport", "BC Coroners", "v1", "BC Coroners Service", 31, time_limit=1800,
               scrape="data_scraping.sources.bcCoronersReport:scrape",
               contract=FileContract(ext="xlsx", custom=_coroners_validate, compare=_coroners_history_compare,
                                     cells=_coroners_cells)),
    SourceSpec("drugChecking", "Drug checking (harmonized)", "v1",
               "Pan-Canadian Drug Checking Data Harmonization", 92, contract=DRUGCHECK_CONTRACT),
    SourceSpec("nationalDAS", "Health Canada DAS", "das",
               "Health Canada Drug Analysis Service", 31, time_limit=1800,
               contract=FileContract(ext="xlsx", custom=_das_validate, history=_das_validate_history)),
    # The Ottawa sources. Three of them feed the municipal report (generate_visuals TARGET_SOURCES
    # "ottawa"); the police calls are collected ahead of being shown, so publishing that one only
    # marks the file as the current version (orchestrator._rebuild_v1).
    # Weekly history only grows, hence the tight row-drop limit; 10 days = a weekly cycle + slack.
    SourceSpec("onOttawaPublicHealth", "Ottawa Public Health (ED visits + deaths)", "v1",
               "Ottawa Public Health", 10, time_limit=300,
               scrape="data_scraping.sources.onOttawaPublicHealth:scrape",
               contract=OTTAWA_OPH_CONTRACT, thresholds=Thresholds(row_drop_pct=1.0)),
    # Refreshed about once a year, so most nightly runs are one metadata request and "no new data".
    SourceSpec("onOttawaPolice", "Ottawa Police overdose calls", "v1",
               "Ottawa Police Service", 400, time_limit=300,
               scrape="data_scraping.sources.onOttawaPolice:scrape",
               contract=OTTAWA_POLICE_CONTRACT),
    # Seven Open Ottawa tables in one workbook. Some are republished weekly with the same content,
    # so most pulls end as "no new data"; the newest real change arrives monthly at most.
    SourceSpec("onOttawaOpenData", "Open Ottawa substance use tables", "v1",
               "Ottawa Public Health", 45, time_limit=600,
               scrape="data_scraping.sources.onOttawaOpenData:scrape",
               contract=OTTAWA_OPEN_DATA_CONTRACT),
    # Read from OPH's public Power BI dashboard (the Paramedic Service owns the data; it is not on
    # Open Ottawa). Never Upload a raw workbook here: only scrape() merges the accumulated history.
    SourceSpec("onOttawaParamedic", "Ottawa paramedic overdose calls (OPH dashboard)", "v1",
               "Ottawa Paramedic Service", 10, time_limit=300,
               scrape="data_scraping.sources.onOttawaParamedic:scrape",
               contract=OTTAWA_PARAMEDIC_CONTRACT, thresholds=Thresholds(row_drop_pct=1.0)),
    # The Winnipeg sources, both read by the municipal report (generate_visuals TARGET_SOURCES
    # "winnipeg"). The paramedic tables are updated daily and only grow, hence the tight row-drop
    # limit and the short cycle.
    SourceSpec("mbWinnipegOpenData", "Winnipeg paramedic substance use and naloxone", "v1",
               "Winnipeg Fire Paramedic Service", 4, time_limit=600,
               scrape="data_scraping.sources.mbWinnipegOpenData:scrape",
               contract=WINNIPEG_OPEN_DATA_CONTRACT, thresholds=Thresholds(row_drop_pct=1.0)),
    # Every chart of Alberta's public dashboard (a SAS Visual Analytics report read over plain HTTP,
    # scraping_utilities/sasva.py). Collected ahead of a cleaner: no target reads it, so a publish
    # rebuilds nothing. A full pull is a few thousand small requests, one at a time; most nights
    # end after a short look at the tables' load dates.
    SourceSpec("abSubstanceSurveillance", "Alberta substance use surveillance system", "v1",
               "Government of Alberta", 45, time_limit=3600,
               scrape="data_scraping.sources.abSubstanceSurveillance:scrape",
               contract=ALBERTA_CONTRACT),
    # Updated in the middle of each quarter, so most nightly runs read the page and stop.
    SourceSpec("mbHarmsReport", "Manitoba substance-related harms report", "v1",
               "Manitoba Health", 120, time_limit=300,
               scrape="data_scraping.sources.mbHarmsReport:scrape",
               contract=MANITOBA_REPORT_CONTRACT),
)

KINDS = ("v1", "das")


def registry_problems(specs):
    """What is wrong with a list of SourceSpecs, as sentences (none = fine). Checked when this module
    is imported, so a mistake in an entry stops the app at start instead of surfacing in a run:
    - a kind nothing rebuilds would skip tier 2's row checks and then fail at publish;
    - a key is also the token in its files' names (<scraped>_<until>_<key>.<ext>): bootstrap only
      reads letters there;
    - pull_data finds a source's file by `key in file name`, so a key inside another key would read
      the other source's file;
    - a repeated key would silently replace the earlier entry."""
    problems = []
    keys = [spec.key for spec in specs]
    for spec in specs:
        if spec.kind not in KINDS:
            problems.append(f"{spec.key}: kind {spec.kind!r} is not one of {', '.join(KINDS)}")
        if not (spec.key.isascii() and spec.key.isalpha()):
            problems.append(f"{spec.key}: a key is letters only (it is the token in the file name)")
    for key in sorted(set(keys)):
        if keys.count(key) > 1:
            problems.append(f"{key}: registered {keys.count(key)} times")
        inside = sorted(other for other in set(keys) if other != key and key in other)
        if inside:
            problems.append(f"{key}: is part of the key {', '.join(inside)}, so their files would be mixed up")
    return problems


if registry_problems(_SPECS):
    raise ValueError("data_scraping.registry: " + "; ".join(registry_problems(_SPECS)))

SOURCES = {spec.key: spec for spec in _SPECS}


def get_source(key):
    return SOURCES[key]


def onboarded(spec):
    return spec.contract is not None


def takes_history(spec):
    """Whether Upload offers "history" for this source: a file older than the live version, added
    without replacing it (today only DAS, whose months accumulate)."""
    return spec.contract is not None and spec.contract.history is not None


def automated_sources():
    return [s for s in SOURCES.values() if s.scrape and onboarded(s)]


def resolve_scrape(spec):
    module, _, func = spec.scrape.partition(":")
    return getattr(importlib.import_module(module), func)


def keys_outside_agreements(user):
    """The registered sources `user` must not see or act on, even as a site admin: those whose data
    source is restricted (covered by a data sharing agreement) while the user is in no group that
    holds it -- see data_viz/auth/restricted.py. Empty when nothing is restricted or the user is
    covered for everything. Matched by DataSources name, which is how a SourceSpec names its source;
    a source with no DataSources row yet cannot be restricted."""
    from data_viz.auth.restricted import uncovered_source_ids
    from data_viz.database import db
    from data_viz.database.models import DataSources
    uncovered = uncovered_source_ids(user)
    if not uncovered:
        return frozenset()
    names = {name for (name,) in db.session.query(DataSources.name).filter(DataSources.id.in_(uncovered))}
    return frozenset(key for key, spec in SOURCES.items() if spec.data_source_name in names)


def rebuild_targets(spec):
    from data_viz.generate_visuals import targets_for_source
    return targets_for_source(spec.key)
