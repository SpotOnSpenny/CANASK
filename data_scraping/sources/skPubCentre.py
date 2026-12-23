# Saskatchewan Coroners Service: "Confirmed and Suspected Drug Toxicity Deaths" (a PDF report on
# the Saskatchewan Publications Centre, https://publications.saskatchewan.ca/#/products/128069,
# republished about monthly).
#
# The report is a PDF of tables, so it is read with pypdf and each table the cleaner uses is
# rebuilt line by line (parse_tables). The parser finds tables by their TITLES, so new years and
# months are picked up on their own, but a renamed or restructured table needs a code change:
# table_problems() refuses a report whose tables no longer look right instead of writing a
# workbook with holes in it.
#
# The workbook keeps the layout the cleaner's reader expects (generate_visuals.pull_data): one
# sheet per table, the table's title in B1, its column names in row 2, an empty row, then the rows
# behind a running number. Cells are text exactly as the report prints them ("--", "6*").
#
# Change check: one request to the Publications Centre's listing per run; the PDF is downloaded
# only when the listing changed after the version we already hold (`scraped_on` is the listing's
# own "last changed" date, UTC). "Data until" is the date the report says it was updated to.
#
# The Publications Centre's server sends its certificate without the intermediate that signs it
# (browsers fetch it themselves; Python does not), so the request adds that one public DigiCert
# certificate to the usual trust store. Verification stays on. When the site renews under a
# different intermediate the request fails with a certificate error: replace the file in
# scraping_utilities/certs (the new one is named in the site certificate's "CA Issuers" field).
# The file is PEM text named .crt on purpose: *.pem is ignored by git and by the Docker build.
#
# No Selenium; pypdf is imported lazily so this module imports on the web image.

# Python Standard Library Imports
import datetime
import os
import re
import ssl

# External Dependency Imports
import pandas

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import web, workbook

KEY = "skPubCentre"
PRODUCT_ID = 128069
API = "https://publications.saskatchewan.ca/api/v1/products"
INTERMEDIATE_CERT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "scraping_utilities", "certs", "DigiCertGlobalG2TLSRSASHA2562020CA1.crt")
# The tables the cleaner reads (generate_visuals.v1_SK_export_clean), by the key parse_tables
# gives them, with the first column each must have and the fewest rows it has ever had.
NEEDED_TABLES = {
    "Confirmed&SuspectedDrugToxicityDeathsbyMannerofDeath": ("Year", 5),
    "BreakdownofOpioidDrugsIdentifiedinConfirmedDrugToxicityDeathsbyMannerofDeath": ("Year", 16),
    "ConfirmedDrugToxicityDeathsbyPlaceofDeath": ("Location", 100),
}
_UPDATED = re.compile(r"Confirmed Drug Toxicity Deaths Updated\s*[\u2013\u2014-]\s*([A-Z][a-z]+ \d{1,2}, \d{4})")


def _http():
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=INTERMEDIATE_CERT)
    return web.pool(ssl_context=context)


def listing(product):
    """(download format id, the UTC date the listing last changed) for the report's PDF. Raises
    when the listing has no single PDF or no date: reading "unchanged" would skip the source."""
    pdfs = [f for f in product.get("productFormats", []) if f.get("productFormatType") == "PDF"]
    if len(pdfs) != 1:
        raise RuntimeError(f"expected one PDF on the Saskatchewan listing, found {len(pdfs)}")
    try:
        changed = datetime.datetime.fromisoformat(product["activeTimestamp"].replace("Z", "+00:00"))
    except (KeyError, AttributeError, ValueError):
        raise RuntimeError("the Saskatchewan listing has no usable 'last changed' time")
    return pdfs[0]["productFormatId"], changed.astimezone(datetime.timezone.utc).date()


def report_date(pdf_lines):
    """The date the report says its confirmed deaths were updated to (its cover page)."""
    match = _UPDATED.search(" ".join(" ".join(pdf_lines[:60]).split()))
    if not match:
        raise RuntimeError("the report's 'Confirmed Drug Toxicity Deaths Updated' date was not found")
    return datetime.datetime.strptime(match.group(1), "%B %d, %Y").date()


def _add_row(table, cells):
    """`table` with one more row of text cells; a wider row widens the table."""
    return pandas.concat([table, pandas.DataFrame([list(cells)], dtype=object)], ignore_index=True)


