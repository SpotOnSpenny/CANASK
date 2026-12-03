# Open Ottawa: the slower-moving Ottawa Public Health / City of Ottawa tables on substance use --
# confirmed opioid ED visits and deaths, the two ONS-neighbourhood tables, recovered needles and
# pipes, needle drop boxes, and mental / substance use ED rates. (The two WEEKLY suspected-overdose
# tables are their own source, onOttawaPublicHealth.)
#
# All seven are ArcGIS hosted tables and are written as ONE workbook, a sheet per table (TABLES
# below is the whole description: source field -> our column, and what a cell must look like). The
# workbook is written reproducibly (scraping_utilities.workbook), so unchanged data hashes the same.
#
# Change check: each run reads the seven layers' metadata and pulls rows only when one was edited
# after the newest edit we have already seen (`scraped_on` = the latest edit date, UTC). OPH
# republishes several of these every Monday with the same content; the pull then produces an
# identical file, the pipeline records "no new data", and the orchestrator remembers that edit date
# so the following nights are metadata-only again (orchestrator._seen_on).
#
# What is NOT an error: a blank cell where the source suppresses a small count; a source field we do
# not collect yet (logged). What refuses the whole file: a missing field, a malformed period, a
# non-numeric value in a numeric column, a repeated key.
#
# Notes on the data (as of 2026-11): the neighbourhood tables are multi-year snapshots ("2021-2025"),
# not series, with fractional "cumulative" values we cannot yet explain; history is not merged
# across versions here -- every published version stays in the archive.
#
# No Selenium: plain HTTP via scraping_utilities.arcgis, so this module imports on the web image.

# Python Standard Library Imports
import dataclasses
import datetime
import os
import re

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import arcgis, workbook

KEY = "onOttawaOpenData"
_SERVICES = "https://services.arcgis.com/G6F8XLCl5KtAlZ2G/arcgis/rest/services"
_MAX_LISTED = 10
_SYSTEM_FIELDS = {"objectid", "fid", "globalid", "shape__area", "shape__length"}


# --- what a cell must look like -------------------------------------------------------------------
# Each converter returns the cleaned value (None = blank) or raises ValueError.

def _blank(value):
    return value is None or (isinstance(value, str) and not value.replace("\xa0", " ").strip())


def _text(value):
    return None if _blank(value) else str(value).replace("\xa0", " ").strip()


def _number(value):
    if _blank(value):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{value!r} is not a number")
    try:
        return float(value.strip() if isinstance(value, str) else value)
    except ValueError:
        raise ValueError(f"{value!r} is not a number") from None


def _whole(value):
    number = _number(value)
    if number is None:
        return None
    if number < 0 or not number.is_integer():
        raise ValueError(f"{value!r} is not a whole number")
    return int(number)


def _month(value):
    match = re.fullmatch(r"(\d{4})-(\d{1,2})", _text(value) or "")
    if not match or not 1 <= int(match.group(2)) <= 12:
        raise ValueError(f"{value!r} is not a YYYY-MM month")
    return f"{match.group(1)}-{int(match.group(2)):02d}"


def _quarter(value):
    match = re.fullmatch(r"(\d{4})\s*-\s*Q([1-4])", _text(value) or "")
    if not match:
        raise ValueError(f"{value!r} is not a 'YYYY - Qn' quarter")
    return f"{match.group(1)}-Q{match.group(2)}"


def _year(value):
    year = _whole(value)
    if year is None or not 1990 <= year <= 2100:
        raise ValueError(f"{value!r} is not a year")
    return year


def _years(value):
    match = re.fullmatch(r"(\d{4})\s*-\s*(\d{4})", _text(value) or "")
    if not match or int(match.group(1)) > int(match.group(2)):
        raise ValueError(f"{value!r} is not a 'YYYY-YYYY' range")
    return f"{match.group(1)}-{match.group(2)}"


def _required(convert):
    def checked(value):
        cleaned = convert(value)
        if cleaned is None:
            raise ValueError("is blank")
        return cleaned
    return checked


# --- the first day after a period (what "data until" means everywhere in the pipeline) -----------

