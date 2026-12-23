"""Small hand-made copies of the three files Ottawa's municipal report is built from, in the
layout the scrapers write (data_scraping/sources/onOttawa*.py). Shared by the cleaner, payload
and route tests. Every number here is invented."""
import os

import pandas

WEEKLY = "20261123_20261116_onOttawaPublicHealth.csv"
OPEN_DATA = "20261122_20260701_onOttawaOpenData.xlsx"
PARAMEDIC = "20261121_20261117_onOttawaParamedic.xlsx"

WEEKLY_ROWS = [
    ("2026-11-02", "ed_visits", 60), ("2026-11-09", "ed_visits", 58), ("2026-11-16", "ed_visits", 61),
    ("2026-11-02", "deaths", 5), ("2026-11-09", "deaths", 8),     # deaths trail a week behind
]

OPEN_DATA_SHEETS = {
    "confirmed_opioid_ed_visits": [{"month": "2026-02", "visits": 40}, {"month": "2026-03", "visits": 45}],
    "confirmed_opioid_deaths": [{"quarter": "2025-Q4", "deaths": 12}, {"quarter": "2026-Q1", "deaths": 16}],
    "ed_visits_by_neighbourhood": [
        {"neighbourhood_id": 3001, "neighbourhood_name": "Alpha", "years": "2021-2025", "visits": None,
         "rate_per_100k": None},                                    # held back: small count
        {"neighbourhood_id": 3002, "neighbourhood_name": "Beta", "years": "2021-2025", "visits": 42,
         "rate_per_100k": 59.2},
        {"neighbourhood_id": 3003, "neighbourhood_name": "Gamma", "years": "2021-2025", "visits": 7,
         "rate_per_100k": None},                                    # a count with no rate published
    ],
    "opioid_deaths_by_neighbourhood": [
        {"neighbourhood_id": 3001, "neighbourhood_name": "Alpha", "years": "2020-2024", "deaths": 0.2,
         "rate_per_100k": None},
        {"neighbourhood_id": 3002, "neighbourhood_name": "Beta", "years": "2020-2024", "deaths": 2,
         "rate_per_100k": None},
    ],
    "recovered_needles": [
        {"month": "2026-05", "neighbourhood_id": 3001, "needles": 10, "glass_pipes": 1},
        {"month": "2026-05", "neighbourhood_id": 3001, "needles": 5, "glass_pipes": 0},   # second pick-up place
        {"month": "2026-05", "neighbourhood_id": 3002, "needles": 0, "glass_pipes": 2},   # none: no fact
        {"month": "2026-05", "neighbourhood_id": None, "needles": 3, "glass_pipes": 0},   # place not located
        {"month": "2026-06", "neighbourhood_id": 3002, "needles": 20, "glass_pipes": 4},
    ],
    "needle_drop_boxes": [
        {"month": "2026-05", "weight_kg": 100.25}, {"month": "2026-05", "weight_kg": 50.5},
        {"month": "2026-06", "weight_kg": 360.2}, {"month": "2026-06", "weight_kg": None},
    ],
}

PARAMEDIC_SHEETS = {
    "weekly": [{"week_start": "2026-11-09", "calls": 110}, {"week_start": "2026-11-16", "calls": 119}],
    "monthly": [{"month": "2026-09", "calls": 480}, {"month": "2026-10", "calls": 496}],
    "neighbourhoods": [
        {"neighbourhood_id": 3001, "neighbourhood_name": "Alpha", "period_start": "2025-11",
         "period_end": "2026-10", "calls": None, "rate_per_100k": None, "pulled_on": "2026-11-21"},
        {"neighbourhood_id": 3002, "neighbourhood_name": "Beta", "period_start": "2025-11",
         "period_end": "2026-10", "calls": 16, "rate_per_100k": 203.5, "pulled_on": "2026-11-21"},
    ],
}


def _workbook(path, sheets):
    with pandas.ExcelWriter(path, engine="openpyxl") as book:
        for name, rows in sheets.items():
            pandas.DataFrame(rows).to_excel(book, sheet_name=name, index=False)


def write_ottawa_files(folder, weekly=True, open_data=True, paramedic=True):
    """Write the chosen files into `folder` and return it."""
    folder = str(folder)
    if weekly:
        pandas.DataFrame(WEEKLY_ROWS, columns=["week_start", "measure", "count"]).to_csv(
            os.path.join(folder, WEEKLY), index=False)
    if open_data:
        _workbook(os.path.join(folder, OPEN_DATA), OPEN_DATA_SHEETS)
    if paramedic:
        _workbook(os.path.join(folder, PARAMEDIC), PARAMEDIC_SHEETS)
    return folder
