# Python Standard Library Dependencies
import os
import json
import contextlib
import contextvars
import datetime
import logging
import re
import unicodedata

# External Dependency Imports
import pandas

from data_viz.drugcheck_substances import (
    ANY_LABEL as _DRUGCHECK_ANY_LABEL,
    FTIR_COLS as _DRUGCHECK_FTIR_COLS,
    TOTAL_KEY as _DRUGCHECK_TOTAL_KEY,
    STRIP_COLS as _DRUGCHECK_STRIP_COLS,
    norm_substance as _norm_substance,
    found_substances_by_method as _drugcheck_found_substances_by_method,
    group_order as _drugcheck_group_order,
    reset_unmapped as _drugcheck_reset_unmapped,
    unmapped_tokens as _drugcheck_unmapped_tokens,
)

logger = logging.getLogger(__name__)

#######################################################################################
#                                        Notes:                                       #
# For now, these functions include the cleaning of the dataframes required to create  #
# the visualization. In the future, a big #TODO will be to remove this step and       #
# include it in either separate scripts that pass the data to a database after        #
# scraping, or directly in the scraping scripts themselves.                           #
#######################################################################################

# Where pull_data() and the BC Coroners reader look for source files. Defaults to the repo's output/
# (CLI/manual use); the scrape pipeline points it at a temp dir holding just the active versions of
# the sources a rebuild needs (data_scraping/orchestrator.py).
_DEFAULT_OUTPUT_DIR = os.path.join(os.path.abspath(os.path.dirname(os.path.dirname(__file__))), "output")
_OUTPUT_DIR = contextvars.ContextVar("generate_visuals_output_dir", default=_DEFAULT_OUTPUT_DIR)


def output_dir():
    return _OUTPUT_DIR.get()


@contextlib.contextmanager
def use_output_dir(path):
    token = _OUTPUT_DIR.set(path)
    try:
        yield path
    finally:
        _OUTPUT_DIR.reset(token)


# Helper function to pull data from the specified excel/csv file
def pull_data(data_source: list):
    sheets = {}
    for source in data_source:
        folder = output_dir()
        # Windows/WSL copies leave "<name>:Zone.Identifier" ADS artifacts beside the real file; they
        # match the same substring but ".xlsx:Zone" hits no extension case, so filter them out here.
        candidates = [f for f in os.listdir(folder) if not f.endswith("Zone.Identifier")]
        if any(source in file for file in candidates):
            file = [file for file in candidates if source in file][0]
            match file.split(".")[-1]:
                case "csv":
                    sheets[source] = {
                        "date_updated": datetime.datetime.strptime(file.split("_")[0], "%Y%m%d").strftime("%B %d, %Y"),
                        "data_until": datetime.datetime.strptime(file.split("_")[1], "%Y%m%d").strftime("%B %d, %Y") if len(file.split("_")) > 1 else None,
                        "dataframe": pandas.read_csv(os.path.join(folder, file))
                        }
                case "xlsx":
                    # Specific handling for ontario data (match the source name anywhere in the
                    # filename -- the convention is <scraped>_<data-until>_onODPRN.xlsx, so the
                    # source token isn't at a fixed split position).
                    # The harmonized drug-checking workbook is per-sample data with a real header
                    # row and sparse FTIR/strip columns -- the generic branch below (header
                    # promotion + dropna) would destroy it. Keyed by the source token so the
                    # return shape matches the csv branch the cleaner originally consumed.
                    if "drugChecking" in file:
                        sheets["drugChecking"] = {
                            "date_updated": datetime.datetime.strptime(file.split("_")[0], "%Y%m%d").strftime("%B %d, %Y"),
                            "data_until": datetime.datetime.strptime(file.split("_")[1], "%Y%m%d").strftime("%B %d, %Y"),
                            "dataframe": pandas.read_excel(os.path.join(folder, file), engine="calamine", sheet_name=0),
                            }
                    elif "onODPRN" in file:
                        dataframes = pandas.read_excel(os.path.join(folder, file), engine="calamine", sheet_name=None)
                        for name, dataframe in dataframes.items():
                            dataframe.set_flags(allows_duplicate_labels=False)
                            dataframe.dropna(axis=0, inplace=True)
                            sheets[name] = {
                                "date_updated": datetime.datetime.strptime(file.split("_")[0], "%Y%m%d").strftime("%B %d, %Y"),
                                "dataframe": dataframe
                                }
                    # Handling for other xlsx files
                    else:
                        dataframes = pandas.read_excel(os.path.join(folder, file), engine='calamine', sheet_name=None).values()
                        for dataframe in dataframes:
                            name = list(filter(lambda value: True if "Unnamed" not in value and value != "NaN" else False, dataframe.columns))[0]
                            dataframe.set_flags(allows_duplicate_labels=False)
                            dataframe.columns = dataframe.iloc[0]
                            dataframe.dropna(axis=0, inplace=True)
                            dataframe = dataframe.drop(dataframe.columns[[0]], axis=1).reset_index(drop=True)
                            if file.split("_")[1].isdigit():
                                try: # Try the full date format
                                    data_until = datetime.datetime.strptime(file.split("_")[1], "%Y%m%d").strftime("%B %d, %Y")
                                except ValueError: # If it fails, try the year only format
                                    data_until = datetime.datetime.strptime(file.split("_")[1], "%Y%m").strftime("%B, %Y")
                            else:
                                data_until = file.split("_")[0]
                            sheets[name] = {
                                "date_updated": datetime.datetime.strptime(file.split("_")[0], "%Y%m%d").strftime("%B %d, %Y"),
                                "data_until": data_until,
                                "dataframe": dataframe
                                }
        else:
            raise FileNotFoundError(f"Data source {source} not found in the output directory!")
    return sheets

# Helper function to pull the data from the provided source into a dataframe
# Use exact_match to determine if the seach should be looking for the exact title (ie, return a single, exact dataframe for each term)
# or if it should be looking for any dataframe that contains the term (ie, return all dataframes that contain the term)
def filter_data(data: dict, find_these: list, exact_match: bool = False):
    dataframes = []
    match exact_match:
        case True:
            for key in data.keys():
                if any(find_this.split(",")[0].lower().replace(" ", "") == key.split(",")[0].lower().replace(" ", "") for find_this in find_these):
                    dataframes.append(data[key])
        case False:
            for key in data.keys():
                if any(find_this.split(",")[0].lower().replace(" ", "") in key.split(",")[0].lower().replace(" ", "") for find_this in find_these):
                    data[key]["Name"] = key
                    dataframes.append(data[key])
    return dataframes


# The drug-checking feed is hand-entered across sites in English and French. The original CSV export
# lost its accents upstream (é/ï arrived as the U+FFFD replacement char "�" in drug names, a literal
# "?" in site names) while the harmonized Cycle-2 workbook carries them properly, so one drug/
# category shows up under several spellings. These maps fold every observed variant onto a
# single canonical label before grouping, so the treemap doesn't split a drug across near-duplicate
# nodes; anything unmapped falls through as its trimmed original (a new value surfaces rather than
# silently vanishing). Extend the maps as new spellings appear.
_DRUGCHECK_CATEGORY_CANON = {
    "dissociatifs": "Dissociatives",
    "Dissociative": "Dissociatives",
    "Sedatives/hypnotics": "Sedatives/Hypnotics",
    "substance inconnue": "Unknown drug",
    "opioïdes": "Opioids",
    "sédatifs/hypnotiques": "Sedatives/Hypnotics",
    "cannabinoïdes": "Cannabinoids",
    "hallucinogènes": "Hallucinogens",
    "autres substances": "Other substances",
    "Other": "Other substances",
    "Other drug": "Other substances",
    "Unknown Drug": "Unknown drug",
    "Unknown substance": "Unknown drug",
    "Unknown subtance": "Unknown drug",
    # a cascaded find-and-replace in the source multiplied the "/Hypnotics" suffix
    "Sedatives/Hypnotics/Hypnotics": "Sedatives/Hypnotics",
    "Sedatives/Hypnotics/Hypnotics/Hypnotics": "Sedatives/Hypnotics",
    "Sedatives/Hypnotics/Hypnotics/hypnotics": "Sedatives/Hypnotics",
    "Sedatives/Hypnotics/Hypnotics/hypnotiques": "Sedatives/Hypnotics",
    "Sédatif/hypnotiques": "Sedatives/Hypnotics",
    "Nitazene": "Opioids",
}
# Categories carrying no substance signal ("sans objet" == not applicable) -- drop these rows.
_DRUGCHECK_DROP_CATEGORIES = {"sans objet"}
_DRUGCHECK_DRUG_CANON = {
    "Coca�ne": "Cocaine",
    "Cocaïne": "Cocaine",
    "cocaine": "Cocaine",
    "Cocaine HCL": "Cocaine",
    "crack": "Crack",
    "Cocaine Base (crack)": "Crack",
    "Crack (coca�ne base)": "Crack",
    "Crack (cocaïne base)": "Crack",
    "Cocaine base": "Crack",
    "Cocane base": "Crack",
    "K�tamine": "Ketamine",
    "Kétamine": "Ketamine",
    "Benzodiaz�pine": "Benzodiazepine",
    "Benzodiazepene": "Benzodiazepine",
    "Dextroamph�tamine": "Dextroamphetamine",
    "Dextroamphétamine": "Dextroamphetamine",
    "Magn�sium": "Magnesium",
    "Magnésium": "Magnesium",
    "MDMA - (3,4-Methylenedioxymethamphetamine)": "MDMA",
    "MDA - (3,4-Methylenedioxyamphetamine)": "MDA",
    "Probiotique": "Probiotic",
    "Substance inconnue": "Unknown",
    "substance inconnue": "Unknown",
    "Unknown substance": "Unknown",
    "Unknown Stimulant": "Unknown stimulant",
    "speed": "Speed",
    "Cocaine freebase": "Crack",
    "Cocaïne freebase": "Crack",
    "Methamphetemine": "Methamphetamine",
    "amphétamine": "Amphetamine",
    "Inconnu": "Unknown",
    "Inconnue": "Unknown",
    "Unknown Drug": "Unknown",
    "Unknown subtance": "Unknown",
    "Crack (Cocaine base)": "Crack",
    "Crack (Cocaine basée)": "Crack",
    "Freebase cocaine": "Crack",
    "Cocaine (sel)": "Cocaine",
    "Amphétamine": "Amphetamine",
    "Amphetamines": "Amphetamine",
    "Benzodiazépine": "Benzodiazepine",
    "Ketamie": "Ketamine",
    "Metamphetamine": "Methamphetamine",
    "MethAmphetamine": "Methamphetamine",
    "Métamphetamine": "Methamphetamine",
    "Médétomidine": "Medetomidine",
    "DextroAmphetamine": "Dextroamphetamine",
    "Lisdexamphetamine": "Lisdexamfetamine",
    "lisdexamfétamine (vyvanse)": "Lisdexamfetamine",
    "Complément alimentaire": "Dietary supplement",
}
# --- Sites: never published, and one withheld altogether ------------------------------------
#
# No drug-checking fact is keyed by site. A site-level figure is small enough to point at the
# people who brought the samples in, so every chart's facts are added up per PROVINCE here, on the
# server: the site/organization name is read only to decide whether a row is counted, and never
# reaches DataPoints, the province API or the browser. (Until 2026-12 the facts were keyed
# "Province||Site" and the charts offered a Site filter; _DRUGCHECK_SITE_GEO_PATTERN is how a
# rebuild finds and deletes those old rows.)
#
# A site whose name contains one of these fragments is left out of every chart: its rows are
# dropped in _drugcheck_load before anything is counted. Today that is the Nēwo Yōtina Friendship
# Centre (Saskatchewan): it is Indigenous data, and how it may be held and shown is still being
# discussed with its owners. Matched on a fragment of the accent-less, lower-cased name, not the
# exact spelling, because the name has already arrived three ways ("Nēwo Yōtina", "Nïwo Yëtina",
# the CSV export's "N?wo Y?tina") and a fourth must not slip through. Lifting this is a reviewed
# code change. The rows are still in the uploaded workbook itself (the archive, and Compare /
# Download on the Data Updates page).
_DRUGCHECK_WITHHELD_SITE_FRAGMENTS = ("friendship centre", "friendship center")
_DRUGCHECK_SITE_GEO_PATTERN = "%||%"


def _drugcheck_site_withheld(site):
    """True when a Site/Organization cell names a site that is left out of every chart."""
    if not isinstance(site, str):
        return False
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", site) if not unicodedata.combining(ch))
    plain = " ".join(plain.casefold().split())
    return any(fragment in plain for fragment in _DRUGCHECK_WITHHELD_SITE_FRAGMENTS)


def _drugcheck_drop_withheld_sites(df):
    """The frame without the rows of a withheld site (see _DRUGCHECK_WITHHELD_SITE_FRAGMENTS)."""
    withheld = df["Site/Organization"].map(_drugcheck_site_withheld)
    if withheld.any():
        print(f"  ! {int(withheld.sum())} drugChecking row(s) left out: the site is withheld "
              f"from every chart")
    return df[~withheld].copy()

# --- Expected-vs-actual classification (the stacked horizontal bar visual) -------------------
#
# Each checked sample is classified against the drug the submitter expected:
#   expected_only  -- expected substance found, no other noteworthy substances detected
#   expected_plus  -- expected substance found, plus >=1 other noteworthy substance
#   not_expected   -- expected substance not found in any FTIR or strip test
# Samples whose expected drug isn't one of the seven charted targets, or that carry no usable
# test result (no FTIR identification and every strip Not done/Not available), are excluded.
# All substance-name lookups go through _norm_substance(), so the sets below hold accent-less,
# lowercase, alphanumeric-only tokens covering every observed spelling/salt-form variant.

_DRUGCHECK_STRIP_VOCAB = {"Positive", "Negative", "Not done", "Not available"}
# Strip readings arrive in both languages and occasionally padded ("Résultat Negative"); the
# classifier compares against the English vocabulary, so _drugcheck_load folds them first.
_DRUGCHECK_STRIP_READING_CANON = {
    "Positif": "Positive", "Négatif": "Negative", "Résultat Negative": "Negative",
    "Non réalisé": "Not done",
}
# _DRUGCHECK_STRIP_COLS / _DRUGCHECK_FTIR_COLS / _norm_substance are shared with the found-substance
# extractor and live in data_viz.drugcheck_substances (imported above under these names).

