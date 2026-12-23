# Python Standard Library Dependencies
import os
import re
import datetime
import unicodedata

# External Dependency Imports
import pandas

# Internal Dependency Imports
from data_viz.provinces import PROVINCE_CODES, PROVINCE_LABELS

# Ingests the monthly Health Canada Drug Analysis Service (DAS) workbook from output/ into the
# dedicated das_* row-level tables (NOT the DataPoints star schema -- the DAS Explorer serves raw
# sample rows through its own paginated API). Runs via `flask ingest-das`; re-running the same file
# is a net no-op, and a new month's file replaces any overlapping samples, so history accumulates
# across monthly files keyed by sample number.
#
# This deliberately does not go through generate_visuals.pull_data(): its generic xlsx branch
# promotes row 0 to the header and dropna()s every row with any blank cell, which would delete
# almost the entire ID All sheet (Drug ID 1..20 are sparse by design).

DAS_SOURCE_NAME = "Health Canada Drug Analysis Service"
DAS_SOURCE_LINK = ("https://www.canada.ca/en/health-canada/services/health-concerns/"
                   "controlled-substances-precursor-chemicals/drug-analysis-service.html")
DAS_ABOUT = (
    "Health Canada's Drug Analysis Service (DAS) operates laboratories across Canada that analyze "
    "suspected illegal drugs seized by Canadian law enforcement agencies. Noncontrolled substances "
    "(such as cutting agents) are not systematically reported by DAS if present in combination with "
    "a controlled substance, so statistics based on DAS samples may not be completely representative "
    "of drug seizures in Canada, nor of substances circulating on the market. DAS data should be "
    "used with caution when determining trends or drawing conclusions about the illicit market. "
    "Each row represents the result(s) for a single sample received by DAS."
)

# The file is currently hand-placed; fullmatch (not substring) so the stray Windows
# "....xlsx:Zone.Identifier" sibling never matches.
_FILENAME_RE = re.compile(r"(\d{8})_(\d{8})_nationalDAS\.xlsx")

# Canonical field -> the English prefix of the (bilingual, whitespace-mangled) source header.
# Matching is prefix-based on whitespace-collapsed headers, case-insensitively (pre-July-2025
# exports shout entire header rows in caps). A field may list multiple candidate prefixes to also
# tolerate that same era's renamed/abbreviated headers (e.g. QUANT's drug column was "Entered
# Result" before it became "Drug Code"); the first match wins. Anything still unmatched raises, so
# genuine upstream format drift fails loudly instead of ingesting garbage.
_ID_ALL_FIELDS = {
    "sample_number": "Sample #",
    "public_health": "Public Health Sample",
    "contains_nps": "Contains NPS",
    "date_returned": ("Date Returned to Client", "Returned to client Date"),
    "date_received": "Received Date",
    "city": "Customer City",
    "province": "Prov/Terr",
    "description": "Description",
}
_QUANT_FIELDS = {
    "sample_number": "Sample #",
    "public_health": "Public Health Sample",
    "date_returned": ("Date Returned to Client", "Returned to client Date"),
    "date_received": "Received Date",
    "city": "Customer City",
    "province": "Prov/Terr",
    "description": "Description",
    "drug_code": ("Drug Code", "Entered Result"),
    "quantity": "Numeric Quant",   # covers both "Numeric Quantity" and the older "Numeric Quant"
    "units": "Units",
}
_NPS_FIELDS = {
    "sample_number": "Sample #",
    "drug_code": "Drug Code",
    "substance_name": "Substance",   # covers both "Substance name" and the older bare "Substance"
    "other_name": "Other name",
    "province": "Prov/Terr",
    "finding_date": "Finding Date",
    "description": "Description",
}
_DRUG_ID_FIELDS = {
    "code": "Drug Code",
    "english_legal_name": "English legal drug name",
    "french_legal_name": "French legal drug name",
    "english_name": "English Name",
    "french_name": "French Name",
    "pharm_class": "English Pharmacological Class",
    "pharm_subclass": "English sub-class",
    "cas": "CAS Number",
    "act": "Act",
    "schedule": "Schedule",
    "item": "Item",
}

