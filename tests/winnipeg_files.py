"""Small hand-made copies of the two files Winnipeg's municipal report is built from, in the
layout the scrapers write (data_scraping/sources/mbWinnipegOpenData.py and mbHarmsReport.py).
Shared by the cleaner and payload tests. Every number and incident here is invented; the two
neighbourhood names are real ones, because the cleaner checks them against the map."""
import os

import pandas

PARAMEDIC = "20260316_20260315_mbWinnipegOpenData.xlsx"     # ends on a Sunday, part-way through March
REPORT = "20261014_20260930_mbHarmsReport.csv"

SPENCE, WEST_BROADWAY = "Spence", "West Broadway"

_PATIENT = ("incident_number", "patient_number", "dispatch_date", "dispatch_time", "age", "gender")
_PLACE = ("ward", "neighbourhood_id", "neighbourhood")


def _row(incident, patient, day, age, gender, hood, **more):
    return {"incident_number": incident, "patient_number": patient, "dispatch_date": day, "dispatch_time": "12:00:00",
            "age": age, "gender": gender, "ward": "Daniel McIntyre" if hood else None,
            "neighbourhood_id": "NE000" if hood else None, "neighbourhood": hood, **more}


# Opioid patients. Monthly: Dec 2025 = 1, Jan 2026 = 6, Feb 2026 = 3; March is not a whole month.
_OPIOID_PATIENTS = [
    (2600100, 1, "2025-12-10", "25 to 29", "Unknown", SPENCE),         # gender not recorded
    (2600001, 1, "2026-01-05", "25 to 29", "Male", SPENCE),
    (2600001, 2, "2026-01-05", "25 to 29", "Male", SPENCE),            # a second patient at the same incident
    (2600002, 1, "2026-01-06", "25 to 29", "Male", SPENCE),
    (2600003, 1, "2026-01-06", "30 to 34", "Female", SPENCE),
    (2600004, 1, "2026-01-07", "30 to 34", "Female", SPENCE),
    (2600005, 1, "2026-01-07", "10 to 14", "Male", SPENCE),
    (2600006, 1, "2026-02-10", "25 to 29", "Female", WEST_BROADWAY),
    (2600007, 1, "2026-02-11", None, "Male", WEST_BROADWAY),           # age not recorded
    (2600008, 1, "2026-02-12", "70 to 74", "Female", None),            # place not recorded
    (2600009, 1, "2026-03-10", "25 to 29", "Male", SPENCE),            # in a whole week, not a whole month
]

_LAST_DAY = (2600013, 1, "2026-03-15", "20 to 24", "Male", SPENCE)

SUBSTANCE_ROWS = [
    *(_row(*patient, substance="Opioids") for patient in _OPIOID_PATIENTS),
    _row(*_OPIOID_PATIENTS[1], substance="Opioids"),                   # the source repeats a row
    _row(*_OPIOID_PATIENTS[1], substance="Crystal Meth"),              # one patient, two substances
    _row(2600010, 1, "2026-02-03", "40 to 44", "Male", WEST_BROADWAY, substance="Alcohol"),
    _row(2600011, 1, "2026-02-04", "20 to 24", "Female", SPENCE, substance="Cocaine"),
    _row(2600012, 1, "2026-02-05", "15 to 19", "Male", SPENCE, substance="Marijuana"),
    _row(*_LAST_DAY, substance="Marijuana"),                           # the table's newest day: Sunday, March 15
]

# Five of January's six opioid patients in Spence were given naloxone, and one of February's. The
# table ends on the same Sunday as the other (each table is whole up to its own newest day).
NALOXONE_ROWS = [
    *(_row(*patient, naloxone_administrations=doses) for patient, doses in zip(_OPIOID_PATIENTS[1:6], (1, 2, 1, 3, 1))),
    _row(*_OPIOID_PATIENTS[7], naloxone_administrations=2),
    _row(*_LAST_DAY, naloxone_administrations=1),
]

REPORT_ROWS = [
    ("deaths", "Confirmed Fatalities", "2025-Q4", 110), ("deaths", "Confirmed Fatalities", "2026-Q1", 99),
    ("deaths", "Suspected Fatalities", "2026-Q1", 12),                          # collected, not read
    ("hospitalizations", "Total", "2026-Q1", 800),                               # collected, not read
    ("overdose_ed_visits", "Total", "2026-Q2", 1400), ("overdose_ed_visits", "Total", "2026-Q3", 1467),
    ("take_home_naloxone_kits", "Total", "2026-Q3", 51000),                      # the province: not read
    ("take_home_naloxone_kits", "Winnipeg", "2026-Q2", 30100), ("take_home_naloxone_kits", "Winnipeg", "2026-Q3", 34258),
]


def write_winnipeg_files(folder, paramedic=True, report=True, report_rows=REPORT_ROWS):
    """Write the chosen files into `folder` and return it."""
    folder = str(folder)
    if paramedic:
        with pandas.ExcelWriter(os.path.join(folder, PARAMEDIC), engine="openpyxl") as book:
            pandas.DataFrame(SUBSTANCE_ROWS, columns=[*_PATIENT, "substance", *_PLACE]).to_excel(
                book, sheet_name="substance_use", index=False)
            pandas.DataFrame(NALOXONE_ROWS, columns=[*_PATIENT, *_PLACE, "naloxone_administrations"]).to_excel(
                book, sheet_name="naloxone", index=False)
    if report:
        pandas.DataFrame(report_rows, columns=["figure", "series", "quarter", "value"]).to_csv(
            os.path.join(folder, REPORT), index=False)
    return folder