_FENTANYL_FAMILY = {
    "fentanyl", "fentanylanalogue", "parafluorofentanyl", "paraflurofentanyl",
    "orthofluorofentanyl", "orthoflurofentanyl", "orthomethylfentanyl",
    "fentanylhcl", "parafluorofentanylhcl", "acetylfentanyl", "acetylfentanylbase",
}

# Normalized "Expected Drug (1)" -> chart row. Anything unmapped is excluded from this visual
# (deliberately including "speed" -- it usually denotes amphetamine, not methamphetamine).
_DRUGCHECK_TARGET_CANON = {
    "ketamine": "Ketamine",
    "mdma": "MDMA",
    "mdma34methylenedioxymethamphetamine": "MDMA",
    "methamphetamine": "Methamphetamine",
    "cocaine": "Cocaine",
    "cocainehcl": "Cocaine",
    "crack": "Crack cocaine",
    "cocainebase": "Crack cocaine",
    "cocanebase": "Crack cocaine",
    "cocainefreebase": "Crack cocaine",
    "freebasecocaine": "Crack cocaine",
    "crackcocainebasee": "Crack cocaine",
    "cocainesel": "Cocaine",
    "metamphetamine": "Methamphetamine",
    "methamphetemine": "Methamphetamine",
    "ketamie": "Ketamine",
    "cocainebasecrack": "Crack cocaine",
    "crackcocainebase": "Crack cocaine",
    "heroin": "Heroin",
    "fentanyl": "Fentanyl",
}

# Target -> normalized FTIR names that count as "the expected substance was found". Cocaine and
# crack match strictly by salt form (powder vs base); a bare "Cocaine" identification is
# form-ambiguous and counts for both.
_DRUGCHECK_FTIR_MATCH = {
    "Ketamine": {"ketamine", "ketaminehcl", "ketaminehci"},
    "MDMA": {"mdma", "mdmahcl", "mdmahci", "mdma34methylenedioxymethamphetamine"},
    "Methamphetamine": {
        "methamphetamine", "methamphetaminehcl", "methylamphetamine",
        "methylamphetaminehcl", "methylamphetemine", "methylampheteminehcl",
        "uncertainmethamphetamine", "metamphetamine", "metamphetaminehcl",
        "methamphetemine", "methampheteminehcl",
    },
    "Cocaine": {"cocaine", "cocainehcl", "cocainehci"},
    "Crack cocaine": {
        "cocaine", "cocainefreebase", "cocainebase", "cocainebasecrack",
        "crackcocaine", "cocanebase",
    },
    "Heroin": {"heroin", "heroine", "heroinbase", "heroinhcl", "heroinehcl"},
    "Fentanyl": set(_FENTANYL_FAMILY),
}

# Normalized FTIR name -> noteworthy-substance family (benzodiazepines, xylazine, medetomidine,
# nitazenes, high-potency opioids, fentanyl -- substances of public health concern).
_DRUGCHECK_NOTEWORTHY_FTIR = {
    **{name: "fentanyl" for name in _FENTANYL_FAMILY},
    "carfentanil": "high_potency_opioid",
    "carfentanilhcl": "high_potency_opioid",
    "etonitazepine": "nitazene",
    "alprazolam": "benzo",
    "aplrazolam": "benzo",
    "bromazolam": "benzo",
    "clonazolam": "benzo",
    "desalkylgidazepam": "benzo",
    "desalkygidazepam": "benzo",
    "ethylbromazolam": "benzo",
    "clobromazolam": "benzo",
    "ethylflualprazolam": "benzo",
    "ethylfualprazolam": "benzo",
    "deschloroetizolam": "benzo",
    "etizolam": "benzo",
    "flubromazepam": "benzo",
    "xylazine": "xylazine",
    "medetomidine": "medetomidine",
    "dexmedetomidine": "medetomidine",
}
_DRUGCHECK_NOTEWORTHY_STRIPS = {
    "Fentanyl test strip": "fentanyl",
    "Benzodiazepine test strip": "benzo",
    "Nitazene test strip": "nitazene",
    "Xylazine test strip": "xylazine",
    "Medetomidine test strip": "medetomidine",
}
# Strips that directly detect a charted target (a Positive counts as "expected found").
_DRUGCHECK_DEDICATED_STRIP = {"Fentanyl": "Fentanyl test strip", "MDMA": "MDMA Test strip"}
# Families that ARE the expected drug for a target -- never counted as a "noteworthy other"
# (expecting fentanyl and finding fentanyl is a match, not an adulterant).
_DRUGCHECK_EXPECTED_FAMILY = {"Fentanyl": {"fentanyl"}}
# FTIR entries that identify nothing -- ignored entirely.
_DRUGCHECK_FTIR_INCONCLUSIVE = {"inconclusive", "nonconcluant", "uncertainmatch", "matchincertain", "other"}
_DRUGCHECK_OUTCOMES = ("expected_only", "expected_plus", "not_expected")


def _drugcheck_repair_shifted(df):
    """Repair the Cycle-1 rows whose cells were exported two columns left of their headers (strip
    vocab sitting in "Expected Drug (2)", FTIR names polluting the MDMA/Medetomidine strip
    columns). Detected rows get every cell from "Expected Drug (2)" onward shifted right by two,
    with the two vacated expected-drug-2 columns nulled. Must run before any strip/FTIR logic."""
    if "Expected Drug (2)" not in df.columns:
        return df
    df = df.copy()
    cols = list(df.columns)
    start = cols.index("Expected Drug (2)")
    mask = df["Expected Drug (2)"].astype(str).str.strip().isin(_DRUGCHECK_STRIP_VOCAB)
    if mask.any():
        df.loc[mask, cols[start + 2:]] = df.loc[mask, cols[start:len(cols) - 2]].to_numpy()
        df.loc[mask, [cols[start], cols[start + 1]]] = None
    return df


def classify_drugcheck_sample(row):
    """Classify one checked sample (a mapping of column -> cell) as (target, outcome), or None if
    it's excluded (expected drug not charted, or no test capable of detecting it was run)."""
    target = _DRUGCHECK_TARGET_CANON.get(_norm_substance(row.get("Expected Drug (1)")))
    if target is None:
        return None

    ftir = {name for col in _DRUGCHECK_FTIR_COLS
            for name in [_norm_substance(row.get(col))] if name}
    ftir -= _DRUGCHECK_FTIR_INCONCLUSIVE
    strips = {col: str(row.get(col)).strip() for col in _DRUGCHECK_STRIP_COLS}

    # A sample stays in the denominator only when a test capable of DETECTING the expected drug
    # ran: any conclusive FTIR identification (FTIR sees every target), or the target's own strip.
    # An adulterant strip alone (e.g. a benzo strip on an expected-cocaine sample) says nothing
    # about the expected drug, so counting it as "not_expected" would inflate the red segment.
    dedicated = _DRUGCHECK_DEDICATED_STRIP.get(target)
    tested = bool(ftir) or (dedicated is not None
                            and strips.get(dedicated) in ("Positive", "Negative"))
    if not tested:
        return None   # no test could have found the expected drug -- excluded

    found = bool(ftir & _DRUGCHECK_FTIR_MATCH.get(target, set()))
    if dedicated and strips.get(dedicated) == "Positive":
        found = True
    if not found:
        return target, "not_expected"

    others = {_DRUGCHECK_NOTEWORTHY_FTIR[name] for name in ftir if name in _DRUGCHECK_NOTEWORTHY_FTIR}
    others |= {family for col, family in _DRUGCHECK_NOTEWORTHY_STRIPS.items()
               if strips.get(col) == "Positive"}
    others -= _DRUGCHECK_EXPECTED_FAMILY.get(target, set())
    return target, ("expected_plus" if others else "expected_only")


# Every export generation's header spelling -> the internal column name the rest of this module
# speaks (see _drugcheck_load). Renaming an absent column is a no-op, so generations coexist here.
# Also read by the drugChecking file contract (data_scraping/registry.py, through
# normalize_drugcheck_headers) so upload validation checks the names the cleaner actually needs.
DRUGCHECK_COLUMN_RENAMES = {
    "Drug Category (1)": "Expected Drug Category (1)",
    "Expected Drug 1": "Expected Drug (1)",
    "Drug Category 1": "Expected Drug Category (1)",
    "Expected Drug 2": "Expected Drug (2)",
    "Drug Category 2": "Expected Drug Category (2)",
    "FTIR 1": "FTIR (1)", "FTIR 2": "FTIR (2)", "FTIR 3": "FTIR (3)",
    "FTIR 4": "FTIR (4)", "FTIR 5": "FTIR (5)",
    # the category beside each FTIR identification (read by the found-substance fallback)
    **{f"FTIR {i} Drug Category": f"FTIR ({i}) Drug Category" for i in range(1, 6)},
    **{f"FTIR ({i}.1) drug category": f"FTIR ({i}) Drug Category" for i in range(1, 6)},
    "Fentanyl Test Strip": "Fentanyl test strip",
    "Benzodiazepine Test Strip": "Benzodiazepine test strip",
    "Nitazene Test Strip": "Nitazene test strip",
    "Xylazine Test Strip": "Xylazine test strip",
    "MDMA Test Strip": "MDMA Test strip",
    "Medetomidine Test Strip": "Medetomidine test strip",
}


def normalize_drugcheck_headers(df):
    df = df.copy()
    df.columns = df.columns.str.strip().str.replace(r"\s+", " ", regex=True)
    return df.rename(columns=DRUGCHECK_COLUMN_RENAMES)


def _drugcheck_load():
    """Pull the harmonized drug-checking workbook and return (pulled, df) with every fix both
    drug-checking visuals depend on already applied: normalized headers (with the Cycle-2
    "Drug Category (1)" rename folded back to the original "Expected Drug Category (1)"), every
    string cell trimmed, the shifted Cycle-1 rows repaired, the rows of a withheld site dropped
    (after the shift repair, so the site cell is the real one), provinces canonicalized, and a
    "YYYY-MM" `_month` key parsed from the mixed string/datetime "Visit Date" cells."""
    pulled = pull_data(["drugChecking"])["drugChecking"]
    # The raw headers carry stray leading/trailing and double spaces (e.g. "Visit Date ",
    # "Drug Category  (1)"); normalize_drugcheck_headers() cleans whitespace and folds each export
    # cycle's spelling onto the internal names the rest of this module speaks.
    df = normalize_drugcheck_headers(pulled["dataframe"])
    df = df.map(lambda cell: cell.strip() if isinstance(cell, str) else cell)
    df = _drugcheck_repair_shifted(df)
    df = _drugcheck_canon_strip_readings(df)
    df = _drugcheck_drop_withheld_sites(df)
    # Province arrives both abbreviated and spelled out; canonicalize known abbreviations so the
    # Province dropdown groups them as one (extend this map as new provinces appear).
    df["Province"] = df["Province"].replace({"Sask": "Saskatchewan"})
    # Month grain matches the BC treemap (client derives year/seasonal/all-time buckets).
    df["_month"] = _drugcheck_months(df["Visit Date"])
    return pulled, df


def _drugcheck_canon_strip_readings(df):
    """Fold the French / padded strip readings onto the English vocabulary (see
    _DRUGCHECK_STRIP_READING_CANON). Runs after the shift repair so it sees the real strip cells."""
    cols = [col for col in _DRUGCHECK_STRIP_COLS if col in df.columns]
    if cols:
        df = df.copy()
        df[cols] = df[cols].replace(_DRUGCHECK_STRIP_READING_CANON)
    return df


def _drugcheck_months(visit_dates):
    """Parse the mixed string/datetime Visit Date cells into "YYYY-MM" keys. format='mixed' infers
    per cell, so a malformed hand-entered value can parse to a wildly wrong date instead of
    failing -- clamp to a plausible window (program data starts 2019; nothing runs a month past
    today) rather than charting it. Out-of-window and unparseable cells become NaN, which the
    emitters' _month.notna() filters drop."""
    parsed = pandas.to_datetime(visit_dates, format="mixed", errors="coerce")
    lower = pandas.Timestamp("2019-01-01")
    upper = pandas.Timestamp.now() + pandas.Timedelta(days=31)
    implausible = parsed.notna() & ((parsed < lower) | (parsed > upper))
    if implausible.any():
        print(f"  ! {int(implausible.sum())} drugChecking row(s) dropped: Visit Date outside "
              f"{lower.date()}..{upper.date()}")
        parsed[implausible] = pandas.NaT
    return parsed.dt.strftime("%Y-%m")


def _emit_drugcheck_treemap(v, df):
    # Drop rows missing any grouping key first (so the replaces below never hit NaN), then
    # canonicalize the label columns onto their stable forms (see the maps above). The
    # "sans objet" rows are dropped outright -- they carry no substance to place in the tree.
    # A row with no site is still dropped, as it always was: it cannot be told apart from a
    # withheld site's, and the counts stay what they were when the facts were keyed by site.
    df = df.dropna(
        subset=["Site/Organization", "Province", "Expected Drug Category (1)", "Expected Drug (1)"]).copy()
    df = df[~df["Expected Drug Category (1)"].isin(_DRUGCHECK_DROP_CATEGORIES)]
    df["Expected Drug Category (1)"] = df["Expected Drug Category (1)"].replace(_DRUGCHECK_CATEGORY_CANON)
    df["Expected Drug (1)"] = df["Expected Drug (1)"].replace(_DRUGCHECK_DRUG_CANON)
    df = df[df["_month"].notna()]
    # One geo level, the province (manifest geo_levels=["Province"]); never the site (see "Sites"
    # above). Types (metric/geo_type/dimension*) come from the Visuals row via the writer --
    # cleaning only supplies values.
    counts = df.groupby(["Province", "_month", "Expected Drug Category (1)", "Expected Drug (1)"]).size()
    for (prov, month, category, drug), n in counts.items():
        v.fact(prov, month, int(n), dimension=category, dimension2=drug, time_frame_type="month")