def _after_month(value):
    year, month = int(value[:4]), int(value[5:7])
    return datetime.date(year + month // 12, month % 12 + 1, 1)


def _after_quarter(value):
    year, quarter = int(value[:4]), int(value[-1])
    return datetime.date(year + quarter // 4, quarter % 4 * 3 + 1, 1)


def _after_year(value):
    return datetime.date(int(str(value)[-4:]) + 1, 1, 1)


@dataclasses.dataclass(frozen=True)
class Table:
    sheet: str
    service: str
    columns: tuple            # ((source field, our column, converter), ...)
    period: tuple             # (our column, "first day after" function): what data_until is read from
    key: tuple = ()           # our columns that must be unique together; () = rows may repeat

    @property
    def layer(self):
        return f"{_SERVICES}/{self.service}/FeatureServer/0"

    @property
    def names(self):
        return tuple(name for _, name, _ in self.columns)


_MENTAL_HEALTH = "of_ED_visits_for_any_mental_or_substance_use_health"
_SELF_HARM = "of_self_harm_related_ED_visits"

TABLES = (
    Table("confirmed_opioid_ed_visits", "Confirmed_Opioid_Overdose_ED_Visits_in_Ottawa", (
        ("Month", "month", _month),
        ("Confirmed_opioid_overdose_related_ED_visits_in_Ottawa_hospitals", "visits", _required(_whole)),
    ), period=("month", _after_month), key=("month",)),
    Table("confirmed_opioid_deaths", "Confirmed_Opioid_related_Deaths_of_Ottawa_Residents_", (
        ("Quarter", "quarter", _quarter),
        ("Confirmed_opioid_related_deaths_in_Ottawa", "deaths", _required(_whole)),
    ), period=("quarter", _after_quarter), key=("quarter",)),
    Table("ed_visits_by_neighbourhood", "Confirmed_Drug_Overdose_ED_Visits_by_ONS_Neighbourhood_of_Patient_", (
        ("Years", "years", _years),
        ("ONS_neighbourhood_ID", "neighbourhood_id", _required(_whole)),
        ("ONS_neighbourhood_name", "neighbourhood_name", _required(_text)),
        ("Cumulative_number_of_overdose_ED_visits_in_Ottawa_hospitals", "visits", _number),
        ("Yearly_average_of_overdose_ED_visits_in_Ottawa_hospitals", "yearly_average", _number),
        ("Average_yearly_rate__per_100_000_population__of_overdose_ED_visits_in_Ottawa_hospitals",
         "rate_per_100k", _number),
    ), period=("years", _after_year), key=("years", "neighbourhood_id")),
    Table("opioid_deaths_by_neighbourhood",
          "Confirmed_opioid_toxicity_deaths_of_Ottawa_residents_by_ONS_neighbourhood_of_incident", (
              ("Years", "years", _years),
              ("ONS_Neighbourhood_ID", "neighbourhood_id", _required(_whole)),
              ("ONS_Neighbourhood_Name", "neighbourhood_name", _required(_text)),
              ("Cumulative_number_of_confirmed_opioid_toxicity_deaths", "deaths", _number),
              ("Yearly_average_of_confirmed_opioid_toxicity_deaths", "yearly_average", _number),
              ("Average_yearly_rate__per_100_000_population__of_confirmed_opioid_toxicity_deaths",
               "rate_per_100k", _number),
          ), period=("years", _after_year), key=("years", "neighbourhood_id")),
    # One row per (who collected, month, nearest intersection) -- but not a key: the source repeats some.
    Table("recovered_needles", "Recovered_Needles_and_Glass_Pipe", (
        ("Source", "source", _required(_text)),
        ("Year_Month", "month", _month),
        ("Total_Needles", "needles", _whole),
        ("Total_Glass_Pipes", "glass_pipes", _whole),
        ("Intersection", "intersection", _text),
        ("X_Coordinate_of_Closest_Intersection", "longitude", _number),
        ("Y_Coordinate_of_Closest_Intersection", "latitude", _number),
        ("Ward_ID", "ward_id", _whole),
        ("Ward_Name", "ward_name", _text),
        ("ONS_Neighbourhood_ID", "neighbourhood_id", _whole),
        ("ONS_Neighbourhood_Name", "neighbourhood_name", _text),
    ), period=("month", _after_month)),
    Table("needle_drop_boxes", "Needle_Drop_Box_Data_by_Month_", (
        ("Source", "source", _required(_text)),
        ("Year_Month", "month", _month),
        ("Total_Weight__Kg_", "weight_kg", _number),
        ("Estimated_Needles_based_on_Weight", "estimated_needles", _number),
    ), period=("month", _after_month), key=("source", "month")),
    # Age-standardised and age-specific yearly rates per 100,000; lb95 / ub95 = the 95% CI bounds.
    Table("mental_health_ed_rates", "Confirmed_ED_Visits_for_Any_Mental_or_Substance_Use_Health_Condition_or_Self-harm", (
        ("Year", "year", _year),
        (f"Age_stand__rates__per_100_000__{_MENTAL_HEALTH}_condition__Ottawa", "any_condition_rate", _number),
        (f"LB_95__CI___Age_stand__rates_{_MENTAL_HEALTH}_condition__Ottawa", "any_condition_rate_lb95", _number),
        (f"UB_95__CI___Age_stand__rates_{_MENTAL_HEALTH}_condition__Ottawa", "any_condition_rate_ub95", _number),
        (f"F05_to_14_Years__Age_specific_rates__per_100_000__{_MENTAL_HEALTH}", "any_condition_rate_05_14", _number),
        (f"F15_to_24_Years__Age_specific_rates__per_100_000__{_MENTAL_HEALTH}", "any_condition_rate_15_24", _number),
        (f"F25_to_44_Years__Age_specific_rates__per_100_000__{_MENTAL_HEALTH}", "any_condition_rate_25_44", _number),
        (f"F45_to_64_Years__Age_specific_rates__per_100_000__{_MENTAL_HEALTH}", "any_condition_rate_45_64", _number),
        (f"F65__Years__Age_specific_rates__per_100_000__{_MENTAL_HEALTH}", "any_condition_rate_65_plus", _number),
        (f"Age_standardized_rates__per_100_000__{_SELF_HARM}__Ottawa_residents", "self_harm_rate", _number),
        (f"LB_95__CI___Age_standardized_rates__per_100_000__{_SELF_HARM}__Ottawa_residents", "self_harm_rate_lb95", _number),
        (f"UB_95__CI___Age_standardized_rates__per_100_000__{_SELF_HARM}__Ottawa_residents", "self_harm_rate_ub95", _number),
        (f"Female_05_to_14_Years___Age_sex_specific_rates__per_100_000__{_SELF_HARM}", "self_harm_rate_female_05_14", _number),
        (f"Female_15_to_24_Years___Age_sex_specific_rates__per_100_000__{_SELF_HARM}", "self_harm_rate_female_15_24", _number),
        (f"Female_25__Years___Age_sex_specific_rates__per_100_000__{_SELF_HARM}", "self_harm_rate_female_25_plus", _number),
        (f"Male_05_to_14_Years___Age_sex_specific_rates__per_100_000__{_SELF_HARM}", "self_harm_rate_male_05_14", _number),
        (f"Male_15_to_24_Years___Age_sex_specific_rates__per_100_000__{_SELF_HARM}", "self_harm_rate_male_15_24", _number),
        (f"Male_25__Years___Age_sex_specific_rates__per_100_000__{_SELF_HARM}", "self_harm_rate_male_25_plus", _number),
    ), period=("year", _after_year), key=("year",)),
)


def _sort_key(row):
    return tuple((value is None, value) for value in row)


def tidy(table, features):
    """One table as (rows, problems, uncollected source fields). Rows are tuples in table.names
    order, sorted; a problem is anything that must stop the file being written."""
    if not features:
        return [], [f"{table.sheet}: the table returned no rows"], []
    missing = [field for field, _, _ in table.columns if field not in features[0]]
    if missing:
        return [], [f"{table.sheet}: field(s) missing: {', '.join(missing)}"], []
    collected = {field for field, _, _ in table.columns}
    extra = sorted(field for field in features[0] if field not in collected and field.lower() not in _SYSTEM_FIELDS)
    rows, problems, seen = [], [], set()
    for attrs in features:
        row, bad = [], False
        for field, name, convert in table.columns:
            try:
                row.append(convert(attrs.get(field)))
            except ValueError as exc:
                problems.append(f"{table.sheet}: {name} {exc}")
                bad = True
        if bad:
            continue
        if table.key:
            key = tuple(row[table.names.index(name)] for name in table.key)
            if key in seen:
                problems.append(f"{table.sheet}: {' / '.join(map(str, key))} appears more than once")
                continue
            seen.add(key)
        rows.append(tuple(row))
    return sorted(rows, key=_sort_key), problems, extra


def data_until(table, rows):
    column, after = table.period
    index = table.names.index(column)
    return max(after(row[index]) for row in rows)


def scrape(ctx):
    infos = {table.sheet: arcgis.layer_info(table.layer) for table in TABLES}
    edited_on = max(arcgis.last_edit_date(info) for info in infos.values())
    if ctx.active and ctx.active.scraped_on and edited_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"Open Ottawa tables last edited {edited_on}, already seen {ctx.active.scraped_on}")

    sheets, problems, until = {}, [], []
    for table in TABLES:
        order_by = infos[table.sheet].get("objectIdField") or "ObjectId"
        rows, table_problems, extra = tidy(table, arcgis.query_all(table.layer, order_by))
        problems.extend(table_problems)
        if extra:
            ctx.log.warning("%s: %s has field(s) not collected yet: %s", KEY, table.sheet, ", ".join(extra))
        if rows:
            sheets[table.sheet] = (table.names, rows)
            until.append(data_until(table, rows))
    if problems:
        more = f" (+{len(problems) - _MAX_LISTED} more)" if len(problems) > _MAX_LISTED else ""
        raise ValueError("Open Ottawa: " + "; ".join(problems[:_MAX_LISTED]) + more)

    newest = max(until)
    path = os.path.join(ctx.work_dir, f"{edited_on:%Y%m%d}_{newest:%Y%m%d}_{KEY}.xlsx")
    workbook.write_workbook(path, sheets)
    return ScrapeResult.new_data(path, newest, edited_on)


# Manual run: python -m data_scraping.sources.onOttawaOpenData  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    ctx = ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)
    try:
        print(scrape(ctx))
    finally:
        ctx.close()