# The legacy layout: how Health Canada wrote the workbook through November 2024. Its `Drug Id`
# sheet lists a code's legal names, CAS number and schedule but no everyday name or pharmacological
# class, and through August 2023 there is no `NPS` sheet. It is read only when the caller says the
# file is one of those months (`legacy_layout(data_until)`), so a CURRENT workbook that loses a
# sheet or a column still fails loudly. No older layout is expected: this is the last one.
LEGACY_LAYOUT_ENDS = datetime.date(2024, 12, 1)
_LEGACY_OPTIONAL_DRUG_ID = ("english_name", "french_name", "pharm_class", "pharm_subclass")
_LEGACY_OPTIONAL_SHEETS = ("NPS",)


def legacy_layout(data_until):
    """Whether a workbook whose data runs until `data_until` is from the legacy-layout months."""
    return data_until < LEGACY_LAYOUT_ENDS


_DRUG_POSITION_RE = re.compile(r"^Drug ID (\d+)")   # tolerates the source's "Drug ID 14de la drogue" typo


def parse_das_filename(name):
    """Extract scraped and data-until dates from a nationalDAS workbook filename.

    Filenames match <scraped>_<data-until>_nationalDAS.xlsx (YYYYMMDD format).
    Raises ValueError if the filename doesn't match the expected pattern."""
    match = _FILENAME_RE.fullmatch(os.path.basename(name))
    if match is None:
        raise ValueError(f"{os.path.basename(name)} does not match <scraped>_<data-until>_nationalDAS.xlsx")
    return (datetime.datetime.strptime(match.group(1), "%Y%m%d").date(),
            datetime.datetime.strptime(match.group(2), "%Y%m%d").date())


def validate_das_workbook(path):
    """Tier-1 structure check for a DAS workbook: parse it exactly as ingest would. _resolve_columns
    raises on any header it can't match, which is the 'missing required column' failure."""
    _parse_workbook(path)


def validate_das_history(path, data_until):
    """The same check for a workbook uploaded as history: a month from the legacy-layout period is
    read in that layout, any later month exactly as a current file is."""
    _parse_workbook(path, legacy=legacy_layout(data_until))


def find_das_files(explicit=None):
    """Locate nationalDAS workbook(s) in output/ and parse their filename dates.

    Returns a list of (path, scraped_date, data_until_date), oldest data-month first, so a fresh
    database rebuilds its full history from whatever monthly files have accumulated. `explicit`
    narrows to one file (a name in output/, or an absolute path)."""
    output_dir = os.path.join(os.path.abspath(os.path.dirname(os.path.dirname(__file__))), "output")
    if explicit:
        paths = [explicit if os.path.isabs(explicit) else os.path.join(output_dir, explicit)]
        # Validate filename format by attempting to parse it
        parse_das_filename(paths[0])
    else:
        names = sorted((f for f in os.listdir(output_dir) if _FILENAME_RE.fullmatch(f)),
                       key=lambda f: _FILENAME_RE.fullmatch(f).group(2))
        if not names:
            raise FileNotFoundError("No <scraped>_<data-until>_nationalDAS.xlsx file in the output directory!")
        paths = [os.path.join(output_dir, f) for f in names]
    found = []
    for path in paths:
        scraped, data_until = parse_das_filename(path)
        found.append((path, scraped, data_until))
    return found


def _norm(header):
    """Collapse all whitespace (the source headers embed newlines) into single spaces."""
    return re.sub(r"\s+", " ", str(header)).strip()