def _emit_drugcheck_expected_actual(v, df):
    # Per-sample expected-vs-actual classification (see classify_drugcheck_sample); emits counts
    # keyed by (province, month, expected drug, outcome). Missing outcomes are simply absent
    # -- the client treats them as zero.
    df = df.dropna(subset=["Site/Organization", "Province", "Expected Drug (1)"]).copy()
    df = df[df["_month"].notna()]
    counts = {}
    for row in df.to_dict("records"):
        classified = classify_drugcheck_sample(row)
        if classified is None:
            continue
        target, outcome = classified
        key = (row["Province"], row["_month"], target, outcome)
        counts[key] = counts.get(key, 0) + 1
    for (geo, month, target, outcome), n in counts.items():
        v.fact(geo, month, n, dimension=target, dimension2=outcome, time_frame_type="month")


# The found-substance visual's sentinel dimension2 keys (_DRUGCHECK_TOTAL_KEY / _DRUGCHECK_ANY_LABEL)
# are owned by drugcheck_substances, whose loader refuses a crosswalk label that contains "|" or
# equals a sentinel, so real "<group>|<label>" keys can't collide with them.


def _emit_drugcheck_found_substances(v, df):
    """"What's in the Sample?": per (province, period, expected drug) the number of samples
    checked ("__total__"), the number containing ANY substance of each crosswalk group
    ("<group>|__any__" -- a sample with two benzos counts once), the number containing each
    substance ("<group>|<label>") and, per detection method, the number in which that method found
    it ("<group>|<label>|ftir" / "<group>|<label>|strip" -- a sample both methods found counts in
    both, so the client shows them as a breakdown, never a sum). Emitted at month AND quarter grain
    (the manifest declares both; the client computes percentages from these counts after summing
    the selected geos)."""
    df = df.dropna(subset=["Site/Organization", "Province", "Expected Drug (1)"]).copy()
    df = df[df["_month"].notna()]
    df["Expected Drug (1)"] = df["Expected Drug (1)"].replace(_DRUGCHECK_DRUG_CANON)
    counts = {}   # (geo, period, grain, expected, key) -> n samples

    def bump(geo, period, grain, expected, key):
        k = (geo, period, grain, expected, key)
        counts[k] = counts.get(k, 0) + 1

    for row in df.to_dict("records"):
        geo = row["Province"]
        expected = row["Expected Drug (1)"]
        by_method = _drugcheck_found_substances_by_method(row)
        found = {(group, label) for group, label, _ in by_method}
        groups = {group for group, _ in found}
        for grain, period in (("month", row["_month"]), ("quarter", _quarter_of(row["_month"]))):
            bump(geo, period, grain, expected, _DRUGCHECK_TOTAL_KEY)
            for group in groups:
                bump(geo, period, grain, expected, f"{group}|{_DRUGCHECK_ANY_LABEL}")
            for group, label in found:
                bump(geo, period, grain, expected, f"{group}|{label}")
            for group, label, method in by_method:
                bump(geo, period, grain, expected, f"{group}|{label}|{method}")
    for (geo, period, grain, expected, key), n in counts.items():
        v.fact(geo, period, n, dimension=expected, dimension2=key, time_frame_type=grain)
    # Group order + labels come from the crosswalk (single source); the client reads this option.
    v.options({"found_groups": _drugcheck_group_order()})


def v1_drugchecking_export_clean(writer, province):
    # Pan-Canadian drug-checking harmonized data: one row per checked sample, spanning provinces.
    # New-style cleaner -- emits straight to the writer, no intermediate block dict. `province` is
    # the target scope key ("canada"); the per-sample Province is each fact's geo. Three
    # visuals share one load: the category_treemap (Category -> Expected Drug), the
    # expected-vs-actual stacked bar and the found-substance trend lines; each is skipped
    # independently if undefined (the writer already warned -- run `define-visuals`). Every one
    # claims the old site-keyed facts for deletion (retire_geos_like), so a rebuild leaves no
    # "Province||Site" row behind, whichever of the three are defined.
    pulled, df = _drugcheck_load()
    source = {
        "name": "Pan-Canadian Drug Checking Data Harmonization",
        "about": """
This data is collected by individual organizations across Canada, and provided to the CCSA working towards the goal of data harmonization across drug checking sites.

To find out more about drug checking, and the CCSA's Drug Checking working group, please visit the link below:
        """,
        "link": "https://www.ccsa.ca/en/data-trends/drug-checking",
        "last_updated": pulled["date_updated"],
        "data_until": pulled["data_until"],
    }
    v_treemap = writer.visual(province, "checked_samples_by_expected_drug")
    if v_treemap is not None:
        v_treemap.use_source(source)
        v_treemap.retire_geos_like(_DRUGCHECK_SITE_GEO_PATTERN)
        _emit_drugcheck_treemap(v_treemap, df)
    v_expected = writer.visual(province, "expected_vs_actual_samples")
    if v_expected is not None:
        v_expected.use_source(source)
        v_expected.retire_geos_like(_DRUGCHECK_SITE_GEO_PATTERN)   # set-deduped with the treemap's claims
        _emit_drugcheck_expected_actual(v_expected, df)
    v_found = writer.visual(province, "substances_found_by_expected_drug")
    if v_found is not None:
        v_found.use_source(source)
        v_found.retire_geos_like(_DRUGCHECK_SITE_GEO_PATTERN)
        _drugcheck_reset_unmapped()
        _emit_drugcheck_found_substances(v_found, df)
        unmapped = _drugcheck_unmapped_tokens()
        if unmapped:
            # A spelling the crosswalk doesn't list: it charted under its raw label in the group the
            # source's own category implies (or was dropped when that category was unusable). Add
            # it to app_config/drugcheck_found_groups.json so it merges with its siblings.
            print(f"  ! {len(unmapped)} unmapped FTIR spelling(s) in drugChecking -- add to "
                  f"app_config/drugcheck_found_groups.json:")
            for token, info in sorted(unmapped.items()):
                where = info["group"] or "DROPPED"
                print(f"      {info['raw']!r} (category {info['category']!r}) -> {where}")


_BCCSU_GRAINS = ("year", "quarter", "month")


def _period_keys(visit_dates, grain):
    """Visit Date cells -> a Series of period keys at `grain`: "2025", "2025-Q2" or "2025-04".
    Unparseable dates become NaN (callers drop them)."""
    if grain not in _BCCSU_GRAINS:
        raise ValueError(f"Unknown grain: {grain!r}")
    parsed = pandas.to_datetime(visit_dates, errors="coerce")
    if grain == "year":
        return parsed.dt.strftime("%Y")
    months = parsed.dt.strftime("%Y-%m")
    if grain == "month":
        return months
    return months.map(lambda key: _quarter_of(key) if isinstance(key, str) else key)


def _bccsu_buckets(df, grain):
    """Split the visit frame into {period key: sub-frame} at `grain`, oldest period first. Rows with
    an unparseable Visit Date fall in no bucket."""
    keys = _period_keys(df["Visit Date"], grain)
    return {period: df[keys == period] for period in sorted(keys.dropna().unique())}


def v1_BCCSU_export_clean(writer, province):
    # BC Centre for Substance Use drug-checking data: one row per voluntarily submitted sample.
    # New-style cleaner -- emits the line charts (ids keep their historical `_by_year` suffix, but each
    # carries year, quarter and month facts) straight to the writer, no intermediate block dict. The re-scraped feed dropped its Health Authority / Site columns, so the former
    # geographic map / pie / regional drill chain and the site treemap are gone (pruned from the
    # manifest); only these province-level series remain. Types (metric/dimension*) come from each
    # Visuals row via the writer -- cleaning supplies values only.
    pulled = pull_data(["bcDrugSense"])["bcDrugSense"]
    df = pulled["dataframe"].copy()
    # Bucket the visits by year, quarter and month ("Visit Date" is YYYY-MM-DD); rows we can't date
    # drop out, and only periods actually present are iterated (no divide-by-zero on an empty one).
    # Percentages are recomputed per bucket from that bucket's own total -- never summed up a grain.
    buckets_by_grain = {grain: _bccsu_buckets(df, grain) for grain in _BCCSU_GRAINS}

    source = {
        "name": "British Columbia Centre for Substance Use (BCCSU)",
        "about": """
This data is collected from the British Columbia Centre on Substance Use (BCCSU) and is based on voluntary drug testing results.The data is collected from samples provided by individuals and organizations in British Columbia.The data is collected to help inform the public about the drug supply in British Columbia and to help inform harm reduction strategies.Please note that this data is not representative of the entire illicit drug supply in British Columbia,but rather provides a snapshot of the drug supply based on voluntary submissions.

For more information visit the BCCSU's Drug Sense website by clicking the button below:
        """,
        "link": "https://drugsense.bccsu.ubc.ca/",
        "last_updated": pulled["date_updated"],
        "data_until": pulled["data_until"],
    }
    geo = PROVINCE_DISPLAY[province]

    def emit_all(v, emit):
        for grain, buckets in buckets_by_grain.items():
            for period, period_df in buckets.items():
                emit(v, period, period_df, grain)

    # ----- Drug Supply (per year / quarter / month): sample counts/rates per drug Category -----
    categories = df["Category"].dropna().unique()

    def drug_supply(v, period, period_df, grain):
        total = len(period_df)
        for category in categories:
            count = int((period_df["Category"] == category).sum())
            v.fact(geo, period, count, dimension2=category, time_frame_type=grain)
            v.fact(geo, period, round(count / total * 100, 2) if total else 0,
                   data_type="rates", dimension2=category, time_frame_type=grain)
        v.additional(geo, period, "Total Samples", total, time_frame_type=grain)

    v = writer.visual(province, "drug_supply_by_year")
    if v is not None:
        v.use_source(source)
        emit_all(v, drug_supply)

    # ----- Presence of Fentanyl, Benzodiazepines and Medetomidine per period (test strips) -----
    strips = {
        "Fentanyl": "Fentanyl Strip",
        "Benzodiazepines": "Benzo Strip",
        "Medetomidine": "Medetomidine Strip",
    }

    def strip_positives(v, period, period_df, grain):
        total = len(period_df)
        for label, column in strips.items():
            count = int((period_df[column] == "Pos").sum())
            v.fact(geo, period, count, dimension2=label, time_frame_type=grain)
            v.fact(geo, period, round(count / total * 100, 2) if total else 0,
                   data_type="rates", dimension2=label, time_frame_type=grain)
        v.additional(geo, period, "Total Samples", total, time_frame_type=grain)

    v = writer.visual(province, "fent_benz_by_year")
    if v is not None:
        v.use_source(source)
        emit_all(v, strip_positives)

    # ----- Presence of Opioid Types per period (parsed from the Spectrometer column) -----
    opioid_categories = ["Codeine", "Fentanyl", "Heroin", "Hydrocodone", "Hydromorphone",
                         "Methadone", "Morphine", "Oxycodone", "Buprenorphine"]

    def opioid_types(v, period, period_df, grain):
        opioid_df = period_df[period_df["Category"] == "Opioid"].fillna("No Data")
        opioid_total = len(opioid_df)
        for opioid in opioid_categories:
            count = int(opioid_df["Spectrometer"].str.contains(opioid, case=False).sum())
            v.fact(geo, period, count, dimension2=opioid, time_frame_type=grain)
            v.fact(geo, period, round(count / opioid_total * 100, 2) if opioid_total else 0,
                   data_type="rates", dimension2=opioid, time_frame_type=grain)
        v.additional(geo, period, "Total Opioid Samples", opioid_total, time_frame_type=grain)
        v.additional(geo, period, "Total Samples", len(period_df), time_frame_type=grain)

    v = writer.visual(province, "opioid_types_by_year")
    if v is not None:
        v.use_source(source)
        emit_all(v, opioid_types)


# --------------------------------------------------------------------------------------- #
# BC Coroners Service -- direct-write cleaner (yearly + monthly/quarterly grains).
# --------------------------------------------------------------------------------------- #

# Health authorities in heatmap/menu order, as they appear in the HA_Name column / sheet titles.
_BC_HEALTH_AUTHORITIES = ["Interior", "Fraser", "Vancouver Coastal", "Island", "Northern", "British Columbia"]

_BCCS_ABOUT = """
This data has been collected by the British Columbia Coroners Service (BCCS),and is based on toxicology reports from individuals who have died in British Columbia where the cause of death was determined to be unregulated drugs and/or drugs sold illicitly,and does not include deaths related to an individuals prescribed drugs,or intentional deaths due to toxicity.The data is updated monthly by the BCCS.

For more information,visit the BCCS website by clicking the button below:
        """
_BCCS_LINK = "https://app.powerbi.com/view?r=eyJrIjoiNjhiYjgxYzUtYjIyOC00ZGQ2LThhMzEtOWU5Y2Q4YWI0OTc5IiwidCI6IjZmZGI1MjAwLTNkMGQtNGE4YS1iMDM2LWQzNjg1ZTM1OWFkYyJ9"


def _coroners_clean_cell(value):
    """A coroners cell -> a reported number (including a genuine 0), or None for a blank / non-numeric
    cell. The workbook has no suppression marker; a blank inside a period column that reports other
    rows is a 0 the dashboard leaves empty, and _coroners_frames_from_sheets fills those in before any
    cleaning, so a None that reaches a cleaner means the whole period is unreported (a gap)."""
    if isinstance(value, str):
        text = value.replace("\xa0", "").replace("%", "").strip()
        if text == "":
            return None
        try:
            return float(text)
        except ValueError:
            return None
    if value is None or (isinstance(value, float) and pandas.isna(value)):
        return None
    return value


def _emit_fact(visual, geo, time_frame, value, **kw):
    """Write a fact unless `value` is None (not reported -> a true gap / no row). Reported numbers
    (incl 0) and the SUPPRESSED sentinel pass through. Shared by the direct-write cleaners."""
    if value is not None:
        visual.fact(geo, time_frame, value, **kw)


_MONTH_NAMES = ["january", "february", "march", "april", "may", "june",
                "july", "august", "september", "october", "november", "december"]
# Full names, their 3-letter abbreviations and "sept" -- exact matches only (no prefix matching, so a
# category header like "2023 Marginal" is not read as March).
_MONTH_NUMBERS = {**{name: i for i, name in enumerate(_MONTH_NAMES, start=1)},
                  **{name[:3]: i for i, name in enumerate(_MONTH_NAMES, start=1)}, "sept": 9}


