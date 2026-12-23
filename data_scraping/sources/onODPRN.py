# Ontario Drug Policy Research Network (ODPRN): the Office of the Chief Coroner's monthly opioid
# and suspect drug-related death data (https://odprn.ca/occ-opioid-and-suspect-drug-related-death-data/,
# the "Monthly Data" workbook).
#
# UPLOAD-ONLY. odprn.ca sits behind a bot check that turns away the pipeline's headless browser
# (and any plain request), and that check is theirs to lift, not ours to get around. So there is no
# scrape(): someone downloads the "Monthly Data" workbook in their own browser, runs it through
# this module, and uploads the result on the Data Updates page:
#
#     python -m data_scraping.sources.onODPRN <downloaded.xlsx> [--until YYYY-MM-DD] [--out DIR]
#
# The downloaded workbook is laid out for reading (title rows, merged year headings, footnotes);
# clean_workbook() reshapes the two sheets the cleaner reads into plain tables:
#   "Provincial Substance Toxicity": year, month, opioid confirmed, opioid probable, stimulant, other drug
#   "PHU Confirmed & Probable":      date (YYYYMM), one column per public health unit, All
# "*" is the source's marker for a figure it is not publishing yet and is kept as text.
#
# No Selenium, and pandas reads the download through calamine (the source saves it in Excel's
# "strict" format, which openpyxl cannot open).

# Python Standard Library Imports
import datetime
import os

# External Dependency Imports
import pandas

# Internal Dependency Imports
from data_scraping.scraping_utilities import workbook

KEY = "onODPRN"
PROVINCIAL, PHU = "Provincial Substance Toxicity", "PHU Confirmed & Probable"
PROVINCIAL_COLUMNS = ["year", "month", "opioid confirmed", "opioid probable", "stimulant", "other drug"]


def clean_workbook(raw_path):
    """{sheet name: DataFrame} for the two sheets the cleaner reads, reshaped from the download.
    Raises when either sheet is missing: a workbook with one of them would read as a real file."""
    clean_data = {}
    data = pandas.read_excel(raw_path, engine="calamine", sheet_name=None)
    for sheet in data.keys():
        if sheet == PROVINCIAL:
            clean_data[sheet] = data[sheet].dropna(how="all")
            clean_data[sheet] = clean_data[sheet].iloc[3: -3]
            clean_data[sheet].iloc[:, 0] = clean_data[sheet].iloc[:, 0].ffill()
            clean_data[sheet].columns = PROVINCIAL_COLUMNS
        if sheet == PHU:
            clean_data[sheet] = data[sheet].dropna(how="all")
            clean_data[sheet] = clean_data[sheet].iloc[1: -3]
            clean_data[sheet] = clean_data[sheet].drop(clean_data[sheet].index[1]).drop(clean_data[sheet].index[3])
            clean_data[sheet] = clean_data[sheet].transpose().reset_index(drop=True)
            clean_data[sheet].columns = clean_data[sheet].iloc[0]
            clean_data[sheet] = clean_data[sheet].drop(clean_data[sheet].index[0])
            clean_data[sheet].iloc[:, 0] = clean_data[sheet].iloc[:, 0].ffill()
            clean_data[sheet].iloc[:, 1] = clean_data[sheet].iloc[:, 1].apply(lambda x: f"{x:02}")
            clean_data[sheet]["date"] = clean_data[sheet].apply(lambda row: f"{row.iloc[0]}{row.iloc[1]}", axis=1)
            clean_data[sheet] = clean_data[sheet].drop(clean_data[sheet].columns[0], axis=1)
            cols = clean_data[sheet].columns.tolist()
            cols = cols[-1:] + cols[:-1]
            clean_data[sheet] = clean_data[sheet][cols]
    missing = [sheet for sheet in (PROVINCIAL, PHU) if sheet not in clean_data]
    if missing:
        raise ValueError(f"the workbook has no sheet named {', '.join(missing)} (it has: {', '.join(data)})")
    return clean_data


def newest_month(sheets):
    """First day of the newest month the health-unit sheet covers."""
    newest = str(int(pandas.to_numeric(sheets[PHU]["date"]).max()))
    return datetime.date(int(newest[:4]), int(newest[4:6]), 1)


def _cell(value):
    """A cell for the workbook: whole numbers as ints, "*" and names as text, blanks empty."""
    if value is None or (isinstance(value, float) and value != value):
        return None
    number = pandas.to_numeric(value, errors="coerce")
    if number == number:
        return int(number) if float(number).is_integer() else float(number)
    return str(value)


def convert(raw_path, out_dir, until=None, scraped_on=None):
    """Write the cleaned workbook for a downloaded one and return its path. `until` defaults to
    the newest month in the data; the name follows the pipeline's <scraped>_<until>_<source>."""
    sheets = clean_workbook(raw_path)
    until = until or newest_month(sheets)
    scraped_on = scraped_on or datetime.date.today()
    path = os.path.join(out_dir, f"{scraped_on:%Y%m%d}_{until:%Y%m%d}_{KEY}.xlsx")
    workbook.write_workbook(path, {
        name: ([str(column) for column in frame.columns],
               [[_cell(value) for value in row] for row in frame.itertuples(index=False)])
        for name, frame in sheets.items()})
    return path


# Manual run: python -m data_scraping.sources.onODPRN <downloaded.xlsx> [--until YYYY-MM-DD] [--out DIR]
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Clean a downloaded ODPRN 'Monthly Data' workbook for upload.")
    parser.add_argument("downloaded", help="the workbook as downloaded from odprn.ca")
    parser.add_argument("--until", type=datetime.date.fromisoformat, help="data until (YYYY-MM-DD); default: the newest month in the data")
    parser.add_argument("--out", default=os.path.join(os.getcwd(), "output"), help="folder to write into (default: ./output)")
    options = parser.parse_args()
    print(convert(options.downloaded, options.out, until=options.until))