def _promote_header(grid, first_cell_prefix, sheet):
    """The sheets carry bilingual banner rows above the real header; find the header row by its
    first cell's English prefix (case-insensitive) and return a DataFrame of the rows below it,
    with normalized column names."""
    prefix = first_cell_prefix.lower()
    for i in range(min(len(grid), 15)):
        if _norm(grid.iat[i, 0]).lower().startswith(prefix):
            frame = grid.iloc[i + 1:].copy()
            frame.columns = [_norm(c) for c in grid.iloc[i]]
            return frame.reset_index(drop=True)
    raise ValueError(f"Could not find the header row (first cell starting '{first_cell_prefix}') "
                     f"in sheet '{sheet}' -- has the workbook format changed?")


def _resolve_columns(frame, fields, sheet, optional=()):
    """Map canonical field names to actual column labels by English prefix (case-insensitive);
    a field's prefix may be a tuple of candidates, tried in order. Raise on any miss, except for a
    field in `optional`, which is simply left out of the result."""
    resolved = {}
    for field, prefixes in fields.items():
        candidates = (prefixes,) if isinstance(prefixes, str) else prefixes
        match = next((c for prefix in candidates for c in frame.columns
                     if str(c).lower().startswith(prefix.lower())), None)
        if match is None and field in optional:
            continue
        if match is None:
            raise ValueError(f"Sheet '{sheet}' is missing a column starting '{candidates[0]}' "
                             f"(for field '{field}') -- has the workbook format changed?")
        resolved[field] = match
    return resolved


def _text(value):
    if value is None or (isinstance(value, float) and pandas.isna(value)) or pandas.isna(value):
        return None
    text = str(value).strip()
    # Excel round-trips numeric ids like 3716630 as floats; keep them as clean digit strings.
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text or None


# Loose on purpose: uncertified NPS findings use the literal id "N/A*". Whitespace or absurd
# length is what marks a non-sample.
_SAMPLE_NUMBER_RE = re.compile(r"\S{1,50}")


def _sample_number(value):
    """A plausible sample id, or None. The sheets carry footnote rows below the data whose first
    cell is long bilingual prose -- anything with whitespace (or absurd length) is not a sample."""
    text = _text(value)
    if text is None or not _SAMPLE_NUMBER_RE.fullmatch(text):
        return None
    return text


def _flag(value):
    text = _text(value)
    if text is None:
        return None
    return {"Y": True, "N": False}.get(text.upper())


def _date(value):
    if value is None or pandas.isna(value):
        return None
    stamp = pandas.to_datetime(value, errors="coerce")
    return None if pandas.isna(stamp) else stamp.date()


def _float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if pandas.isna(number) else number


_NPS_PROVINCE_MAX = 50      # das_nps.province