def _coroners_month_key(text):
    """A coroners monthly column header ('2025 Apr', non-breaking spaces possible) -> the canonical
    month key '2025-04'. Already-canonical keys pass through; anything else raises ValueError."""
    cleaned = str(text).replace("\xa0", " ").strip()
    canonical = re.fullmatch(r"(\d{4})-(\d{2})", cleaned)
    if canonical:
        if not 1 <= int(canonical.group(2)) <= 12:
            raise ValueError(f"Not a month: {text!r}")
        return cleaned
    named = re.fullmatch(r"(\d{4})\s*([A-Za-z]+)", cleaned)
    month = _MONTH_NUMBERS.get(named.group(2).lower()) if named else None
    if month is None:
        raise ValueError(f"Not a month: {text!r}")
    return f"{named.group(1)}-{month:02d}"


def _quarter_of(month_key):
    """'2025-04' -> '2025-Q2'."""
    year, month = month_key.split("-")
    return f"{year}-Q{(int(month) - 1) // 3 + 1}"


def _sum_complete_quarters(month_values):
    """{'YYYY-MM': value} -> {'YYYY-Qn': sum}, for quarters whose three months are all present and
    reported (not None). A missing / unreported month is a gap, never a partial sum."""
    by_quarter = {}
    for month, value in month_values.items():
        by_quarter.setdefault(_quarter_of(month), []).append(value)
    return {quarter: sum(values) for quarter, values in sorted(by_quarter.items())
            if len(values) == 3 and all(v is not None for v in values)}


def _coroners_is_blank(value):
    """An empty coroners cell (None / NaN / whitespace incl. non-breaking spaces) -- as opposed to a
    non-numeric text cell, which is never read as a number."""
    if isinstance(value, str):
        return value.replace("\xa0", "").strip() == ""
    return value is None or (isinstance(value, float) and pandas.isna(value))


# The dashboard's monthly tables are a rolling last-13-months window. Only those columns come straight
# off the dashboard; older columns in a history-merged workbook (the scrape branch) can be blank because
# a row wasn't seeded or was retired -- not because the count was 0.
_CORONERS_LIVE_MONTHS = 13


def _coroners_fill_reported_zeros(rows, first_col=0):
    """Blank cells -> 0 in every period column (from `first_col` on) where some other row is reported.
    The dashboard leaves a zero count/rate empty (in the monthly age table the non-blank bands sum
    exactly to the Total row), so inside a reported column a blank is a genuine 0. A column with
    nothing reported stays blank: that period is a true gap. Returns a new {label: [values]}."""
    rows = {label: list(values) for label, values in rows.items()}
    width = max((len(values) for values in rows.values()), default=0)
    for col in range(first_col, width):
        column = [values[col] for values in rows.values() if col < len(values)]
        if not any(_coroners_clean_cell(cell) is not None for cell in column):
            continue
        for values in rows.values():
            if col < len(values) and _coroners_is_blank(values[col]):
                values[col] = 0
    return rows


def _coroners_frames_from_sheets(sheets):
    """{sheet name: DataFrame} (read at header=0) -> {title: [{grain, periods, rows}]}. Duplicate titles
    are preserved as a list (pull_data() would keep only the last). grain is decided from the FIRST
    period header: 'year' (4-digit headers), 'month' (headers like '2025 Apr', normalised here to
    '2025-04'), or 'other' (anything else -- e.g. category-column tables, which no cleaner reads as a
    time series). Cells are kept raw; _coroners_frame zero-fills the tables a cleaner reads.

    Raises ValueError (naming the sheet) when the first header is a month but a later one isn't. A
    table whose FIRST header drifts is tagged 'other'; the cleaner then raises because the month table
    it requires is missing (_coroners_required_frame)."""
    frames = {}
    for sheet in sheets.values():
        titled = [c for c in sheet.columns if "Unnamed" not in str(c) and str(c) != "NaN"]
        if not titled or sheet.shape[0] < 3:
            continue
        title = titled[0]
        # The real header is row 0 (col 0 is a junk index, col 1 the row-label column, col 2+ the time
        # periods); row 1 is a blank spacer; data begins at row 2.
        header = [str(cell).replace("\xa0", "").strip() for cell in sheet.iloc[0].tolist()]
        periods = header[2:]
        if periods and re.fullmatch(r"\d{4}", periods[0]):
            grain = "year"
        else:
            try:
                _coroners_month_key(periods[0] if periods else "")
            except ValueError:
                grain = "other"
            else:
                grain = "month"
                # One bad header fails loudly (a strict rebuild must not publish partial data), naming
                # the sheet so a format drift is traceable.
                try:
                    periods = [_coroners_month_key(p) for p in periods]
                except ValueError as exc:
                    raise ValueError(f"BC Coroners sheet {title!r}: unparseable month header ({exc})") from exc
        rows = {}
        for _, row in sheet.iloc[2:].iterrows():
            label = row.iloc[1]
            if not isinstance(label, str):
                continue
            label = label.replace("\xa0", "").strip()
            if label:
                rows[label] = row.iloc[2:].tolist()
        frames.setdefault(title, []).append({"grain": grain, "periods": periods, "rows": rows})
    return frames


def _coroners_month_series(frame, label):
    """{'YYYY-MM': cleaned value} for row `label` of a month-grain frame (None = not reported, kept so
    the quarter roll-up sees the gap). {} if the frame or the row is absent."""
    if frame is None or label not in frame["rows"]:
        return {}
    return {period: _coroners_clean_cell(value)
            for period, value in zip(frame["periods"], frame["rows"][label])}


def _emit_month_and_quarter(v, geo, month_values, *, data_type="counts", dimension2=None):
    """Emit a {'YYYY-MM': value} series as month facts, then its complete quarters as quarter facts
    (month_values' gaps emit nothing). Quarters are SUMS: exact for counts, and for the age rates a
    quarter's rate is deliberately the sum of its monthly per-100k-per-month rates. Quarter totals are
    rounded to 2 decimals so float-summation noise (0.1+0.2+0.3 -> 0.6000000000000001) never reaches
    the DB or the data table (source rates carry 1 decimal; counts are unaffected)."""
    for month, value in sorted(month_values.items()):
        _emit_fact(v, geo, month, value, data_type=data_type, dimension2=dimension2,
                   time_frame_type="month")
    for quarter, total in _sum_complete_quarters(month_values).items():
        _emit_fact(v, geo, quarter, round(total, 2), data_type=data_type, dimension2=dimension2,
                   time_frame_type="quarter")


def _read_coroners_workbook():
    """Read the BC Coroners workbook, preserving duplicate-titled sheets that pull_data() collapses
    (the file ships both a yearly and a last-13-months version of the heatmap / age tables under one
    title; pull_data keys by title so only the last survives). Returns {date_updated, data_until,
    frames} where frames maps each title -> [{grain: 'year'|'month'|'other', periods: [...], rows: {label: [values]}}]
    (see _coroners_frames_from_sheets; month periods are 'YYYY-MM')."""
    folder = output_dir()
    match = next((f for f in os.listdir(folder) if "bcCoronersReport" in f), None)
    if match is None:
        raise FileNotFoundError("Data source bcCoronersReport not found in the output directory!")
    date_updated = datetime.datetime.strptime(match.split("_")[0], "%Y%m%d").strftime("%B %d, %Y")
    data_until = datetime.datetime.strptime(match.split("_")[1], "%Y%m%d").strftime("%B %d, %Y")
    sheets = pandas.read_excel(os.path.join(folder, match), engine="calamine", sheet_name=None)
    return {"date_updated": date_updated, "data_until": data_until,
            "frames": _coroners_frames_from_sheets(sheets)}


def _coroners_frame(workbook, title, grain="year"):
    """The frame for `title` at the requested grain, or None if the workbook lacks it. Its rows come
    zero-filled (_coroners_fill_reported_zeros): every column of a yearly table, and only the trailing
    live-window columns of a monthly one (older months may be merged history, where a blank is a gap)."""
    frame = next((f for f in workbook["frames"].get(title, []) if f["grain"] == grain), None)
    if frame is None:
        return None
    first_col = max(0, len(frame["periods"]) - _CORONERS_LIVE_MONTHS) if grain == "month" else 0
    return {**frame, "rows": _coroners_fill_reported_zeros(frame["rows"], first_col)}


def _coroners_required_frame(workbook, title, grain):
    """Like _coroners_frame, but a missing frame fails the BC build: the heatmap and age visuals
    declare month/quarter grains, so publishing them without their monthly table would silently drop
    those grains. The usual cause is a header format drift that tagged the table 'other'."""
    frame = _coroners_frame(workbook, title, grain)
    if frame is None:
        found = [f["grain"] for f in workbook["frames"].get(title, [])]
        raise ValueError(f"BC Coroners workbook: no {grain} table titled {title!r} "
                         f"(found: {found or 'no table'}); a changed period-header format reads as 'other'")
    return frame


def _bc_population_by_year():
    """{year: BC population} from the national population scrape, or {} if that scrape is absent
    (only the drug-type death *rates* need it -- everything else degrades gracefully)."""
    try:
        population = pull_data(["nationalPopulationData"])
    except FileNotFoundError:
        logger.warning("nationalPopulationData scrape absent -- skipping BC drug-type death rates.")
        return {}
    frame = filter_data(population, ["nationalPopulationData"])[0]["dataframe"]
    frame = frame.loc[frame["GEO"] == "British Columbia"]
    return {str(int(ref)): float(val) for ref, val in zip(frame["REF_DATE"], frame["VALUE"])}


def v1_coroners_export_clean(writer, province):
    # BC Coroners Service deaths -> facts, straight to the writer (no block dict). The workbook ships
    # a yearly AND a last-13-months version of the heatmap/age tables under one title, so we read it
    # ourselves (pull_data would shadow one); both are required (_coroners_required_frame).
    workbook = _read_coroners_workbook()
    source = {
        "name": "BC Coroners Service",
        "about": _BCCS_ABOUT,
        "link": _BCCS_LINK,
        "last_updated": workbook["date_updated"],
        "data_until": workbook["data_until"],
    }
    geo_province = PROVINCE_DISPLAY[province]

    # ----- Heatmap: unregulated drug deaths by health authority, per year / quarter / month -----
    # Counts AND the source's own rates per 100,000 (population-adjusted, so the sparsely populated
    # Northern HA isn't drowned out by Fraser / Vancouver Coastal on the map).
    bc_year_totals = {}   # year -> BC-wide deaths, reused by the drug-type counts derivation below
    heat_title = "Unregulated Drug Deaths by Health Authority of Injury"
    heat_rates_title = "Unregulated Drug Death Rates per 100,000 by Health Authority of Injury"
    heat = _coroners_required_frame(workbook, heat_title, "year")
    heat_months = _coroners_required_frame(workbook, heat_title, "month")
    heat_rates = _coroners_required_frame(workbook, heat_rates_title, "year")
    heat_rates_months = _coroners_required_frame(workbook, heat_rates_title, "month")
    v = writer.visual(province, "drug_death_heatmap")
    if v is not None:
        v.use_source(source)
    for ha, values in heat["rows"].items():
        for period, value in zip(heat["periods"], values):
            count = _coroners_clean_cell(value)
            if ha == "British Columbia":
                bc_year_totals[period] = count
            if v is not None:
                _emit_fact(v, ha, period, count)
    # Month + quarter grains (the workbook's last-13-months table), every row incl. the
    # province-wide "British Columbia" one; driven by the frame's own periods.
    if v is not None:
        for ha in heat_months["rows"]:
            _emit_month_and_quarter(v, ha, _coroners_month_series(heat_months, ha))
        # Yearly rates pass through as published (the source annualises the current partial year, so
        # its rate is comparable to full years even though its count isn't). Monthly rates are
        # per-100k-per-month like the age table's, so a quarter's rate is the sum of its months.
        for ha, values in heat_rates["rows"].items():
            for period, value in zip(heat_rates["periods"], values):
                _emit_fact(v, ha, period, _coroners_clean_cell(value), data_type="rates")
        for ha in heat_rates_months["rows"]:
            _emit_month_and_quarter(v, ha, _coroners_month_series(heat_rates_months, ha), data_type="rates")

    # ----- Deaths by sex, per health authority, per year (drill from the heatmap) -----
    v = writer.visual(province, "deaths_by_sex_line")
    if v is not None:
        v.use_source(source)
        for ha in _BC_HEALTH_AUTHORITIES:
            counts = _coroners_frame(workbook, f"{ha} Health Authority: Unregulated Drug Deaths by Sex")
            rates = _coroners_frame(
                workbook, f"{ha} Health Authority: Sex-Specific Unregulated Drug Death Rates per 100,000")
            if counts is not None:
                for sex_label, values in counts["rows"].items():        # Female, Male, Total
                    for period, value in zip(counts["periods"], values):
                        _emit_fact(v, ha, period, _coroners_clean_cell(value), dimension2=sex_label.lower())
            if rates is not None:
                for sex_label, values in rates["rows"].items():         # Female, Male
                    for period, value in zip(rates["periods"], values):
                        _emit_fact(v, ha, period, _coroners_clean_cell(value),
                                   data_type="rates", dimension2=sex_label.lower())

    # ----- Drug toxicity deaths by drug type, BC-wide, per year -----
    # The frame holds the PERCENT of deaths each drug was relevant to; counts are derived from the
    # BC-wide yearly totals (heatmap) and rates per 100,000 from population data (skipped if absent).
    drugs = _coroners_frame(workbook, "Unregulated Drug Deaths by Drug Types Relevant to Death")
    v = writer.visual(province, "toxicity_deaths_per_drug_by_year")
    if v is not None and drugs is not None:
        v.use_source(source)
        bc_population = _bc_population_by_year()
        for drug, values in drugs["rows"].items():
            for period, value in zip(drugs["periods"], values):
                percent = _coroners_clean_cell(value)
                _emit_fact(v, geo_province, period, percent, data_type="percentages", dimension2=drug)
                count = _derived_count(percent, bc_year_totals.get(period))
                _emit_fact(v, geo_province, period, count, dimension2=drug)
                _emit_fact(v, geo_province, period, _derived_rate(count, bc_population.get(period)),
                           data_type="rates", dimension2=drug)

    # ----- Unregulated drug toxicity deaths by age group, BC-wide, per year / quarter / month -----
    age_counts_title = "Unregulated Drug Deaths by Age Group"
    age_rates_title = "Age-Specific Unregulated Drug Death Rates per 100,000"
    age_counts = _coroners_required_frame(workbook, age_counts_title, "year")
    age_rates = _coroners_required_frame(workbook, age_rates_title, "year")
    age_counts_months = _coroners_required_frame(workbook, age_counts_title, "month")
    age_rates_months = _coroners_required_frame(workbook, age_rates_title, "month")
    v = writer.visual(province, "drug_toxicity_deaths_by_age")
    if v is None:
        return   # the last block of this cleaner
    v.use_source(source)
    for label, values in age_counts["rows"].items():
        for period, value in zip(age_counts["periods"], values):
            number = _coroners_clean_cell(value)
            if label == "Total":
                if number is not None:
                    v.additional(geo_province, period, "Total Deaths", number)
            else:
                age_group = "Age Unavailable" if label == "Not available" else label
                _emit_fact(v, geo_province, period, number, dimension2=age_group)
    for label, values in age_rates["rows"].items():
        age_group = "Age Unavailable" if label == "Not available" else label
        for period, value in zip(age_rates["periods"], values):
            _emit_fact(v, geo_province, period, _coroners_clean_cell(value),
                       data_type="rates", dimension2=age_group)

    # Month + quarter grains for the age chart. Counts: the monthly counts, quarters = summed months;
    # the "Total" row feeds the table-only "Total Deaths" additional row at both grains.
    for label in age_counts_months["rows"]:
        month_values = _coroners_month_series(age_counts_months, label)
        if label == "Total":
            for month, number in sorted(month_values.items()):
                if number is not None:
                    v.additional(geo_province, month, "Total Deaths", number, time_frame_type="month")
            for quarter, total in _sum_complete_quarters(month_values).items():
                v.additional(geo_province, quarter, "Total Deaths", total, time_frame_type="quarter")
        else:
            age_group = "Age Unavailable" if label == "Not available" else label
            _emit_month_and_quarter(v, geo_province, month_values, dimension2=age_group)
    # Rates: source monthly rates are per-100k-per-month over one population denominator, so a
    # quarter's rate is the sum of its months; yearly rates come from the yearly table and are not
    # derived.
    for label in age_rates_months["rows"]:
        age_group = "Age Unavailable" if label == "Not available" else label
        _emit_month_and_quarter(v, geo_province, _coroners_month_series(age_rates_months, label),
                                data_type="rates", dimension2=age_group)