def parse_tables(pdf_lines):
    """{table key: DataFrame} for the enabled tables. Row 0 of each frame is its column names;
    every cell is text as the report prints it. (The line-by-line rules below are the original
    scraper's, unchanged.)"""
    # Look for the table titles in the pages of the report
    # Set the enabled/disabled flag to pull additional titles
    titles =[
        {"title": "Confirmed & Suspected Drug Toxicity Deaths by Manner of Death", "enabled": True, "handler": "handle_confirmed_suspected_deaths"}, #0
        {"title": "Breakdown of Opioid Drugs Identified in Confirmed Drug Toxicity Deaths by Manner of Death", "enabled": True, "handler": "handle_manner_breakdown"}, #2
        {"title": "Breakdown of Benzodiazepine Drugs Identified in Confirmed Drug Toxicity Deaths by Manner of Death", "enabled": False, "handler": "handle_manner_breakdown"}, #3
        {"title": "Confirmed Drug Toxicity Deaths Involving Opioid Drugs by Manner of Death, Sex and Race", "enabled": False, "handler": "handle_death_sex_race"}, #4
        {"title": "Confirmed Drug Toxicity Deaths Involving Opioid Drugs by Manner of Death, Sex and Age Group", "enabled": False, "handler": "handle_death_sex_age"}, #5
        {"title": "Confirmed Drug Toxicity Deaths Involving Fentanyl by Manner of Death, Sex and Race", "enabled": False, "handler": "handle_death_sex_race"}, #6
        {"title": "Confirmed Drug Toxicity Deaths Involving Fentanyl by Manner of Death, Sex and Age Group", "enabled": False, "handler": "handle_death_sex_age"}, #7
        {"title": "Confirmed Drug Toxicity Deaths Involving Benzodiazepines", "enabled": False, "handler": "handle_benzo_death"}, #8
        {"title": "Confirmed Drug Toxicity Deaths by Place of Death", "enabled": True, "handler": "handle_place_of_death"}, #9
        {"title": "Number of Confirmed Deaths Where Methamphetamine Toxicity was Part of the Cause of Death", "enabled": False, "handler": "handle_meth_death"}, #10
        {"title": "Breakdown of Fentanyl (F), Carfentanyl (C), Acetylfentanyl (A), Furanylfentanyl (FF), Para-fluorofentanyl (PF) & Methylfentanyl (MF) Identified in Confirmed Drug Toxicity Deaths by Place of Death", "enabled": False, "handler": "handle_place_of_death"}, 
        {"title": "Number of Confirmed Deaths Where Xylazine Toxicity was Part of the Cause of Death", "enabled": False, "handler": "handle_xylazine_death"}, #11
    ]
    enabled_lookup = {title["title"].lower().replace(" ", ""): {"title": title["title"], "handler": title["handler"]} for title in titles if title["enabled"]}

    # Instantiate a list of data frames to hold the tables
    report_tables = {}

    # Instantiate some variables to help with iteration
    searching = True
    join_with_next = False
    header = ""
    end_of_table = ["", " ", "  ", "   ", "/n"]
    table_footnotes = ["Please note", "This current table includes"]
    non_title_indicators = ["updated", "statistics", "shown"]
    title = ""
    previous_title = ""
    title_set = False
    ignore_next = False
    skip_until = 0
    save_table = False
    # Iterate over the lines of the PDF until we find a title
    # Using spaceless titles and lines to account for weird spacing from PyPDF
    for line_index, line in enumerate(pdf_lines):
        spaceless_line = line.lower().replace(" ", "")
        skip_line = False
        # If we find a title, start a new dataframe, also check to ensure the title is not just in a line of other text
        matched_key = next((key for key in enabled_lookup if key in spaceless_line), None)
        if matched_key and searching and not any(indicator in spaceless_line for indicator in non_title_indicators):
            table = pandas.DataFrame({})
            searching = False
            spaceless_match = spaceless_line
            title = enabled_lookup[matched_key]["title"]
            handler = enabled_lookup[matched_key]["handler"]
        elif not searching and line not in end_of_table and not any(footnote in line for footnote in table_footnotes):
            # Add the line to the dataframe until we find the end of the table
            # Check the case for the current title as well and apply the given rules to the data
            match handler:
                case "handle_confirmed_suspected_deaths":
                    # Strip out leading/trailg whitespace and doublespaces
                    line = line.strip().replace("  ", " ")
                    # If the first character is a number, it's the year row so insert a label
                    if line[0].isnumeric():
                        line = "Year " + line
                    # If the line is not the header, then parse the data rows
                    elif line.startswith("Accident"):
                        line = line.replace("Accident", "Accident-Confirmed").strip()
                    elif line.startswith("Suicide"):
                        line=line.replace("Suicide", "Suicide-Confirmed").strip()
                    elif line.startswith("Homicide"):
                        line=line.replace("Homicide", "Homicide-Confirmed").strip()
                    elif line.startswith("Undetermined"):
                        line=line.replace("Undetermined", "Undetermined-Confirmed").strip()
                    elif line.startswith("Confirmed Cases"):
                        line = line.replace("Confirmed Cases", "").strip()
                        reason = line.split()[0]
                        line=line.replace(reason, f"{reason}-Confirmed")
                    elif line.startswith("Suspected"):
                        line = line.replace("Suspected Cases", "").strip()
                case "handle_manner_breakdown":
                    # Strip out leading/trailg whitespace and doublespaces
                    line = line.strip().replace("  ", " ")
                    # Consolidate all the drug lines into one line
                    if not any(manner in line for manner in ["Accident", "Suicide", "Homicide", "Undetermined"]):
                        header = header + line
                        skip_line = True
                    # If it's the first row, clean and add the header, and then the row as is
                    elif any(manner in line for manner in ["Accident", "Suicide", "Homicide", "Undetermined"]) and table.empty:
                        # Separate the header by capital letters
                        exceptions = ["Opioid(Unknown)", "FuranylFentanyl", "FuranylUF-17"]
                        def split_on_caps(header):
                            return re.findall(r'[A-Z][a-z0-9\-\(\)\*]*', header)
                        clean_header_cols = []
                        for col in header.split(" "):
                            if not any(exception in col for exception in exceptions):
                                clean_header_cols.extend(split_on_caps(col))
                            else:
                                while any(exception in col for exception in exceptions):
                                    for exception in exceptions:
                                        if exception in col:
                                            col = col.replace(exception, "")
                                            clean_header_cols.append(exception)
                                clean_header_cols.extend(split_on_caps(col))
                        header = " ".join(clean_header_cols)
                        header = "Year MannerOfDeath " + header.replace(" -", "")
                        table = _add_row(table, header.split(" "))
                        header = ""
                        year = line[:4]                       
                    # If it's not the first data row and a year is there, set the year as that
                    elif any(manner in line for manner in ["Accident", "Suicide", "Homicide", "Undetermined"]) and not table.empty and line[0].isnumeric():
                        year = line[:4]
                    # If it's not the first data row and the year is not there, set the year as the most recent year
                    elif any(manner in line for manner in ["Accident", "Suicide", "Homicide", "Undetermined"]) and not table.empty and not line[0].isnumeric():
                        line = f"{year} {line}"
                case "handle_death_sex_race":
                    # Basic Cleaning  
                    line = line.strip().replace("non -s", "nonS")
                    while "  " in line: 
                        line = line.replace("  ", " ")
                    # If the line is a header
                    if line[0].isnumeric():
                        line = "MannerOfDeath Sex Race " + line
                    # If the line states the manner of death, it's the first line on the chart
                    elif any(manner in line for manner in ["Accident", "Suicide", "Homicide", "Undetermined"]):
                        manner = line.split(" ")[0]
                        sex = line.split(" ")[1]
                        skip_line = True
                    # If the line starts with the sex, then it's another header row and the sex needs to be updated
                    elif line.startswith("Male") or line.startswith("Female"):
                        sex = line
                        skip_line = True
                    # If there's a format error and the line ends with an &, set a flag to add the next line to it
                    elif line.endswith("&"):
                        join_with_next = True
                        previous = line
                        skip_line = True
                    # Otherwise, it's a data line, so we need to concatinate the non-numeric characters to be the "race"
                    else:
                        start = ""
                        # If there was a formating error last line, join the two lines together before looking through it
                        if join_with_next:
                            line = f"{previous} {line}"
                            line = line.replace("non-s", "nonS")
                            join_with_next = False
                        for index, character in enumerate(line):
                            if character.isnumeric() or character == "-":
                                line = f"{manner} {sex} {start.replace(' ', '')} {line[index:]}"
                                break
                            else:
                                start = f"{start}{character}"
                case "handle_death_sex_age":
                    # Basic cleaning
                    line = line.strip()
                    while "  " in line:
                        line = line.replace("  ", " ")
                    # If the line is leftover from the title, skip it
                    if line.startswith("2016 -") and not join_with_next:
                        skip_line = True
                        ignore_next = True
                    # If the line is the years row, add some labels
                    elif line[:4].startswith("2016")and not join_with_next:
                        line = "MannerOfDeath Sex AgeGroup " + line
                    # Otherwise, it's a line of data! And the age group will need to be pushed together and year/manner columns added
                    elif line.startswith("Male") or line.startswith("Female")and not join_with_next:
                        sex = line.split(" ")[0]
                        line = f"{manner} {line.replace(' – ', '-').replace(' +', '+')}"
                    elif line.startswith("Total")and not join_with_next:
                        line = f"{manner} Male&Female {line.replace(' – ', '-').replace(' +', '+')}"                        
                    elif not line[0].isnumeric()and not join_with_next:
                        manner = line.split(" ")[0]
                        sex = line.split(" ")[1]
                        line = line.replace(" – ", "-").replace(" +", "+")
                    # If the line is very short, there was very likely a formatting error and we need to join it with the next line
                    elif len(line) <= 9 and not join_with_next:
                        join_with_next = True
                        previous = line
                        skip_line = True
                    elif join_with_next:
                        line = f"{manner} {sex} {previous}{line}"
                        line = line.replace(' – ', '-')
                        join_with_next = False                        
                    else:
                        line = f"{manner} {sex} {line.replace(' – ', '-').replace(' +', '+').replace(' - ', '-')}"
                case "handle_benzo_death":
                    if title_set == False:
                        title = "Confirmed Drug Toxicity Deaths Involving Benzodiazepines by Manner of Death, Sex and Race"
                        title_set = True
                    # Basic cleaning
                    while "  " in line:
                        line = line.replace("  ", " ")
                    line = line.strip().replace("non -s", "nonS")
                    # If leftover from title, skip!
                    if line.startswith("Race"):
                        skip_line = True
                        ignore_next = True
                    if line.startswith("2024") and not table.empty:
                        skip_line = True
                    # If the line is a header
                    if line[0].isnumeric():
                        line = "MannerOfDeath Sex Race " + line
                    # If the line states the manner of death, it's the first line on the chart
                    elif any(manner in line for manner in ["Accident", "Suicide", "Homicide", "Undetermined"]):
                        manner = line.split(" ")[0]
                        sex = line.split(" ")[1]
                        skip_line = True
                    # If the line starts with the sex, then it's another header row and the sex needs to be updated
                    elif line.startswith("Male") or line.startswith("Female"):
                        sex = line
                        skip_line = True
                    # If there's a format error and the line ends with an &, set a flag to add the next line to it
                    elif line.endswith("&"):
                        join_with_next = True
                        previous = line
                        skip_line = True
                    # Otherwise, it's a data line, so we need to concatinate the non-numeric characters to be the "race"
                    else:
                        start = ""
                        # If there was a formating error last line, join the two lines together before looking through it
                        if join_with_next:
                            line = f"{previous} {line}"
                            line = line.replace("non-s", "nonS")
                            join_with_next = False
                        for index, character in enumerate(line):
                            if character.isnumeric() or character == "-":
                                line = f"{manner} {sex} {start.replace(' ', '')} {line[index:]}"
                                break
                            else:
                                start = f"{start}{character}"
                case "handle_place_of_death" if "breakdown" not in spaceless_match:
                    # Basic cleaning
                    line = line.strip()
                    while "  " in line:
                        line = line.replace("  ", " ")
                    # If the line is a header
                    if line[0].isnumeric():
                        line = "Location " + line
                    # If the line is a data row, loop over the start of the line until we aren't looking at the location anymore
                    elif not line[0].isnumeric():
                        start = ""
                        for index, character in enumerate(line):
                            if character.isnumeric() or character == "-":
                                line = f"{start.replace(' ', '')} {line[index:]}"
                                break
                            else:
                                start = f"{start}{character}"
                case "handle_place_of_death" if "breakdown" in spaceless_match:
                    if title_set == False:
                        title = "Breakdown of Fentanyl (F), Carfentanyl (C), Acetylfentanyl (A), Furanylfentanyl (FF), Para-fluorofentanyl (PF) & Methylfentanyl (MF) Identified in Confirmed Drug Toxicity Deaths by Place of Death"
                        title_set = True
                    # Basic cleaning
                    line = line.strip()
                    while "  " in line:
                        line = line.replace("  ", " ")
                    # If the line is a header, skip it because we'll need to make the header manually
                    if line[0].isnumeric():
                        skip_line = True
                    # If the line is the one containing the drugs then use this to create the header with years
                    if line.startswith("F F C"):
                        years = "Year"
                        year_of_data = 2015
                        for drug in line.split(" "):
                            if drug == "F":
                                year_of_data += 1
                            years = f"{years} {year_of_data}"
                        # Add the header of years to the table
                        table = _add_row(table, years.split(" "))
                        # Add a lable for the row of drugs
                        line = f"Drug {line}"
                    # If the line is a data row, loop over the start of the line until we aren't looking at the location anymore
                    elif not line[0].isnumeric():
                        start = ""
                        for index, character in enumerate(line):
                            if character.isnumeric() or character == "-":
                                line = f"{start.replace(' ', '')} {line[index:]}"
                                break
                            else:
                                start = f"{start}{character}"
                case "meth_death":
                    # Basic cleaning
                    line = line.strip()
                    while "  " in line:
                        line = line.replace("  ", " ")
                    # If the line is leftover from the title then skip it and ignore the next empty line
                    if line.startswith("2016 –") and table.empty:
                        skip_line = True
                        # Manually set the header
                        header = "Year DeathsWhereMethamphetamineToxicityWasSoleCause DeathsWhereCombinedToxicityWithMethamphetamineWasCause Total"
                        # Add the header to the table
                        table = _add_row(table, header.split(" "))
                        # Skip to content
                        for skip_index, line in enumerate(pdf_lines[line_index + 1:]):
                            if line.startswith("2016"):
                                skip_until =  skip_index + line_index
                                break
                    # If the line is a row of non-data silly header formatting, just skip it
                    elif not line[0].isnumeric() and len(table) == 1:
                        skip_line = True
                    # If the row date is the current year, it's the end of the table, and we need to insert a table end indicator line in the lines list
                    elif line.startswith(str(datetime.datetime.now().year)):
                        save_table = True
                case "xylazine_death":
                    # Basic cleaning
                    line = line.strip()
                    while "  " in line:
                        line = line.replace("  ", " ")
                    # Set the table title becasue it appears on multiple rows
                    if not title_set:
                        title = "Number of Confirmed Deaths Where Xylazine Toxicity was Part of the Cause of Death"
                        title_set = True
                        # Manually set the header
                        header = "Year DeathsWhereXylazineToxicityWasSoleCause DeathsWhereCombinedToxicityWithXylazineWasCause Total"
                        # Add the header to the table
                        table = _add_row(table, header.split(" "))
                    if not line[0].isnumeric():
                        skip_line = True
                    if line.startswith(str(datetime.datetime.now().year)): #TODO Fix this, it doesn't work because the last year of data doesn't match the current year, so the table never starts searching again
                        save_table = True
            # Append the line to the table
            if not skip_line:
                table = _add_row(table, line.split(" "))
        # If we find the end of the table
        elif ((not searching) and (line in end_of_table) and (not ignore_next) and (skip_until == 0)) or save_table:
            # If the title is not the same as the last one (ie. a new table), then add the table to the list
            if previous_title.strip().replace(" ", "").replace("–", "-") != title.strip().replace(" ", "").replace("–", "-") :
                # add the table to the list of tables
                report_tables[title.replace(" ", "").replace("–", "-")] = table
            # If the titles do match, and the table is the place of death breakdown, then we need to actually remove the first two rows as headers
            elif previous_title.strip().replace(" ", "").replace("–", "-") == title.strip().replace(" ", "").replace("–", "-") and (handler =="handle_place_of_death" and "breakdown" in spaceless_match):
                report_tables[title.replace(" ", "").replace("–", "-")] = pandas.concat([report_tables[title.replace(" ", "").replace("–", "-")], table.iloc[2:]], ignore_index=True)
            # If the titles do match, then instead concatinate the new table and the last table in the list
            else:
                report_tables[title.replace(" ", "").replace("–", "-")] = pandas.concat([report_tables[title.replace(" ", "").replace("–", "-")], table.iloc[1:]], ignore_index=True)
            # Reset the searching flag
            searching = True
            title_set = False
            previous_title = title
            save_table = False
        elif ignore_next:
            ignore_next = False
            continue
        elif skip_until > 0:
            if line_index == skip_until:
                skip_until = 0
            continue
        else:
            continue
    return report_tables