def _plain(text):
    """Lower-cased, without accents: "Québec" -> "quebec"."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold().strip()


_PROVINCE_CODE_BY_NAME = {_plain(label): PROVINCE_CODES[slug] for slug, label in PROVINCE_LABELS.items()}


def _nps_province(value):
    """The NPS sheet's province as the samples sheets write theirs. The older files type it by
    hand: a full name ("Ontario", "Québec") becomes its two-letter code, each one in a list of
    several does, and anything else (a city, "ONT") stays as written. A value the column cannot
    hold is a refusal, so the file fails its check instead of its publish."""
    text = _text(value)
    if text is None:
        return None
    text = ", ".join(_PROVINCE_CODE_BY_NAME.get(_plain(part), part.strip()) for part in text.split(","))
    if len(text) > _NPS_PROVINCE_MAX:
        raise ValueError(f"Sheet 'NPS' has a province value longer than {_NPS_PROVINCE_MAX} characters: {text[:80]!r}")
    return text


def _chunked(values, size=1000):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _parse_workbook(path, legacy=False):
    """Read the four sheets we ingest and return canonical row dicts (plus per-sample drug hits).
    `legacy`: the file is from the legacy-layout months (see LEGACY_LAYOUT_ENDS), so the columns
    and the sheet that layout lacks may be absent; a drug code then carries no everyday name or
    class of its own."""
    wanted = ["DAS ID All", "DAS QUANT", "NPS", "Drug Id"]
    if legacy:
        present = set(pandas.ExcelFile(path, engine="calamine").sheet_names)
        wanted = [name for name in wanted if name in present or name not in _LEGACY_OPTIONAL_SHEETS]
    grids = pandas.read_excel(path, engine="calamine", header=None, sheet_name=wanted)

    # Drug Id lookup -----------------------------------------------------------------------------
    frame = _promote_header(grids["Drug Id"], "Drug Code", "Drug Id")
    cols = _resolve_columns(frame, _DRUG_ID_FIELDS, "Drug Id", optional=_LEGACY_OPTIONAL_DRUG_ID if legacy else ())
    drug_codes = {}
    for _, row in frame.iterrows():
        code = _text(row[cols["code"]])
        if code is None:
            continue
        drug_codes[code] = {field: _text(row[cols[field]]) for field in cols}
        drug_codes[code]["code"] = code

    # DAS ID All ---------------------------------------------------------------------------------
    frame = _promote_header(grids["DAS ID All"], "Sample #", "DAS ID All")
    cols = _resolve_columns(frame, _ID_ALL_FIELDS, "DAS ID All")
    drug_columns = []   # (position, column label)
    for column in frame.columns:
        match = _DRUG_POSITION_RE.match(str(column))
        if match:
            drug_columns.append((int(match.group(1)), column))
    if not drug_columns:
        raise ValueError("Sheet 'DAS ID All' has no 'Drug ID N' columns -- has the workbook format changed?")

    samples, sample_drugs = {}, {}   # keyed by sample_number; in-file duplicates keep the last row
    for _, row in frame.iterrows():
        sample_number = _sample_number(row[cols["sample_number"]])
        if sample_number is None:
            continue
        samples[sample_number] = {
            "sample_number": sample_number,
            "public_health": _flag(row[cols["public_health"]]),
            "contains_nps": _flag(row[cols["contains_nps"]]),
            "date_returned": _date(row[cols["date_returned"]]),
            "date_received": _date(row[cols["date_received"]]),
            "city": _text(row[cols["city"]]),
            "province": _text(row[cols["province"]]),
            "description": _text(row[cols["description"]]),
        }
        hits = []
        for position, column in drug_columns:
            code = _text(row[column])
            if code is not None:
                hits.append({"sample_number": sample_number, "position": position, "drug_code": code})
        sample_drugs[sample_number] = hits

    # DAS QUANT ----------------------------------------------------------------------------------
    frame = _promote_header(grids["DAS QUANT"], "Sample #", "DAS QUANT")
    cols = _resolve_columns(frame, _QUANT_FIELDS, "DAS QUANT")
    quant = []
    for _, row in frame.iterrows():
        sample_number = _sample_number(row[cols["sample_number"]])
        if sample_number is None:
            continue
        entry = {
            "sample_number": sample_number,
            "public_health": _flag(row[cols["public_health"]]),
            "date_returned": _date(row[cols["date_returned"]]),
            "date_received": _date(row[cols["date_received"]]),
            "city": _text(row[cols["city"]]),
            "province": _text(row[cols["province"]]),
            "description": _text(row[cols["description"]]),
            "drug_code": _text(row[cols["drug_code"]]),
            "quantity": _float(row[cols["quantity"]]),
            "units": _text(row[cols["units"]]),
        }
        if entry not in quant:   # exact-duplicate rows only; same sample+drug can recur (e.g. two units)
            quant.append(entry)

    # NPS ----------------------------------------------------------------------------------------
    nps = []
    if "NPS" not in grids:      # a legacy month from before the sheet existed
        return drug_codes, samples, sample_drugs, quant, nps
    frame = _promote_header(grids["NPS"], "Sample #", "NPS")
    cols = _resolve_columns(frame, _NPS_FIELDS, "NPS")
    for _, row in frame.iterrows():
        sample_number = _sample_number(row[cols["sample_number"]])
        if sample_number is None:
            continue
        entry = {
            "sample_number": sample_number,
            "drug_code": _text(row[cols["drug_code"]]),
            "substance_name": _text(row[cols["substance_name"]]),
            "other_name": _text(row[cols["other_name"]]),
            "province": _nps_province(row[cols["province"]]),
            "finding_date": _date(row[cols["finding_date"]]),
            "description": _text(row[cols["description"]]),
        }
        if entry not in nps:   # uncertified findings share sample "N/A*", so only exact dups collapse
            nps.append(entry)

    return drug_codes, samples, sample_drugs, quant, nps


def _upsert_das_source(db, DataSources, scraped, data_until, keep_dates=False):
    """Fetch/create the DAS DataSources row (same name the nationalDAS.json manifest uses, so
    define-visuals and ingest hit one row) and refresh its about/link/scrape-date fields.
    `keep_dates`: the file is history, so the dates the row already carries (the newest data) stay."""
    source = DataSources.query.filter_by(name=DAS_SOURCE_NAME).first() or DataSources(name=DAS_SOURCE_NAME)
    db.session.add(source)
    source.link = DAS_SOURCE_LINK
    source.about = DAS_ABOUT
    if keep_dates and source.data_until is not None:
        return
    source.last_updated = datetime.datetime.combine(scraped, datetime.time())
    source.data_until = datetime.datetime.combine(data_until, datetime.time())
    source.last_updated_str = scraped.strftime("%B %d, %Y")
    source.data_until_str = data_until.strftime("%B %d, %Y")


def clear_das_tables():
    """Delete every das_* fact row (drug codes stay -- they're a lookup, refreshed on ingest). No
    commit: the replay caller owns the transaction so the Explorer never sees empty tables."""
    from data_viz import db
    from data_viz.database.models import DasSamples, DasSampleDrugs, DasQuant, DasNps
    for model in (DasSampleDrugs, DasSamples, DasQuant, DasNps):
        model.query.delete(synchronize_session=False)


def build_order(versions):
    """The order to ingest several workbooks in when building the tables from nothing: the
    current-layout months oldest first, THEN the legacy-layout months (oldest first, each as
    history). A legacy month's own drug list has no everyday names, so it must go in after the
    lists that do: its samples then read "Cocaine", not a code."""
    return sorted(versions, key=lambda version: (legacy_layout(version[2]), version[2]))


def ingest_das(file=None):
    """Parse the DAS workbook(s) in output/ and rewrite their rows into the das_* tables, one
    transaction per file, in `build_order`.

    Idempotent per file: incoming sample numbers are deleted then re-inserted (das_sample_drugs
    follows das_samples via FK cascade) and quant/NPS rows are rewritten by source month, so
    overlapping months replace rather than duplicate."""
    for path, scraped, data_until in build_order(find_das_files(file)):
        ingest_das_file(path, scraped, data_until)


def stamp_das_source(scraped, data_until):
    """Set the DAS source's dates outright (no commit): the end of a replay, whose last file may
    have been history."""
    from data_viz import db
    from data_viz.database.models import DataSources
    _upsert_das_source(db, DataSources, scraped, data_until)


def ingest_das_file(path, scraped, data_until, commit=True, history=False):
    """Ingest a single DAS workbook file, optionally committing the transaction.

    When commit=False, uses db.session.flush() instead, leaving the transaction open for
    the caller to manage. This enables orchestration patterns where multiple files are
    ingested in a single transaction.

    `history`: the file is older than data already in the tables, so it fills in its own month and
    changes nothing a newer file said. A sample a newer month also lists keeps the newer record, a
    drug code the list already has keeps its names and class, and the source's dates stay where
    they are. A legacy-layout month is always history. Samples, quantitation and NPS rows end up
    the same whatever order history files arrive in; a drug code that no newer list has keeps the
    details of the first history file to list it."""
    from data_viz import db
    from data_viz.database.models import (DasDrugCodes, DasSamples, DasSampleDrugs, DasQuant,
                                          DasNps, DataSources)

    source_month = data_until.replace(day=1)
    legacy = legacy_layout(data_until)
    history = history or legacy
    print(f"Ingesting {os.path.basename(path)} (data until {data_until.isoformat()}"
          f"{', as history' if history else ''})...")

    drug_codes, samples, sample_drugs, quant, nps = _parse_workbook(path, legacy=legacy)

    kept_newer = 0
    if history:
        for chunk in _chunked(list(samples)):
            newer = db.session.query(DasSamples.sample_number).filter(
                DasSamples.sample_number.in_(chunk), DasSamples.source_month > source_month).all()
            for (sample_number,) in newer:
                del samples[sample_number], sample_drugs[sample_number]
                kept_newer += 1

    # Any code referenced by a sample sheet but absent from the lookup still needs a row for the FK;
    # a placeholder named after the code keeps the explorer readable until the lookup catches up.
    referenced = ({hit["drug_code"] for hits in sample_drugs.values() for hit in hits}
                  | {row["drug_code"] for row in quant if row["drug_code"]}
                  | {row["drug_code"] for row in nps if row["drug_code"]})
    for code in referenced - set(drug_codes):
        drug_codes[code] = {"code": code, "english_name": code}

    # The primary segment of the (possibly synonym-listing) english name is what users see.
    for code, entry in drug_codes.items():
        entry["display_name"] = (entry.get("english_name") or code).split(";")[0].strip()[:255] or code

    lookup = {code: entry["display_name"] for code, entry in drug_codes.items()}
    known = dict(db.session.query(DasDrugCodes.code, DasDrugCodes.display_name).all())
    if history:   # name a substance the way the list already does
        lookup.update({code: name for code, name in known.items() if name})
    for sample_number, hits in sample_drugs.items():
        samples[sample_number]["drugs_identified"] = (
            "; ".join(lookup[hit["drug_code"]] for hit in hits) or None)
    for row in list(samples.values()) + quant + nps:
        row["source_month"] = source_month

    try:
        # Drug code lookup: insert new codes, refresh existing ones in place (no deletes -- old
        # months' rows may reference codes that drop out of a later lookup sheet). History only
        # adds the codes nothing newer has listed.
        db.session.bulk_insert_mappings(
            DasDrugCodes, [e for c, e in drug_codes.items() if c not in known])
        if not history:
            db.session.bulk_update_mappings(
                DasDrugCodes, [e for c, e in drug_codes.items() if c in known])

        # Replace incoming samples (das_sample_drugs rows follow via the FK's ON DELETE CASCADE).
        for chunk in _chunked(samples.keys()):
            DasSamples.query.filter(DasSamples.sample_number.in_(chunk)).delete(synchronize_session=False)
        db.session.bulk_insert_mappings(DasSamples, list(samples.values()))
        db.session.bulk_insert_mappings(DasSampleDrugs,
                                        [hit for hits in sample_drugs.values() for hit in hits])

        # Quant/NPS have no reliable per-row key (uncertified NPS findings all share "N/A*"), so
        # each monthly file wholly owns its month: drop the month, insert the file's rows.
        DasQuant.query.filter(DasQuant.source_month == source_month).delete(synchronize_session=False)
        db.session.bulk_insert_mappings(DasQuant, quant)

        DasNps.query.filter(DasNps.source_month == source_month).delete(synchronize_session=False)
        db.session.bulk_insert_mappings(DasNps, nps)

        _upsert_das_source(db, DataSources, scraped, data_until, keep_dates=history)
        if commit:
            db.session.commit()
        else:
            db.session.flush()
    except Exception:
        # Fail loudly and leave the tables as they were -- a partial ingest would silently
        # misrepresent the month. With commit=False, the rollback aborts the caller's whole
        # transaction (e.g., a DAS replay), which is the intended behavior.
        db.session.rollback()
        raise

    print(f"  {len(samples)} samples ({sum(len(h) for h in sample_drugs.values())} drug hits), "
          f"{len(quant)} quantitation rows, {len(nps)} NPS rows, {len(drug_codes)} drug codes."
          + (f" {kept_newer} sample(s) left as a newer month has them." if kept_newer else ""))