def v1_british_columbia_export_clean(writer, province):
    """BC direct-write entry: BCCSU drug-checking + BC Coroners deaths + national Health Infobase,
    all emitting to the writer under different data_source_ids. BC's by-age/sex/drug-type/manner
    deaths come from the richer BC Coroners data, so it is excluded from NATIONAL_PROVINCES to avoid
    duplicating those. The infobase cleaner still runs here for the infobase-ONLY visuals (harms
    spectrum, polysubstance, origin of opioids) -- BC authors manifest entries for just those, so the
    overlapping demographic blocks self-skip (writer.visual(...) returns None)."""
    v1_BCCSU_export_clean(writer, province)
    v1_coroners_export_clean(writer, province)
    v1_national_export_clean(writer, province)


# --------------------------------------------------------------------------------------- #
# National Health Infobase -- direct-write cleaner (one CSV, filtered per province).
# --------------------------------------------------------------------------------------- #

_INFOBASE_ABOUT = """
This data was collected from Canada's Health Infobase Opioid- and Stimulant-related Harms in Canada dataset, a report published quarterly on providing information on opioid and stimulant-related deaths and overdoses in Canada in collaboration with Chief Coroners, Chief Medical Examiners, Public Health agencies, and Emergency Medical Services from individual provinces and territories.

For more information visit the report directly by clicking the below:
        """
_INFOBASE_LINK = "https://health-infobase.canada.ca/substance-related-harms/opioids-stimulants/"


# Sentinel carried in a fact's value (round-trips through data_value_text) to mark a SUPPRESSED cell:
# the source confirms data exists but hides the small count for privacy. The frontend renders these as
# a dashed "bridge" between the surrounding reported points; a genuine 0 stays 0 and a not-reported
# cell (None below) emits no fact at all (a true gap). Do NOT collapse these three into 0.
SUPPRESSED = "Suppr."


def _infobase_cell(value):
    """Classify a Health Infobase Value cell into one of three states:
      * a float  -> reported (including a genuine 0),
      * SUPPRESSED ("Suppr.") -> suppressed (small count hidden for privacy; data exists),
      * None     -> not reported (blank / NaN / unparseable; no data)."""
    if value is None or (isinstance(value, float) and pandas.isna(value)):
        return None
    text = str(value).replace("\xa0", "").replace("%", "").strip()
    if text == "":
        return None
    if text == SUPPRESSED:
        return SUPPRESSED
    try:
        return float(text)
    except ValueError:
        return None


def _derived_count(percent, total):
    """Count = percent% x Overall total, propagating the 3-state through the derivation.
    Returns a float (incl 0), SUPPRESSED, or None (not reported -> skip)."""
    if percent == SUPPRESSED or total == SUPPRESSED:
        return SUPPRESSED
    if percent is None or total is None:
        return None
    return round(percent / 100 * total)


def _derived_rate(count, population):
    """Rate = count / total population x 100k, propagating the 3-state. None population -> skip."""
    if count == SUPPRESSED:
        return SUPPRESSED
    if count is None or not population:
        return None
    return round(count / population * 100000, 2)


def v1_national_export_clean(writer, province):
    # National Health Infobase opioid/stimulant deaths -> facts, straight to the writer. One CSV,
    # filtered by Region; runs per national province (see NATIONAL_PROVINCES). The per-measure rate
    # math below is deliberate and was audited against the source -- DO NOT "simplify" it:
    #   * sex rates  = pass-through of the infobase "Crude rate" rows, which are already SEX-STRATIFIED
    #                  by the source (male deaths / male population, not / total). We only have a
    #                  TOTAL-population file, so recomputing them would wrongly divide by the total.
    #   * drug-type / manner rates = derived_count / TOTAL provincial population * 100k. Correct:
    #                  these aren't population strata, so a crude total-population rate is the right
    #                  measure (the source ships no crude rate for them, only Percent).
    #   * age = NO rate (the source has only percentages; no age-banded population exists).
    # The infobase publishes no per-stratum counts, so counts are derived = percent x the substance's
    # "Overall numbers" total. (The legacy cleaner used the *opioid* total even for stimulant sex/manner
    # counts -- a latent bug; this version uses the substance-matched total.)
    df = pull_data(["nationalHealthInfobase"])["nationalHealthInfobase"]
    frame = df["dataframe"]
    region = PROVINCE_DISPLAY[province]
    geo = region
    source = {
        "name": "Health Infobase - Health data in Canada",
        "about": _INFOBASE_ABOUT,
        "link": _INFOBASE_LINK,
        "last_updated": df["date_updated"],
        "data_until": df["data_until"],
    }

    def rows_for(substance, measure, unit=None, source_name="Deaths"):
        sel = frame[(frame["Region"] == region) & (frame["Substance"] == substance)
                    & (frame["Specific_Measure"] == measure) & (frame["Time_Period"] == "By year")
                    & (frame["Source"] == source_name)]
        return sel if unit is None else sel[sel["Unit"] == unit]

    def year_of(year_quarter):
        return str(year_quarter).replace("\xa0", "").strip().split(" ")[0]

    def emit(visual, year, value, **kw):
        # A not-reported cell (None) emits nothing -> a true gap. Reported numbers (incl 0) and the
        # SUPPRESSED sentinel are written through as-is.
        _emit_fact(visual, geo, year, value, **kw)

    def overall_totals(substance):
        return {year_of(r["Year_Quarter"]): _infobase_cell(r["Value"])
                for _, r in rows_for(substance, "Overall numbers", "Number").iterrows()}

    opioid_totals = overall_totals("Opioids")
    stimulant_totals = overall_totals("Stimulants")
    totals_for = {"Opioids": opioid_totals, "Stimulants": stimulant_totals}

    # Total provincial population by year -> the denominator for the computed drug-type / manner rates.
    try:
        pop_frames = pull_data(["nationalPopulationData"])
        pop_df = filter_data(pop_frames, ["nationalPopulationData"])[0]["dataframe"]
        pop_df = pop_df.loc[pop_df["GEO"] == region].set_index("REF_DATE")["VALUE"].to_dict()
        population = {str(int(year)): float(val) for year, val in pop_df.items()}
    except (FileNotFoundError, KeyError, IndexError):
        logger.warning("nationalPopulationData unavailable for %s -- drug-type/manner rates skipped.", region)
        population = {}

    def has_reported(rows):
        # A substance is present only if it carries at least one *reported* number (incl 0). All-blank
        # (e.g. Alberta stimulants) or all-suppressed substances are skipped entirely.
        return any(isinstance(_infobase_cell(r["Value"]), float) for _, r in rows.iterrows())

    # ----- Opioid deaths by age group (derived counts + source percentages; NO rates) -----
    v = writer.visual(province, "opioid_deaths_by_age")
    if v is not None:
        v.use_source(source)
        v.options({
            "counts-title": f"Opioid Deaths in {region} by Age Group",
            "percentages-title": f"Percent of Total Opioid Deaths in {region} belonging to each Age Group",
            "table-title": f"Opioid Deaths in {region} by Age Group",
            "counts-y-axis-title": "Number of Opioid Deaths",
            "percentages-y-axis-title": "Percent of Total Opioid Deaths",
            "table-percentages-row": "Percent of Total Opioid Deaths for those aged replace_me",
            "table-counts-row": "Number of Opioid Deaths for those aged replace_me",
        })
        for _, row in rows_for("Opioids", "Age group", "Percent").iterrows():
            year = year_of(row["Year_Quarter"]); pct = _infobase_cell(row["Value"]); age = row["Disaggregator"]
            emit(v, year, pct, data_type="percentages", dimension="opioids", dimension2=age)
            emit(v, year, _derived_count(pct, opioid_totals.get(year)), dimension="opioids", dimension2=age)

    # ----- Deaths by drug type (opioid + stimulant types; counts + computed rates + percentages) -----
    v = writer.visual(province, "deaths_by_drug_type")
    if v is not None:
        v.use_source(source)
        v.options({
            "counts-title": f"Deaths in {region} Attributed to Unregulated Drugs by Drug Type",
            "percentages-title": f"Percent of Total Unregulated Drug Deaths in {region} by Drug Type",
            "rates-title": f"Unregulated Drug Deaths per 100,000 Population in {region} by Drug Type",
            "table-title": f"Unregulated Drug Deaths in {region} by Drug Type",
            "counts-y-axis-title": "Number of Unregulated Drug Deaths",
            "percentages-y-axis-title": "Percent of Total Unregulated Drug Deaths",
            "rates-y-axis-title": "Unregulated Drug Deaths per 100,000 Population",
            "table-percentages-row": "Percent of Total Unregulated Drug Deaths Attributed to replace_me",
            "table-counts-row": "Unregulated Drug Deaths Attributed to replace_me",
            "table-rates-row": "Unregulated Drug Deaths Attributed to replace_me/100,000 Population",
            "hover-type": "x unified",
            "hover-info": "default",
        })
        for substance, measure in [("Opioids", "Type of opioids"), ("Stimulants", "Type of stimulants")]:
            subst = "opioids" if substance == "Opioids" else "stimulants"
            rows = rows_for(substance, measure, "Percent")
            if not has_reported(rows):
                continue   # province carries no data for this substance (e.g. Alberta has no stimulants)
            for _, row in rows.iterrows():
                year = year_of(row["Year_Quarter"]); pct = _infobase_cell(row["Value"]); drug = row["Disaggregator"]
                emit(v, year, pct, data_type="percentages", dimension=subst, dimension2=drug)
                count = _derived_count(pct, totals_for[substance].get(year))
                emit(v, year, count, dimension=subst, dimension2=drug)
                emit(v, year, _derived_rate(count, population.get(year)),
                     data_type="rates", dimension=subst, dimension2=drug)

    # ----- Deaths by sex (derived counts + SOURCE crude rates [sex-stratified] + percentages) -----
    v = writer.visual(province, "deaths_by_sex")
    if v is not None:
        v.use_source(source)
        v.options({
            "counts-title": f"Unregulated Drug Toxicity Deaths in {region} by Sex",
            "rates-title": f"Unregulated Drug Toxicity Deaths in {region} per 100,000 Population by Sex",
            "percentages-title": f"Percent of Total Unregulated Drug Toxicity Deaths in {region} by Sex",
            "table-title": f"Unregulated Drug Toxicity Deaths in {region} by Sex",
            "counts-y-axis-title": "Number of Unregulated Drug Toxicity Deaths",
            "rates-y-axis-title": "Unregulated Drug Deaths/100,000 Population",
            "percentages-y-axis-title": "Percent of Total Unregulated Drug Toxicity Deaths",
            "table-percentages-row": "Percent of Total Unregulated Drug Toxicity Deaths that were replace_me Deaths",
            "table-rates-row": "Unregulated Drug Toxicity Deaths/100,000 Population that were replace_me Deaths",
            "table-counts-row": "Unregulated Drug Toxicity Deaths that were replace_me Deaths",
        })
        for substance in ["Opioids", "Stimulants"]:
            subst = "opioids" if substance == "Opioids" else "stimulants"
            pct_rows = rows_for(substance, "Sex", "Percent")
            if not has_reported(pct_rows):
                continue
            for _, row in pct_rows.iterrows():
                year = year_of(row["Year_Quarter"]); pct = _infobase_cell(row["Value"]); sex = row["Disaggregator"]
                emit(v, year, pct, data_type="percentages", dimension=subst, dimension2=sex)
                emit(v, year, _derived_count(pct, totals_for[substance].get(year)),
                     dimension=subst, dimension2=sex)
            for _, row in rows_for(substance, "Sex", "Crude rate").iterrows():   # source-stratified rate
                year = year_of(row["Year_Quarter"]); sex = row["Disaggregator"]
                emit(v, year, _infobase_cell(row["Value"]), data_type="rates",
                     dimension=subst, dimension2=sex)

    # ----- Deaths by manner of death (derived counts + computed rates + percentages) -----
    v = writer.visual(province, "deaths_by_manner")
    if v is not None:
        v.use_source(source)
        v.options({
            "counts-title": f"Unregulated Drug Toxicity Deaths in {region} by Manner of Death",
            "rates-title": f"Unregulated Drug Toxicity Deaths in {region} per 100,000 Population by Manner of Death",
            "percentages-title": f"Percent of Total Unregulated Drug Toxicity Deaths in {region} by Manner of Death",
            "table-title": f"Unregulated Drug Toxicity Deaths in {region} by Manner of Death",
            "counts-y-axis-title": "Number of Unregulated Drug Toxicity Deaths",
            "rates-y-axis-title": "Unregulated Drug Deaths/100,000 Population",
            "percentages-y-axis-title": "Percent of Total Unregulated Drug Toxicity Deaths",
            "table-percentages-row": "Percent of Total Unregulated Drug Toxicity Deaths that were replace_me",
            "table-rates-row": "Unregulated Drug Toxicity Deaths/100,000 Population that were replace_me",
            "table-counts-row": "Unregulated Drug Toxicity Deaths that were replace_me",
        })
        for substance in ["Opioids", "Stimulants"]:
            subst = "opioids" if substance == "Opioids" else "stimulants"
            rows = rows_for(substance, "Manner of death", "Percent")
            if not has_reported(rows):
                continue
            for _, row in rows.iterrows():
                year = year_of(row["Year_Quarter"]); pct = _infobase_cell(row["Value"]); manner = row["Disaggregator"]
                emit(v, year, pct, data_type="percentages", dimension=subst, dimension2=manner)
                count = _derived_count(pct, totals_for[substance].get(year))
                emit(v, year, count, dimension=subst, dimension2=manner)
                emit(v, year, _derived_rate(count, population.get(year)),
                     data_type="rates", dimension=subst, dimension2=manner)

    # ----- Opioid deaths by origin of opioid (derived counts + computed rates + percentages) -----
    # Pharmaceutical vs non-pharmaceutical vs both vs undetermined; mirrors the by-manner block.
    v = writer.visual(province, "opioid_deaths_by_origin")
    if v is not None:
        v.use_source(source)
        v.options({
            "counts-title": f"Opioid Toxicity Deaths in {region} by Origin of Opioid",
            "rates-title": f"Opioid Toxicity Deaths in {region} per 100,000 Population by Origin of Opioid",
            "percentages-title": f"Percent of Total Opioid Toxicity Deaths in {region} by Origin of Opioid",
            "table-title": f"Opioid Toxicity Deaths in {region} by Origin of Opioid",
            "counts-y-axis-title": "Number of Opioid Toxicity Deaths",
            "rates-y-axis-title": "Opioid Toxicity Deaths/100,000 Population",
            "percentages-y-axis-title": "Percent of Total Opioid Toxicity Deaths",
            "table-percentages-row": "Percent of Total Opioid Toxicity Deaths from replace_me opioids",
            "table-rates-row": "Opioid Toxicity Deaths/100,000 Population from replace_me opioids",
            "table-counts-row": "Opioid Toxicity Deaths from replace_me opioids",
        })
        for _, row in rows_for("Opioids", "Origin of opioid(s)", "Percent").iterrows():
            year = year_of(row["Year_Quarter"]); pct = _infobase_cell(row["Value"]); origin = row["Disaggregator"]
            emit(v, year, pct, data_type="percentages", dimension="opioids", dimension2=origin)
            count = _derived_count(pct, opioid_totals.get(year))
            emit(v, year, count, dimension="opioids", dimension2=origin)
            emit(v, year, _derived_rate(count, population.get(year)),
                 data_type="rates", dimension="opioids", dimension2=origin)

    # ----- Polysubstance involvement (derived counts + source percentages; NO rates) -----
    # Source quirk: each "Involving X" measure is the share of the OTHER substance's deaths that also
    # involved X, so it is filed under the host substance. The Disaggregator is blank -> one row per
    # year; the series identity is the measure, carried in a descriptive dimension2 label.
    v = writer.visual(province, "deaths_polysubstance")
    if v is not None:
        v.use_source(source)
        v.options({
            "counts-title": f"Polysubstance Involvement in Toxicity Deaths in {region}",
            "percentages-title": f"Percent of Toxicity Deaths in {region} Involving Co-occurring Substances",
            "table-title": f"Polysubstance Involvement in Toxicity Deaths in {region}",
            "counts-y-axis-title": "Number of Toxicity Deaths",
            "percentages-y-axis-title": "Percent of Toxicity Deaths",
            "table-percentages-row": "Percent: replace_me",
            "table-counts-row": "Number: replace_me",
        })
        poly_series = [
            ("Opioids", "opioids", "Involving stimulants", "Opioid deaths also involving stimulants"),
            ("Stimulants", "stimulants", "Involving opioids", "Stimulant deaths also involving opioids"),
            ("Opioids", "opioids", "Involving other psychoactive substances",
             "Opioid deaths involving other psychoactive substances"),
            ("Stimulants", "stimulants", "Involving other psychoactive substances",
             "Stimulant deaths involving other psychoactive substances"),
        ]
        for substance, subst, measure, label in poly_series:
            rows = rows_for(substance, measure, "Percent")
            if not has_reported(rows):
                continue
            for _, row in rows.iterrows():
                year = year_of(row["Year_Quarter"]); pct = _infobase_cell(row["Value"])
                emit(v, year, pct, data_type="percentages", dimension=subst, dimension2=label)
                emit(v, year, _derived_count(pct, totals_for[substance].get(year)),
                     dimension=subst, dimension2=label)

    # ----- Spectrum of harm: overall opioid/stimulant harms by type (SOURCE counts only; no derivation) -----
    # Deaths vs Hospitalizations vs ED visits vs EMS responses over time. These carry real reported
    # "Number" totals, so counts pass through verbatim. Source coverage varies by province -> each series
    # self-omits where unreported (has_reported guard).
    harm_sources = [
        ("Deaths", "Deaths"),
        ("Hospitalizations", "Hospitalizations"),
        ("Emergency Department (ED) Visits", "Emergency Department Visits"),
        ("Emergency Medical Services (EMS)", "Emergency Medical Services Responses"),
    ]
    for substance, subst, visual_id in [("Opioids", "opioids", "opioid_harms_by_type"),
                                        ("Stimulants", "stimulants", "stimulant_harms_by_type")]:
        v = writer.visual(province, visual_id)
        if v is None:
            continue
        label = "Opioid" if substance == "Opioids" else "Stimulant"
        v.use_source(source)
        v.options({
            "counts-title": f"{label}-Related Harms in {region} by Type",
            "table-title": f"{label}-Related Harms in {region} by Type",
            "counts-y-axis-title": f"Number of {label}-Related Harms",
            "table-counts-row": "Number of replace_me",
            "hover-type": "x unified",
            "hover-info": "default",
        })
        for source_name, harm_label in harm_sources:
            rows = rows_for(substance, "Overall numbers", "Number", source_name=source_name)
            if not has_reported(rows):
                continue
            for _, row in rows.iterrows():
                year = year_of(row["Year_Quarter"])
                emit(v, year, _infobase_cell(row["Value"]), dimension=subst, dimension2=harm_label)

    # ----- Hospitalizations by age & sex (real source cross-tab counts; substance filter + year control) -----
    # Self-contained grouped-bar visual: age bands on the x-axis, grouped by sex, with a client-side
    # substance filter and a year selector. The "Sex and age group" measure ships real "Number" counts,
    # so values pass through (no derivation). Three stratifiers (age, sex, substance) but a fact has only
    # two generic dimension slots, so substance rides in a "<substance>|<sex>" composite dimension2 that
    # the client splits (mirrors the treemap's "||"-joined composite geo).
    v = writer.visual(province, "hospitalizations_by_age_sex")
    if v is not None:
        v.use_source(source)
        v.options({
            "title": f"replace_substance Hospitalizations in {region} by Age and Sex (replace_year)",
            "table_title": f"replace_substance Hospitalizations in {region} by Age and Sex (replace_year)",
            "x_axis_title": "Age Group",
            "y_axis_title": "Number of Hospitalizations",
            "filter_label": "Substance",
            "time_label": "Year",
        })
        for substance, subst in [("Opioids", "opioids"), ("Stimulants", "stimulants")]:
            rows = rows_for(substance, "Sex and age group", "Number", source_name="Hospitalizations")
            if not has_reported(rows):
                continue
            for _, row in rows.iterrows():
                year = year_of(row["Year_Quarter"]); age = row["Aggregator"]; sex = row["Disaggregator"]
                emit(v, year, _infobase_cell(row["Value"]), dimension=age, dimension2=f"{subst}|{sex}")