def as_lists(frames):
    """{table key: (column names, rows)} from parse_tables' frames: plain lists, text cells, None
    where a row is shorter than the widest one."""
    tables = {}
    for key, frame in frames.items():
        rows = [[None if pandas.isna(cell) else str(cell) for cell in row] for row in frame.itertuples(index=False)]
        tables[key] = (rows[0], rows[1:])
    return tables


def table_problems(tables):
    """What would make the workbook unusable by the cleaner: a table it reads that was not found,
    lost its leading column, has ragged rows, or is far shorter than it has ever been."""
    problems = []
    for key, (first_column, fewest_rows) in NEEDED_TABLES.items():
        if key not in tables:
            problems.append(f"table '{key}' was not found (the report has: {', '.join(tables) or 'none'})")
            continue
        header, rows = tables[key]
        if not header or header[0] != first_column:
            problems.append(f"table '{key}' starts with column {header[0] if header else None!r}, expected '{first_column}'")
        if any(not name for name in header):
            problems.append(f"table '{key}' has a row wider than its heading")
        if len(rows) < fewest_rows:
            problems.append(f"table '{key}' has {len(rows)} rows, expected at least {fewest_rows}")
        if any(cell is None for row in rows for cell in row[:len(header)]) or any(len(row) < len(header) for row in rows):
            problems.append(f"table '{key}' has a row with fewer cells than its heading")
    return problems