_SK_ABOUT = """
This data has been collected by the Saskatchewan Coroners Service (SKCS), and is based on toxicology reports from individuals who have died in Saskatchewan where the cause of death was confirmed, or suspected to be,drug toxicity.The data is updated monthly by the SKCS

For more information,visit the SKCS website to view the PDF report by clicking the button below:
            """
_SK_LINK = "https://publications.saskatchewan.ca/#/products/90505"


def _sk_source(table):
    """The Saskatchewan Coroners DataSources metadata, dated from one scraped skPubCentre table."""
    return {"name": "Saskatchewan Coroners Service", "about": _SK_ABOUT, "link": _SK_LINK,
            "last_updated": table["date_updated"], "data_until": table["data_until"]}


def v1_SK_export_clean(writer, province):
    """Saskatchewan Coroners (skPubCentre) visuals -> facts, straight to the writer. Two visuals:
    `drug_death_heatmap` (geo_series, counts by health authority) and `deaths_by_opioid_type`
    (flat_series, counts/rates/percentages by drug type). The national-infobase SK visuals come
    from v1_national_export_clean; this covers only the skPubCentre PDF tables. Static titles/axis
    labels live in the saskatchewan-coroners-service.json manifest (not set here)."""
    # ----- Pull and Filter the SK Data -----
    to_filter = pull_data(["skPubCentre"])
    sk_pub_centre = filter_data(to_filter, ["Confirmed&SuspectedDrugToxicityDeathsbyMannerofDeath","BreakdownofOpioidDrugsIdentifiedinConfirmedDrugToxicityDeathsbyMannerofDeath", "ConfirmedDrugToxicityDeathsbyPlaceofDeath"])

    # ----- Pull the total CONFIRMED deaths to use in other calculations (percentage denominators) -----
    data = sk_pub_centre[0]["dataframe"]
    # Drop the total and suspected rows
    data = data[(data["Year"] != "Total") & (data["Year"] != "Suspected")]
    # Convert all columns except Year to numeric, forcing errors to NaN then 0
    data = data.replace("--", 0)
    for col in data.columns:
        if col != "Year":
            data[col] = pandas.to_numeric(data[col], errors="coerce").fillna(0).astype(int)
    # sum each year column -> per-year total of confirmed deaths, keyed by year. Sheet[0] lays years
    # out as columns; sheet[1] (below) lays them out as rows, so key by the actual year rather than
    # trusting the two sheets' year orders to line up positionally.
    total_by_year = {int(year): total for year, total in data.sum(numeric_only=True).to_dict().items()}

    # ----- Deaths by Place of Death (drug_death_heatmap) -----
    place = writer.visual(province, "drug_death_heatmap")
    if place is not None:
        place.use_source(_sk_source(sk_pub_centre[2]))
        data = sk_pub_centre[2]["dataframe"]
        data = data.replace("-", 0)
        years = data.columns[1:].to_list()
        # Load the key mapping each location to its health authority
        filepath = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static/js/SK_HA_key.json")
        with open(filepath, "r") as file:
            ha_key = json.load(file)
        # Instantiate a dict of health authorities with empty lists to hold deaths in each
        health_authorities = {ha: [0] * len(years) for ha in ha_key.keys()}
        def get_key_from_value(dict, value):
            for key, values in dict.items():
                if value in values:
                    return key
            return None
        for index, row in data.iterrows():
            location = row["Location"]
            health_authority = get_key_from_value(ha_key, location)
            if health_authority:
                for index, year in enumerate(years):
                    health_authorities[health_authority][index] += int(row[year])
            elif location.lower() == "total":
                #Add this to a total row eventually
                health_authorities["Saskatchewan"] = [int(row[year]) for year in years]
            else:
                if "Unknown" not in health_authorities:
                    health_authorities["Unknown"] = [0] * len(years)
                for index, year in enumerate(years):
                    health_authorities["Unknown"][index] += int(row[year])
        for health_authority, counts in health_authorities.items():
            for index, year in enumerate(years):
                place.fact(health_authority, year, counts[index])

    # ----- Deaths by Opioid Type (deaths_by_opioid_type) -----
    by_type = writer.visual(province, "deaths_by_opioid_type")
    if by_type is not None:
        by_type.use_source(_sk_source(sk_pub_centre[1]))
        data = sk_pub_centre[1]["dataframe"]
        # Because of the way these show up in the PDF we have to do a little extra cleaning
        # Remove the manner of death column
        data = data.drop(columns=["MannerOfDeath"])
        drug_types = data.columns[1:].to_list()
        for index, drug in enumerate(drug_types):
            if drug == "FuranylFentanyl":
                drug_types[index] = "Furanyl Fentanyl"
            elif drug == "FuranylUF-17":
                drug_types[index] = "Furanyl UF-17"
            elif drug == "Opioid(Unknown)":
                drug_types[index] = "Opioid (Unknown)"
        # Reset the columns to their new names
        data.columns = ["Year"] + drug_types
        # Replace all the "--" with 0 values
        data = data.replace("--", 0)
        for col in data.columns:
            if col != "Year":
                data[col] = pandas.to_numeric(data[col], errors="coerce").fillna(0).astype(int)
        data = data.groupby("Year", as_index=False).sum(numeric_only=True)

        years = data["Year"].tolist()
        population_data = pull_data(["nationalPopulationData"])
        population_data = filter_data(population_data, ["nationalPopulationData"])[0]["dataframe"]
        population_data = population_data.loc[population_data["GEO"] == "Saskatchewan"].set_index("REF_DATE")["VALUE"].to_dict()
        for drug in drug_types:
            counts = data[drug].tolist()
            # counts is aligned to `years`; look the denominators (total deaths, population) up by the
            # actual year so a year missing from either source can't shift counts onto the wrong year.
            for year, count in zip(years, counts):
                by_type.fact(PROVINCE_DISPLAY[province], year, count, dimension2=drug)
                total = total_by_year.get(int(year))
                percentage = round((count / total) * 100, 2) if total else 0
                by_type.fact(PROVINCE_DISPLAY[province], year, percentage,
                             data_type="percentages", dimension2=drug)
                # Only emit a rate for years with a population figure (e.g. the latest year often lacks one).
                population = population_data.get(int(year))
                if population is not None:
                    rate = round((count / population) * 100000, 2) if population != 0 else 0
                    by_type.fact(PROVINCE_DISPLAY[province], year, rate, data_type="rates", dimension2=drug)



###########################################################################################
#                          DB persistence (the data layer)                                #
# Each v1_*_export_clean(writer, province) cleaner emits its facts straight into the        #
# FactWriter, which writes them as normalized rows: DataSources (about + scrape dates),     #
# DataPoints (facts), and VisualQuery (the predicates that select a visual's facts). The    #
# Visuals rows that *describe* each visual (shape/metric/dimensions/key encoding/menu        #
# config) are authored separately from JSON manifests by data_viz/visual_definitions.py     #
# (`flask define-visuals`); this layer reads each Visuals row to learn how to map a          #
# cleaner's values into facts -- there is no hard-coded VISUAL_SPECS / VISUAL_MENU registry. #
###########################################################################################

# --------------------------------------------------------------------------------------- #
# Write-side constants + helpers for mapping cleaned values into normalized facts.
# --------------------------------------------------------------------------------------- #

# URL-friendly province -> the display/Region name used as the geo for province-level facts.
# Lives in data_viz/provinces.py (shared with the serve side); aliased here for the cleaners.
from data_viz.provinces import PROVINCE_LABELS as PROVINCE_DISPLAY

# Provinces/territories whose national Health Infobase visuals are produced by
# v1_national_export_clean (registered into V1_DIRECT below). BC is intentionally excluded -- it
# uses its richer BC Coroners data and would otherwise get duplicate by-sex/age/drug-type visuals.
NATIONAL_PROVINCES = [
    "alberta", "saskatchewan", "manitoba", "new-brunswick", "ontario", "nova-scotia",
    "quebec", "prince-edward-island", "newfoundland-and-labrador",
    "yukon", "northwest-territories", "nunavut",
]

TIME_FRAME_TYPE = "year"
# The canonical period-key format per grain. FactWriter.point enforces it, so a key and its grain tag can
# never disagree (a year-tagged "2025-04" would land in the province page's year bucket, interleaved
# with the real years, while Confluence 400s on it).
_MONTH_KEY = r"\d{4}-(0[1-9]|1[0-2])"
_WINDOW_END = rf"(\d{{4}}|{_MONTH_KEY})"
TIME_FRAME_PATTERNS = {
    "year": re.compile(r"\d{4}"),
    "quarter": re.compile(r"\d{4}-Q[1-4]"),
    "month": re.compile(_MONTH_KEY),
    # A week is named by the Monday it starts on ("2026-11-16"), which is how the weekly sources
    # publish it. ISO week numbers were not used: their year differs from the calendar year around
    # January 1.
    "week": re.compile(_MONTH_KEY + r"-(0[1-9]|[12]\d|3[01])"),
    # One figure for a span the source does not break down ("2021/2025", "2025-11/2026-10": first
    # and last year or month, both included). Never a point on a time axis.
    "window": re.compile(rf"{_WINDOW_END}/{_WINDOW_END}"),
}


def period_key_problem(time_frame, time_frame_type):
    """Why `time_frame` is not the canonical key for its grain, or None when it is."""
    key = str(time_frame)
    pattern = TIME_FRAME_PATTERNS.get(time_frame_type)
    if pattern is None or not pattern.fullmatch(key):
        return f"time_frame {time_frame!r} is not a valid {time_frame_type!r} period key"
    if time_frame_type == "week":
        try:
            day = datetime.date.fromisoformat(key)
        except ValueError:
            return f"time_frame {time_frame!r} is not a date"
        if day.weekday() != 0:
            return f"week {time_frame!r} does not start on a Monday"
    if time_frame_type == "window":
        first, last = key.split("/")
        if len(first) != len(last) or first > last:
            return f"window {time_frame!r} must run from an earlier period to a later one of the same kind"
    return None
ADDITIONAL_DIM_TYPE = "additional_label"   # tags a table-only total row in dimension2


def additional_metric(label):
    """Stable metric name for a table-only total row, derived from its display label."""
    return "total_" + label.replace("Total ", "").strip().replace(" ", "_").lower()


def _split_value(value):
    """Return (numeric_or_None, text_or_None). Strings round-trip verbatim via the text column;
    numbers go in the float column (queryable)."""
    if isinstance(value, str):
        try:
            return float(value), value
        except ValueError:
            return None, value
    if value is None:
        return None, None
    return float(value), None


class FactWriter:
    """Collects normalized facts during a regeneration run, then drops & rewrites ONLY the rows the
    run reproduces -- the ``(data_source_id, geo)`` territory it emitted + the touched visuals'
    predicates -- in a single transaction, so untouched sources keep their rows.

    Cleaners emit through :meth:`visual` / :class:`VisualWriter` (which call :meth:`point` /
    :meth:`predicate` under the hood); all share this buffer + scoped :meth:`finish`."""

    def __init__(self, db, models):
        self.db = db
        self.DataSources, self.DataPoints, self.Visuals, self.VisualQuery = models
        self._sources = {}        # name -> DataSources row (upserted immediately for its id)
        self._points = {}         # natural-key -> buffered DataPoints (dedups within the run)
        self._preds = {}          # (visual_id, type, value) -> buffered VisualQuery kwargs (dedup)
        self._territory = set()   # (data_source_id, geo) pairs this run reproduces -> delete scope
        self._visual_ids = set()  # visuals whose predicates this run reproduces -> delete scope
        self._visual_grains = {}  # Visuals row -> grains of the facts emitted for it (checked in finish)
        self._declared = None     # (province, visual id) pairs the manifests declare, read on first need

    def upsert_source(self, data_source):
        """Fetch/create the DataSources row by name, refresh its about/scrape-date strings, return id."""
        name = data_source["name"]
        source = self._sources.get(name)
        if source is None:
            source = self.DataSources.query.filter_by(name=name).first() or self.DataSources(name=name)
            self.db.session.add(source)
            self._sources[name] = source
        source.link = data_source.get("link", source.link)
        source.about = data_source.get("about")
        source.last_updated_str = data_source.get("last_updated")
        source.data_until_str = data_source.get("data_until")
        self.db.session.flush()   # need source.id
        return source.id

    def point(self, source_id, geo_type, geo, time_frame, metric, data_type,
              dim_type=None, dim_val=None, dim2_type=None, dim2_val=None, value=None,
              time_frame_type=TIME_FRAME_TYPE):
        """Buffer one DataPoints row (dedup by natural key) and record its (source, geo) territory.
        Raises ValueError when `time_frame` isn't the canonical key for `time_frame_type`
        (TIME_FRAME_PATTERNS) -- a format drift fails the rebuild instead of mis-bucketing facts."""
        problem = period_key_problem(time_frame, time_frame_type)
        if problem:
            raise ValueError(problem)
        key = (source_id, geo_type, geo, str(time_frame), metric, data_type,
               dim_type, dim_val, dim2_type, dim2_val)
        if key in self._points:
            return
        num, text = _split_value(value)
        self._points[key] = self.DataPoints(
            data_source_id=source_id, geo_type=geo_type, geo=geo,
            time_frame_type=time_frame_type, time_frame=str(time_frame),
            data_metric=metric, data_type=data_type,
            dimension_type=dim_type, dimension_value=dim_val,
            dimension2_type=dim2_type, dimension2_value=dim2_val,
            data_value=num, data_value_text=text,
        )
        if source_id is not None:
            self._territory.add((source_id, geo))

    def predicate(self, visual_id, filter_type, filter_value):
        """Buffer a VisualQuery predicate (dedup) and mark the visual for a scoped predicate refresh."""
        self._visual_ids.add(visual_id)
        self._preds[(visual_id, filter_type, str(filter_value))] = dict(
            for_visual_id=visual_id, filter_type=filter_type, filter_value=str(filter_value))

    def visual(self, province, visual_id):
        """A VisualWriter bound to this visual's Visuals row, or None when it has no row.

        A cleaner shared by several provinces asks for every chart it can write, and the manifests
        decide which of them each province has: one that is declared for other provinces and not
        for this one is left out on purpose, and is skipped without a word (BC's deaths by age
        from Health Infobase, which the BC Coroners supply instead). The two cases that are a
        problem are still said, on a "  ! " line so a rebuild keeps them on its run: a chart the
        manifests declare for this province that has no row yet, and a name no manifest knows."""
        row = self.Visuals.query.filter_by(province=province, name=visual_id).first()
        if row is not None:
            return VisualWriter(self, row)
        if self._declared is None:
            from data_viz.visual_definitions import declared_visuals
            self._declared = declared_visuals()
        if (province, visual_id) in self._declared:
            print(f"  ! No definition for {province}/{visual_id} -- "
                  f"run `flask define-visuals` first. Skipping its data.")
        elif not any(name == visual_id for _, name in self._declared):
            print(f"  ! No manifest defines a chart called {visual_id} (asked for {province}). "
                  f"Skipping its data.")
        return None

    def record_grain(self, visual, grain):
        self._visual_grains.setdefault(visual, set()).add(grain)

    def check_declared_grains(self):
        """Raise if a visual's facts span grains its manifest doesn't declare. The province page only
        separates grains listed in visual_options.time_grains: an undeclared mix is drawn on one axis
        ("2025", "2025-Q2", "2025-04" interleaved) and a declared list hides any grain it omits. A
        visual whose facts are all one grain (e.g. the month-only drug-checking treemap) needs none."""
        problems = []
        for visual, grains in self._visual_grains.items():
            declared = (visual.visual_options or {}).get("time_grains")
            if declared is None:
                if len(grains) > 1:
                    problems.append(f"{visual.province}/{visual.name} emits {sorted(grains)} but declares "
                                    f"no visual_options.time_grains")
            elif grains - set(declared):
                problems.append(f"{visual.province}/{visual.name} emits {sorted(grains - set(declared))} "
                                f"missing from its time_grains {declared}")
        if problems:
            raise ValueError("Undeclared time grains: " + "; ".join(problems))

    def finish(self):
        """One transaction: drop only the reproduced (source, geo) territory + touched predicates,
        then insert the buffered rows. Other sources/provinces are left untouched. Refuses (before
        touching the DB) when a visual's facts span undeclared grains (check_declared_grains)."""
        self.check_declared_grains()
        try:
            for source_id, geo in self._territory:
                self.DataPoints.query.filter_by(data_source_id=source_id, geo=geo).delete()
            for visual_id in self._visual_ids:
                self.VisualQuery.query.filter_by(for_visual_id=visual_id).delete()
            self.db.session.flush()
            for point in self._points.values():
                self.db.session.add(point)
            for kwargs in self._preds.values():
                self.db.session.add(self.VisualQuery(**kwargs))
            self.db.session.commit()
        except Exception:
            # A failed delete/insert leaves the session with the dropped rows flushed but not committed;
            # roll back so a retry/next caller doesn't inherit partial state, then re-raise to fail loudly.
            self.db.session.rollback()
            raise


class VisualWriter:
    """Bound to one Visuals row: cleaning passes VALUES (geo/time/dim values/count); the metric and
    dimension TYPES come from the row, so the manifest stays the single source of truth."""

    def __init__(self, writer, visual):
        self.writer = writer
        self.visual = visual
        self.source_id = visual.data_source_id

    def use_source(self, data_source):
        """Refresh this run's DataSources metadata from the freshly scraped block."""
        self.source_id = self.writer.upsert_source(data_source)
        return self

    def retire_geo(self, geo):
        """Claim a geo this cleaner no longer emits (a renamed site, a retired spelling): its old
        facts join the delete scope and finish() drops them with nothing inserted in their place.
        Idempotent -- harmless once the stale rows are gone."""
        self.writer._territory.add((self.source_id, geo))
        return self

    def retire_geos_like(self, pattern):
        """retire_geo() for every geo this source now holds that matches the SQL LIKE `pattern`:
        for a cleaner that stopped emitting a whole family of geos whose names it cannot list
        (the drug-checking facts were once keyed "Province||Site"). Idempotent."""
        P = self.writer.DataPoints
        rows = (self.writer.db.session.query(P.geo)
                .filter(P.data_source_id == self.source_id, P.geo.like(pattern)).distinct())
        for (geo,) in rows:
            self.retire_geo(geo)
        return self

    def options(self, opts):
        """Set this visual's presentation options (titles / axis / table labels) at gen-visuals
        time, merged over the Visuals row's visual_options (so a gen-time title can't wipe
        manifest-authored keys such as ``time_grains``). Used when titles are province-
        parameterized (so they can't live statically in the manifest); static options should be
        declared in the manifest instead. The merge never drops keys. ``define-visuals`` resets
        ``visual_options`` to the manifest value only for entries that declare ``visual_options``, so
        gen-time keys survive a re-sync of entries that don't. Committed by FactWriter.finish() with
        the rest of the run."""
        # Assign a fresh dict: in-place mutation of a JSON column isn't change-tracked.
        self.visual.visual_options = {**(self.visual.visual_options or {}), **opts}
        return self

    def _dim_type(self, dimension):
        # regional/treemap author dimension_type in the manifest; the flat/geo substance slot is
        # untyped there, so default it to "substance" when a substance value is supplied.
        return self.visual.dimension_type or ("substance" if dimension is not None else None)

    def fact(self, geo, time_frame, value, *, data_type="counts",
             dimension=None, dimension2=None, time_frame_type=None):
        v = self.visual
        grain = time_frame_type or TIME_FRAME_TYPE
        self.writer.point(self.source_id, v.geo_type, geo, time_frame, v.metric, data_type,
                          self._dim_type(dimension), dimension, v.dimension2_type, dimension2, value,
                          time_frame_type=grain)
        self.writer.record_grain(v, grain)
        if v.geo_type == "province":
            self.writer.predicate(v.id, "geo", geo)   # province-shared facts scoped to this geo
        if dimension is not None:
            # Sibling visuals can share (source, metric, geo_type, dimension2_type, geo) and differ only
            # by this dimension value -- e.g. opioid vs stimulant harms-by-type. Record the values this
            # visual actually emits so the read path scopes to its own slice instead of pulling both.
            self.writer.predicate(v.id, "dimension", dimension)

    def measure(self, metric, geo_type, geo, time_frame, value, *, time_frame_type, data_type="counts",
                dimension=(None, None), dimension2=(None, None)):
        """One fact of a REPORT visual: a visual whose Visuals row has no metric of its own because
        its page draws many measures (the municipal report). The metric and geo type are named here
        instead of read from the row, and the fact goes under the source last given to
        use_source(). `dimension` / `dimension2` are (type, value) for a fact that is one part of a
        split (age group, gender). No predicate is written and no grain recorded: a report page
        selects its facts by metric, and the province page never draws one."""
        self.writer.point(self.source_id, geo_type, geo, time_frame, metric, data_type,
                          *dimension, *dimension2, value=value, time_frame_type=time_frame_type)

    def additional(self, geo, time_frame, label, value, *, time_frame_type=None):
        """A table-only total row: one additional_rows fact + its additional_metric predicate."""
        metric = additional_metric(label)
        grain = time_frame_type or TIME_FRAME_TYPE
        self.writer.point(self.source_id, self.visual.geo_type, geo, time_frame, metric,
                          "additional_rows", ADDITIONAL_DIM_TYPE, label, None, None, value,
                          time_frame_type=grain)
        self.writer.record_grain(self.visual, grain)
        self.writer.predicate(self.visual.id, "additional_metric", metric)