def sheets_of(tables):
    """The tables in the workbook layout the cleaner's reader expects (see the top of this file)."""
    return {f"Table {number}": ((None, key), [[None] + header, []] + [[n] + row for n, row in enumerate(rows)])
            for number, (key, (header, rows)) in enumerate(tables.items(), start=1)}


def read_tables(path):
    """{table key: (column names, rows)} back from a workbook in that layout, whichever writer made
    it. Read through calamine, so it works on the web image (the Compare view)."""
    tables = {}
    for name, frame in pandas.read_excel(path, engine="calamine", sheet_name=None, header=None, dtype=object).items():
        if frame.shape[0] < 2 or frame.shape[1] < 2 or pandas.isna(frame.iat[0, 1]):
            raise ValueError(f"sheet '{name}' has no table title in B1")
        body = frame.iloc[1:, 1:].dropna(how="all")
        rows = [[None if pandas.isna(cell) else str(cell) for cell in row] for row in body.itertuples(index=False)]
        tables[str(frame.iat[0, 1])] = (rows[0], rows[1:])
    return tables


def validate(path):
    """Tier 1 for an archived or uploaded workbook: the same test the scraper applies. Raises
    ValueError listing every problem."""
    problems = table_problems(read_tables(path))
    if problems:
        raise ValueError("; ".join(problems))