# --------------------------------------------------------------------------------------- #
# Ontario -- national Health Infobase + ODPRN Public Health Unit deaths (two sources).
# --------------------------------------------------------------------------------------- #

_ODPRN_LINK = "https://odprn.ca/occ-opioid-and-suspect-drug-related-death-data/"
_ODPRN_ABOUT = """
This data was collected from the Ontario Drug Policy Research Network (ODPRN), which publishes monthly counts of confirmed and probable opioid- and suspected drug-related deaths recorded by the Office of the Chief Coroner of Ontario, broken down by Public Health Unit.

For more information visit the data source directly by clicking the below:
        """


def v1_ontario_odprn_export_clean(writer, province):
    """ODPRN confirmed & probable opioid-toxicity deaths by Public Health Unit -> facts, straight to
    the writer. The "PHU Confirmed & Probable" sheet is monthly (a YYYYMM `date` column); we sum each
    PHU's months into annual totals. The PHU column names already match the ontario.geojson `ENGNAME`
    values, so they're emitted as the geo verbatim (the heatmap renderer keys the choropleth by
    ENGNAME). The Ontario-wide "All" column is not a health authority and is skipped."""
    data = pull_data(["onODPRN"])
    phu = filter_data(data, ["PHU Confirmed & Probable"])[0]
    df = phu["dataframe"]
    latest = int(df["date"].max())   # YYYYMM of the most recent month present -> data_until
    source = {
        "name": "Ontario Drug Policy Research Network (ODPRN)",
        "about": _ODPRN_ABOUT,
        "link": _ODPRN_LINK,
        "last_updated": phu["date_updated"],
        "data_until": datetime.datetime.strptime(str(latest), "%Y%m").strftime("%B, %Y"),
    }

    v = writer.visual(province, "deaths_by_health_unit")
    if v is None:
        return
    v.use_source(source)

    years = (df["date"] // 100).astype(int)
    for phu_name in df.columns:
        if phu_name in ("date", "All"):
            continue
        annual = pandas.to_numeric(df[phu_name], errors="coerce").groupby(years).sum()
        for year, total in annual.items():
            v.fact(phu_name, str(int(year)), int(total))


def v1_ontario_export_clean(writer, province):
    """Ontario direct-write entry: national Health Infobase deaths + ODPRN PHU deaths, both emitting
    to the writer (their facts live under different data_source_ids, so they don't collide)."""
    v1_national_export_clean(writer, province)   # preserve Ontario's existing infobase visuals
    v1_ontario_odprn_export_clean(writer, province)


# --------------------------------------------------------------------------------------- #
# Nova Scotia -- national Health Infobase + NS Substance-Related Fatalities (two sources).
# --------------------------------------------------------------------------------------- #

_NS_RF_LINK = "https://data.novascotia.ca/Health-and-Wellness/Numbers-and-rates-of-substance-related-fatalities-/iu6y-z4n3/about_data"
_NS_RF_ABOUT = """
This data was collected from the Nova Scotia Numbers and Rates of Substance-Related Fatalities dashboard, published on the provincial open-data portal by the Nova Scotia Medical Examiner Service. It reports substance-related deaths broken down by health zone, drug type, manner of death, and sex, with annual counts and population-adjusted rates.

For more information visit the data source directly by clicking the below:
        """

_NS_RATE_COL = "rate_per_100_000_population_annualized_for_quarterly_data"
_NS_ZONES = ["Central", "Eastern", "Northern", "Western"]


def v1_ns_rates_fatalities_export_clean(writer, province):
    """Nova Scotia substance-related fatalities -> facts, straight to the writer. The dashboard ships
    one long CSV at several grains; the `quarter == "All"` & `sex == "Total"` rows are the annual
    roll-up carrying both a count (`frequency`) and an annualized rate, so all three visuals read from
    them. The four health-zone names already match nova-scotia.geojson `ENGNAME`. Counts coerce to int,
    rates stay float, and NaN cells are skipped (a true gap, not a 0)."""
    data = pull_data(["nsRatesFatalities"])["nsRatesFatalities"]
    frame = data["dataframe"]
    annual = frame[(frame["quarter"] == "All") & (frame["sex"] == "Total")]
    source = {
        "name": "Nova Scotia Numbers and Rates of Substance-Related Fatalities",
        "about": _NS_RF_ABOUT,
        "link": _NS_RF_LINK,
        "last_updated": data["date_updated"],
        "data_until": data["data_until"],
    }

    def count_of(row):
        n = pandas.to_numeric(row["frequency"], errors="coerce")
        return None if pandas.isna(n) else int(n)

    def rate_of(row):
        r = pandas.to_numeric(row[_NS_RATE_COL], errors="coerce")
        return None if pandas.isna(r) else float(r)

    # ----- Deaths by health zone (annual all-substance counts + rates per zone; heatmap) -----
    v = writer.visual(province, "deaths_by_health_zone")
    if v is not None:
        v.use_source(source)
        rows = annual[(annual["drug_type"] == "Total - all substances")
                      & (annual["manner_of_death"] == "All manners")
                      & (annual["health_zone_of_residence"].isin(_NS_ZONES))]
        for _, row in rows.iterrows():
            zone, year = row["health_zone_of_residence"], str(int(row["year"]))
            _emit_fact(v, zone, year, count_of(row))
            _emit_fact(v, zone, year, rate_of(row), data_type="rates")

    province_geo = PROVINCE_DISPLAY[province]
    ns = annual[annual["health_zone_of_residence"] == province_geo]

    # ----- Deaths by drug type (every substance except the grand total; counts + rates) -----
    v = writer.visual(province, "deaths_by_substance")
    if v is not None:
        v.use_source(source)
        rows = ns[(ns["manner_of_death"] == "All manners")
                  & (ns["drug_type"] != "Total - all substances")]
        for _, row in rows.iterrows():
            year = str(int(row["year"])); drug = row["drug_type"]
            _emit_fact(v, province_geo, year, count_of(row), dimension2=drug)
            _emit_fact(v, province_geo, year, rate_of(row), data_type="rates", dimension2=drug)

    # ----- Deaths by manner of death (all substances; counts + rates) -----
    v = writer.visual(province, "deaths_by_manner_all_substances")
    if v is not None:
        v.use_source(source)
        rows = ns[ns["drug_type"] == "Total - all substances"]
        for _, row in rows.iterrows():
            year = str(int(row["year"])); manner = row["manner_of_death"]
            _emit_fact(v, province_geo, year, count_of(row), dimension2=manner)
            _emit_fact(v, province_geo, year, rate_of(row), data_type="rates", dimension2=manner)


def v1_nova_scotia_export_clean(writer, province):
    """Nova Scotia direct-write entry: national Health Infobase deaths + NS substance-related
    fatalities, both emitting to the writer under different data_source_ids so they don't collide."""
    v1_national_export_clean(writer, province)   # preserve Nova Scotia's existing infobase visuals
    v1_ns_rates_fatalities_export_clean(writer, province)


def v1_saskatchewan_export_clean(writer, province):
    """Saskatchewan direct-write entry: national Health Infobase deaths + SK Coroners (skPubCentre)
    visuals, both emitting to the writer under different data_source_ids so they don't collide."""
    v1_national_export_clean(writer, province)   # preserve Saskatchewan's existing infobase visuals
    v1_SK_export_clean(writer, province)


# URL-friendly target key -> new-style cleaner that emits straight to the writer: builder(writer, key)
V1_DIRECT = {
    "canada": v1_drugchecking_export_clean,
    "british-columbia": v1_british_columbia_export_clean,
    "ontario": v1_ontario_export_clean,   # composes national infobase + ODPRN PHU deaths
    "nova-scotia": v1_nova_scotia_export_clean,   # composes national infobase + NS fatalities dashboard
    "saskatchewan": v1_saskatchewan_export_clean,   # composes national infobase + SK Coroners PDF tables
}
# Every national-infobase province shares one cleaner (filters the single CSV by Region). `ontario`
# is set explicitly above (it also needs ODPRN), so setdefault leaves it alone.
for _national_province in NATIONAL_PROVINCES:
    V1_DIRECT.setdefault(_national_province, v1_national_export_clean)


def _v1_ottawa_export_clean(writer, target):
    # The municipal report's cleaner lives in its own module, which imports this one.
    from data_viz.municipal_cleaners import v1_ottawa_export_clean
    v1_ottawa_export_clean(writer, target)


V1_DIRECT["ottawa"] = _v1_ottawa_export_clean   # a city, not a province: the municipal report


def _v1_winnipeg_export_clean(writer, target):
    from data_viz.municipal_cleaners import v1_winnipeg_export_clean
    v1_winnipeg_export_clean(writer, target)


V1_DIRECT["winnipeg"] = _v1_winnipeg_export_clean


# Which source files each target's cleaner reads (the filename tokens pull_data() matches). The scrape
# pipeline materializes exactly the union of these for the targets it rebuilds, so a cleaner that reads
# an undeclared source fails loudly in tests/unit/test_scrape_registry.py::TestTargetSourcesCoverage.
_NATIONAL_SOURCES = ("nationalHealthInfobase", "nationalPopulationData")
TARGET_SOURCES = {
    "canada": ("drugChecking",),
    # v1_british_columbia_export_clean composes BCCSU (bcDrugSense) + BC Coroners (bcCoronersReport,
    # which also pulls nationalPopulationData for drug-type death rates) + the national infobase
    # cleaner (nationalHealthInfobase, nationalPopulationData) for the infobase-only visuals.
    "british-columbia": ("bcCoronersReport", "bcDrugSense", "nationalHealthInfobase", "nationalPopulationData"),
    "ontario": _NATIONAL_SOURCES + ("onODPRN",),
    "nova-scotia": _NATIONAL_SOURCES + ("nsRatesFatalities",),
    "saskatchewan": _NATIONAL_SOURCES + ("skPubCentre",),
    # The police call list (onOttawaPolice) is collected but not shown, so nothing reads it.
    "ottawa": ("onOttawaPublicHealth", "onOttawaOpenData", "onOttawaParamedic"),
    "winnipeg": ("mbWinnipegOpenData", "mbHarmsReport"),
}
for _national_province in NATIONAL_PROVINCES:
    TARGET_SOURCES.setdefault(_national_province, _NATIONAL_SOURCES)


# Targets whose sources feed separate figures: their cleaner writes whichever files are present, so
# a publish rebuilds with the sources that have a version instead of failing until all of them do.
SEPARABLE_TARGETS = frozenset({"ottawa", "winnipeg"})


def may_be_missing(source_key, targets):
    """Whether a rebuild of `targets` can go ahead without a file for `source_key`: only when every
    one of them that reads it is separable."""
    readers = [target for target in targets if source_key in TARGET_SOURCES[target]]
    return bool(readers) and all(target in SEPARABLE_TARGETS for target in readers)


def targets_for_source(source_key):
    return sorted(t for t, sources in TARGET_SOURCES.items() if source_key in sources)


def sources_for_targets(targets):
    return {s for t in targets for s in TARGET_SOURCES[t]}


def export_data_to_db(only=None, strict=False):
    """Regenerate V1 facts into DataPoints + VisualQuery.

    `only`: iterable of target/province keys (e.g. ["canada"]) to regenerate; None = all targets.
    Only the rows the selected run reproduces -- its (data_source_id, geo) territory + the touched
    visuals' predicates -- are dropped and rewritten, in one transaction, so untouched sources keep
    their rows and a target whose scrape is missing is simply skipped.
    `strict`: re-raise a missing source file instead of skipping (the scrape pipeline materializes
    every declared source, so a missing one is a bug).

    Visual *definitions* (the Visuals rows) are authored separately by `flask define-visuals`; this
    layer reads each row to learn how to map cleaned data into facts.
    """
    from data_viz.database import db
    from data_viz.database.models import DataSources, DataPoints, Visuals, VisualQuery

    writer = FactWriter(db, (DataSources, DataPoints, Visuals, VisualQuery))
    targets = set(only) if only else None

    # Each cleaner emits straight into the writer's buffer (builder(writer, province)).
    for province, builder in V1_DIRECT.items():
        if targets and province not in targets:
            continue
        try:
            builder(writer, province)
        except FileNotFoundError as exc:
            if strict:
                raise
            # Only a *missing scrape* is skipped (the province keeps its existing rows). Any other
            # error (e.g. a cleaner referencing a column the source dropped) is a real defect and is
            # left to propagate rather than silently dropping the province's data.
            logger.warning("Skipping %s: missing scrape (%s)", province, exc)

    writer.finish()


# Test code below
if __name__ == '__main__':
    # The cleaners write straight to the DB now and need an app context + a FactWriter, so run a
    # regeneration via the CLI instead, e.g.:  flask gen-visuals --only canada
    pass