def cells(path):
    """The tables the cleaner reads, cell by cell, for the Compare view: rows by their label (year
    and manner of death together where a table has both), columns by name."""
    out = {}
    for key, (header, rows) in read_tables(path).items():
        if key not in NEEDED_TABLES:
            continue
        labelled = 2 if len(header) > 1 and header[1] == "MannerOfDeath" else 1
        out[key] = {(" ".join(str(cell) for cell in row[:labelled]), column): value
                    for row in rows for column, value in zip(header[labelled:], row[labelled:])}
    return out


def read_pdf_lines(path):
    """Every line of the report's text, page after page. pypdf is imported here so the module
    itself imports on the images that do not have it."""
    from pypdf import PdfReader
    return [line for page in PdfReader(path).pages for line in page.extract_text().split("\n")]


def scrape(ctx):
    http = _http()
    format_id, scraped_on = listing(web.get_json(f"{API}/{PRODUCT_ID}", http=http))
    if ctx.active and ctx.active.scraped_on and scraped_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"Saskatchewan listing last changed {scraped_on}, active version {ctx.active.scraped_on}")
    raw = os.path.join(ctx.work_dir, "sk_report.pdf")
    try:
        web.download(f"{API}/{PRODUCT_ID}/formats/{format_id}/download", raw, http=http)
        pdf_lines = read_pdf_lines(raw)
    finally:
        if os.path.exists(raw):
            os.remove(raw)
    data_until = report_date(pdf_lines)
    tables = as_lists(parse_tables(pdf_lines))
    problems = table_problems(tables)
    if problems:
        raise RuntimeError("Saskatchewan report refused: " + "; ".join(problems))
    path = os.path.join(ctx.work_dir, f"{scraped_on:%Y%m%d}_{data_until:%Y%m%d}_{KEY}.xlsx")
    workbook.write_workbook(path, sheets_of(tables))
    return ScrapeResult.new_data(path, data_until, scraped_on)


# Manual run: python -m data_scraping.sources.skPubCentre  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    print(scrape(ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)))
