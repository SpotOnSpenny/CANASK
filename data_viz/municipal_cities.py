###########################################################################################
#                Municipal reports: the cities, one CityReport each                        #
# Everything a city's page says and draws is written here: where its figures come from,     #
# which measures it has, what each tab holds and what the map can show. The page's script   #
# knows no city. To add one: its CityReport here (and in CITIES), a cleaner in              #
# municipal_cleaners.py, an access row in app_config/visuals/, and its boundaries in        #
# static/assets/municipal_geo.json (data_viz/build_municipal_geo.py).                       #
###########################################################################################

from data_viz.municipal_spec import (
    HEALTH_REGION_GEO_TYPE, KILOGRAMS, MANITOBA, MANITOBA_HEALTH_SOURCE, NEIGHBOURHOOD_GEO_TYPE,
    OPH_SOURCE, OTTAWA, OTTAWA_REPORT, PARAMEDIC_SOURCE, PROVINCE_GEO_TYPE, WFPS_NALOXONE_METRIC, WFPS_SOURCE,
    WFPS_SUBSTANCE_METRICS, WINNIPEG, WINNIPEG_NEIGHBOURHOOD_GEO_TYPE, WINNIPEG_REPORT, Basis, Breakdown,
    CityReport, Layer, Measure, Section, Series, Source, Tab, breakdown, chart, hint, hood_chart, note, pending,
    pyramid, ranking)

_DAS = Source("Health Canada", "Drug Analysis Service",
              "https://www.canada.ca/en/health-canada/services/health-concerns/controlled-substances-precursor-chemicals/"
              "drug-analysis-service.html", "Monthly", "das")
_SUPPLY_PENDING = pending(
    ("Drug checking", "Samples brought in by people who use drugs, which give the closest view of the street "
                      "supply."),
    ("Wastewater", "Substances measured in sewage, across the whole city."))


def _das_measure(city):
    return Measure("das", "Seized drug exhibits analysed", "exhibits", "supply", "das", "das_monthly", "das",
                   sub=f"Exhibits submitted from {city} to Health Canada's Drug Analysis Service, by the month "
                       "received. The latest months are left out until their results are back.",
                   short="Seized drug exhibits", bars=True)


# --------------------------------------------------------------------------------------- #
# Ottawa
# --------------------------------------------------------------------------------------- #

_OPEN_OTTAWA = "https://open.ottawa.ca/datasets/ottawa::"


def _open_ottawa(who, what, page, cadence, file="onOttawaOpenData"):
    return Source(who, what, f"{_OPEN_OTTAWA}{page}/about", cadence, file, via="Open Ottawa")


OTTAWA_CITY = CityReport(
    slug="ottawa", name="Ottawa", geo=OTTAWA, report=OTTAWA_REPORT,
    hood_geo_type=NEIGHBOURHOOD_GEO_TYPE, hood_id=int, das_city=("Ottawa", "ON"),
    files=("onOttawaPublicHealth", "onOttawaOpenData", "onOttawaParamedic"),
    summary="Supply signals, harms and interventions. Updated weekly.",
    sources={
        "ed_weekly": _open_ottawa(OPH_SOURCE, "Suspected Drug Overdose Emergency Department Visits in Ottawa",
                                  "suspected-drug-overdose-emergency-department-visits-in-ottawa",
                                  "Weekly, on Mondays", "onOttawaPublicHealth"),
        "deaths_weekly": _open_ottawa(OPH_SOURCE, "Suspected Drug Overdose Deaths in Ottawa",
                                      "suspected-drug-overdose-deaths-in-ottawa", "Weekly, on Mondays",
                                      "onOttawaPublicHealth"),
        "paramedic": Source(PARAMEDIC_SOURCE, "Ottawa's Overdose Overview Dashboard",
                            "https://www.ottawapublichealth.ca/statistics-and-reports/substance-use-health-and-overdose/"
                            "ottawas-overdose-overview-dashboard/", "Weekly", "onOttawaParamedic", via=OPH_SOURCE),
        "confirmed_ed": _open_ottawa(OPH_SOURCE, "Confirmed Opioid Overdose ED Visits in Ottawa",
                                     "confirmed-opioid-overdose-ed-visits-in-ottawa",
                                     "Monthly, several months after the fact"),
        "confirmed_deaths": _open_ottawa(OPH_SOURCE, "Confirmed Opioid related Deaths of Ottawa Residents",
                                         "confirmed-opioid-related-deaths-of-ottawa-residents-",
                                         "Quarterly, several months after the fact"),
        "ed_hood": _open_ottawa(OPH_SOURCE, "Confirmed Drug Overdose ED Visits by ONS Neighbourhood of Patient",
                                "confirmed-drug-overdose-ed-visits-by-ons-neighbourhood-of-patient-",
                                "One figure for a five-year window"),
        "deaths_hood": _open_ottawa(
            OPH_SOURCE, "Confirmed opioid toxicity deaths of Ottawa residents by ONS neighbourhood of incident",
            "confirmed-opioid-toxicity-deaths-of-ottawa-residents-by-ons-neighbourhood-of-incident",
            "One figure for a five-year window"),
        "needles": _open_ottawa("City of Ottawa", "Recovered Needles and Glass Pipes",
                                "recovered-needles-and-glass-pipes", "Monthly, a few months after the fact"),
        "dropbox": _open_ottawa("City of Ottawa", "Needle Drop Box Data by Month", "needle-drop-box-data-by-month",
                                "Monthly, a few months after the fact"),
        "das": _DAS,
    },
    # Only what the page draws; the cleaner also stores monthly paramedic calls and glass pipes
    # recovered, which no chart shows yet.
    series={
        "paramedic_weekly": Series(PARAMEDIC_SOURCE, "paramedic_overdose_calls", "week"),
        "ed_weekly": Series(OPH_SOURCE, "suspected_overdose_ed_visits", "week"),
        "deaths_weekly": Series(OPH_SOURCE, "suspected_overdose_deaths", "week"),
        "confirmed_ed_monthly": Series(OPH_SOURCE, "confirmed_opioid_ed_visits", "month"),
        "confirmed_deaths_quarterly": Series(OPH_SOURCE, "confirmed_opioid_deaths", "quarter"),
        "dropbox_monthly": Series(OPH_SOURCE, "needle_drop_box_weight", "month", KILOGRAMS),
        "needles_monthly": Series(OPH_SOURCE, "needles_recovered", "month"),
    },
    measures=(
        Measure("paramedic", "Paramedic calls for suspected overdose", "calls", "harm", "paramedic",
                "paramedic_weekly", "paramedic", short="Paramedic calls", layer="paramedic",
                sub="From the Ottawa Public Health dashboard, which shows the most recent year."),
        Measure("ed", "Emergency department visits for suspected overdose", "visits", "harm", "ed", "ed_weekly",
                "ed_weekly", short="ED visits (suspected)",
                sub="Counted from the complaint recorded at triage. Some of these visits turn out not to be overdoses."),
        Measure("deaths", "Suspected overdose deaths", "deaths", "harm", "deaths", "deaths_weekly", "deaths_weekly",
                short="Deaths (suspected)",
                sub="Based on the scene or early autopsy findings. A week the source leaves out is drawn as a gap."),
        _das_measure("Ottawa"),
        Measure("needles", "Needles recovered from public places", "needles", "int", "needles", "needles_monthly",
                "needles", short="Needles recovered", bars=True, layer="needles",
                sub="Collected by Needle Hunters, city staff and residents."),
        Measure("confirmed_ed", "Confirmed opioid overdose ED visits", "visits", "harm", "ed", "confirmed_ed_monthly",
                "confirmed_ed", bars=True, layer="ed",
                sub="Monthly counts from hospital records. They cover opioids only and are confirmed months later."),
        Measure("confirmed_deaths", "Confirmed opioid-related deaths", "deaths", "harm", "deaths",
                "confirmed_deaths_quarterly", "confirmed_deaths", bars=True, layer="deaths",
                sub="Quarterly counts for Ottawa residents. They cover opioids only and are confirmed months later."),
        Measure("dropbox", "Needle drop boxes", "kg", "int", "dropbox", "dropbox_monthly", "dropbox",
                sub="Weight collected from public drop boxes each month."),
    ),
    lead=("deaths", "ed", "paramedic", "das", "needles"),
    range_measure="ed",
    overview_note=("Weekly figures are suspected cases. ",
                   "They are revised as cases are confirmed, and the newest weeks change the most."),
    credits=("Ottawa Public Health, the Ottawa Paramedic Service and the City of Ottawa.",
             "Ottawa Public Health, the Ottawa Paramedic Service, the City of Ottawa and Health Canada."),
    disclaimer="These organizations did not review this report and are not responsible for how it presents or "
               "interprets their data. Suspected counts are preliminary and change as cases are confirmed. The "
               "organizations withhold small counts to protect privacy.",
    tabs=(
        Tab("surveillance", "Supply signals", "supply", layer="", sections=(
            Section("What is in the seized drug supply", das=True,
                    sub="Police and border seizures are the only supply signal available for Ottawa today.",
                    items=(chart("das", 170),
                           note("We have not audited these figures for Ottawa yet. ",
                                "Federal agencies based in Ottawa also submit drugs seized elsewhere. Read these as "
                                "exhibits submitted from Ottawa, which may differ from what circulates here."))),
            Section("Most often identified", das=True, items=(ranking(),)),
            Section("Not available for Ottawa yet", items=(_SUPPLY_PENDING,)),
        )),
        Tab("harms", "Harms", "harm", ranged=True, layer="paramedic", sections=(
            # The page follows the pyramid: the pyramid itself, then one section per level, top level first.
            Section("How the harm measures fit together", items=(pyramid(
                (("Suspected deaths", "deaths"), ("Emergency department visits", "ed"), ("Paramedic calls", "paramedic")),
                notes=("Two levels are not drawn because there is no count for them: hospitalizations (not collected "
                       "yet) and overdoses where nobody called for help.",
                       "Adapted from the overdose surveillance pyramid by the University of Alberta, the Canadian "
                       "Centre on Substance Use and Addiction and the University of Calgary.")),)),
            Section("Deaths", dot="deaths", items=(chart("deaths", 150, ranged=True), chart("confirmed_deaths", 150))),
            Section("Emergency department visits", dot="ed",
                    items=(chart("ed", 150, ranged=True), chart("confirmed_ed", 150))),
            Section("Paramedic calls", dot="paramedic", items=(chart("paramedic", 150, ranged=True),)),
            Section("Collected but not shown yet", items=(pending(
                ("Police calls for overdose", "Ottawa Police publish these yearly. They overlap with paramedic calls, "
                                              "and we have not decided how to show them.")),)),
        )),
        Tab("interventions", "Interventions", "int", layer="needles", sections=(
            Section("Needle recovery",
                    sub="More needles recovered can mean more use or more collection. Point at the first chart to "
                        "see that month on the map.",
                    items=(chart("needles", 170, scrub="needles"),
                           hood_chart("needles", "needles", "Needles recovered in {name}",
                                      "The same count for the neighbourhood selected on the map.",
                                      "Select a neighbourhood on the map to add its own monthly count here."),
                           chart("dropbox", 140))),
            Section("Not available for Ottawa yet", items=(pending(
                ("Naloxone given", "Police have recorded this on overdose calls since September 2020. We are holding "
                                   "it until the police data has been reviewed."),
                ("Supervised consumption visits", "We have not found a public source yet."),
                ("Naloxone kits distributed", "We have not found a public source yet.")),)),
        )),
    ),
    layers=(
        Layer("paramedic", "Paramedic calls for suspected overdose", "Paramedic calls", "paramedic",
              PARAMEDIC_SOURCE, "paramedic_overdose_calls",
              (Basis("rate", "Rate", "calls per 100,000 residents", "rates"), Basis("count", "Count", "calls")),
              "Small counts are not published.", "harm",
              # The dashboard's title has named this window's months wrongly more than once, and its
              # own figure is a "last 12 months" measure, so the page does not repeat the months.
              period="latest 12 months"),
        Layer("ed", "Emergency department visits for overdose (confirmed)", "ED visits (confirmed)", "ed_hood",
              OPH_SOURCE, "confirmed_overdose_ed_visits",
              (Basis("rate", "Rate", "visits per 100,000 residents a year", "rates"),
               Basis("count", "Count", "visits over the {years} years")),
              "Counted by where the patient lives. Small counts are not published.", "harm"),
        Layer("deaths", "Opioid toxicity deaths (confirmed)", "Deaths (confirmed)", "deaths_hood",
              OPH_SOURCE, "confirmed_opioid_deaths",
              (Basis("count", "Count", "deaths over the {years} years"),),
              "Counted by where the death happened. Some counts are fractional, and we are checking why with Ottawa "
              "Public Health.",
              "harm"),
        Layer("needles", "Needles recovered from public places", "Needles recovered", "needles",
              OPH_SOURCE, "needles_recovered",
              (Basis("count", "Total", "needles recovered"),
               Basis("permonth", "Per month", "needles a month on average")),
              "A neighbourhood with no needles recorded counts as zero.", "int", timed=True),
    ),
    about=(
        ("Suspected overdose ED visits, weekly", "ed"),
        ("Suspected overdose deaths, weekly", "deaths"),
        ("Paramedic calls for suspected overdose, weekly and by neighbourhood", "paramedic"),
        ("Confirmed opioid overdose ED visits, monthly", "confirmed_ed"),
        ("Confirmed opioid-related deaths, quarterly", "confirmed_deaths"),
        ("Confirmed overdose ED visits by neighbourhood", "ed_hood", "ed"),
        ("Confirmed opioid toxicity deaths by neighbourhood", "deaths_hood", "deaths"),
        ("Needles recovered, monthly and by neighbourhood", "needles"),
        ("Needle drop boxes, monthly", "dropbox"),
        ("Seized drug exhibits", "das"),
    ),
)


# --------------------------------------------------------------------------------------- #
# Winnipeg
# --------------------------------------------------------------------------------------- #
# The paramedic figures count PATIENTS (one per incident and patient number), from 2023. Deaths
# and hospital visits are published for Manitoba as a whole, so they are shown as the province's
# and labelled that way; the pyramid is left out because its levels would not be one place.

_WINNIPEG_OPEN_DATA = "https://data.winnipeg.ca/Fire-and-Paramedic-Service/"
_PATIENTS = "A patient with two substances recorded is counted under each."
_SUBSTANCES = (   # (measure key, the source's word, how the page says it, shown on the map)
    ("opioids", "Opioids", "opioid", True),
    ("meth", "Crystal Meth", "crystal meth", True),
    ("cocaine", "Cocaine", "cocaine", False),
    ("alcohol", "Alcohol", "alcohol", True),
    ("cannabis", "Marijuana", "cannabis", False),
)


def _substance_measure(key, said):
    lead = key == "opioids"
    return Measure(
        key, f"Paramedic patients with {said} use recorded", "patients", "harm", "paramedic" if lead else "hosp",
        f"{key}_weekly" if lead else f"{key}_monthly", "wfps_substance",
        short="Opioid patients" if lead else None, layer=key if lead else None,
        sub=f"Patients for whom a paramedic crew recorded opioid use. {_PATIENTS}" if lead else None)


def _patients_layer(key, label, short, src, metric, note_):
    return Layer(key, label, short, src, WFPS_SOURCE, metric, (Basis("count", "Count", "patients"),), note_, "harm",
                 timed=True)


# No floor on these counts: the Fire Paramedic Service publishes them row by row (each patient with
# the dispatch time, neighbourhood, age group and gender), so the map shows what the source shows.
_WHERE = "Counted by where the paramedics were sent."

WINNIPEG_CITY = CityReport(
    slug="winnipeg", name="Winnipeg", geo=WINNIPEG, report=WINNIPEG_REPORT,
    hood_geo_type=WINNIPEG_NEIGHBOURHOOD_GEO_TYPE, hood_id=str, das_city=("Winnipeg", "MB"),
    files=("mbWinnipegOpenData", "mbHarmsReport"),
    summary="Supply signals, harms and interventions. Updated daily.",
    sources={
        "wfps_substance": Source(WFPS_SOURCE, "Substance Use", _WINNIPEG_OPEN_DATA + "Substance-Use/6x82-bz5y",
                                 "Daily", "mbWinnipegOpenData", via="City of Winnipeg Open Data"),
        "wfps_naloxone": Source(WFPS_SOURCE, "Naloxone Administrations",
                                _WINNIPEG_OPEN_DATA + "Naloxone-Administrations/qd6b-q49i", "Daily",
                                "mbWinnipegOpenData", via="City of Winnipeg Open Data"),
        "mb_report": Source(MANITOBA_HEALTH_SOURCE, "Substance-related Harms Surveillance Report",
                            "https://manitoba.ca/mh/srh-public-report.html", "Quarterly", "mbHarmsReport"),
        "das": _DAS,
    },
    series={
        "opioids_weekly": Series(WFPS_SOURCE, WFPS_SUBSTANCE_METRICS["Opioids"], "week"),
        "naloxone_weekly": Series(WFPS_SOURCE, WFPS_NALOXONE_METRIC, "week"),
        **{f"{key}_monthly": Series(WFPS_SOURCE, WFPS_SUBSTANCE_METRICS[word], "month")
           for key, word, _, _ in _SUBSTANCES[1:]},
        "kits_quarterly": Series(MANITOBA_HEALTH_SOURCE, "take_home_naloxone_kits", "quarter",
                                 geo_type=HEALTH_REGION_GEO_TYPE, geo=WINNIPEG),
        "mb_deaths_quarterly": Series(MANITOBA_HEALTH_SOURCE, "substance_related_deaths", "quarter",
                                      geo_type=PROVINCE_GEO_TYPE, geo=MANITOBA),
        "mb_ed_quarterly": Series(MANITOBA_HEALTH_SOURCE, "overdose_ed_visits", "quarter",
                                  geo_type=PROVINCE_GEO_TYPE, geo=MANITOBA),
    },
    measures=(
        *(_substance_measure(key, said) for key, _, said, _ in _SUBSTANCES),
        Measure("naloxone", "Patients given naloxone by paramedics", "patients", "harm", "ed", "naloxone_weekly",
                "wfps_naloxone", short="Naloxone given", layer="naloxone",
                sub="Each patient is counted once, however many doses were given."),
        _das_measure("Winnipeg"),
        Measure("kits", "Take-home naloxone kits distributed", "kits", "int", "needles", "kits_quarterly",
                "mb_report", short="Naloxone kits", bars=True,
                sub="Kits sent to distribution sites in the Winnipeg health region. Some are handed out elsewhere."),
        Measure("mb_deaths", "Substance-related deaths in Manitoba", "deaths", "harm", "deaths",
                "mb_deaths_quarterly", "mb_report", bars=True,
                sub="All of Manitoba, by quarter. Recent quarters rise as more deaths are confirmed."),
        Measure("mb_ed", "Emergency department visits for overdose in Manitoba", "visits", "harm", "ed",
                "mb_ed_quarterly", "mb_report", bars=True, sub="All of Manitoba, by quarter."),
    ),
    lead=("opioids", "naloxone", "das", "kits"),
    range_measure="opioids",
    overview_note=("Paramedic figures count patients. ",
                   "A call can have more than one patient, and the newest days can still change."),
    credits=("The Winnipeg Fire Paramedic Service and Manitoba Health.",
             "The Winnipeg Fire Paramedic Service, Manitoba Health and Health Canada."),
    disclaimer="These organizations did not review this report and are not responsible for how it presents or "
               "interprets their data. Paramedic records are entered by crews and can be corrected later. "
               "Contains information licensed under the Open Government Licence - Winnipeg.",
    tabs=(
        Tab("surveillance", "Supply signals", "supply", layer="", sections=(
            Section("What is in the seized drug supply", das=True,
                    sub="Police and border seizures are the only supply signal available for Winnipeg today.",
                    items=(chart("das", 170),
                           note("We have not audited these figures for Winnipeg yet. ",
                                "Read these as exhibits submitted from Winnipeg, which may differ from what "
                                "circulates here."))),
            Section("Most often identified", das=True, items=(ranking(),)),
            Section("Not available for Winnipeg yet", items=(pending(
                ("Drug checking", "Street Connections publishes results each quarter. Showing them here needs "
                                  "the health authority's permission."),
                ("Wastewater", "We have not found public measurements for Winnipeg.")),)),
        )),
        Tab("harms", "Harms", "harm", ranged=True, layer="opioids", sections=(
            Section("Opioids", dot="opioids",
                    items=(chart("opioids", 150, ranged=True), chart("naloxone", 150, ranged=True))),
            Section("Who the patients are", sub="By the age and gender the crew recorded.",
                    items=(breakdown("opioids", "naloxone", "meth", "cocaine", "alcohol", "cannabis"),)),
            Section("Other substances", sub=_PATIENTS,
                    items=tuple(chart(key, 120) for key, _, _, _ in _SUBSTANCES[1:])),
            Section("Across Manitoba",
                    sub="Deaths and emergency department visits are published for the province as a whole.",
                    items=(chart("mb_deaths", 140), chart("mb_ed", 140))),
            Section("Not available for Winnipeg yet", items=(pending(
                ("Deaths in Winnipeg", "Manitoba publishes these for the province as a whole."),
                ("Emergency department visits in Winnipeg", "Manitoba publishes these for the province as a whole.")),)),
        )),
        Tab("interventions", "Interventions", "int", layer="", sections=(
            Section("Take-home naloxone", items=(chart("kits", 170),)),
            Section("Not available for Winnipeg yet", items=(pending(
                ("Needles reported to 311", "The city publishes these on its open data site. We do not collect "
                                            "them yet."),
                ("Supervised consumption visits", "We have not found a public source yet.")),)),
        )),
    ),
    layers=(
        _patients_layer("opioids", "Paramedic patients with opioid use recorded", "Opioid patients",
                        "wfps_substance", WFPS_SUBSTANCE_METRICS["Opioids"], _WHERE),
        _patients_layer("naloxone", "Patients given naloxone by paramedics", "Naloxone given", "wfps_naloxone",
                        WFPS_NALOXONE_METRIC, _WHERE),
        _patients_layer("meth", "Paramedic patients with crystal meth use recorded", "Crystal meth patients",
                        "wfps_substance", WFPS_SUBSTANCE_METRICS["Crystal Meth"], _WHERE),
        _patients_layer("alcohol", "Paramedic patients with alcohol use recorded", "Alcohol patients",
                        "wfps_substance", WFPS_SUBSTANCE_METRICS["Alcohol"], _WHERE),
    ),
    breakdowns=(
        *(Breakdown(key, "Opioids" if key == "opioids" else said.capitalize(), "patients", "wfps_substance",
                    WFPS_SOURCE, WFPS_SUBSTANCE_METRICS[word])
          for key, word, said, _ in _SUBSTANCES),
        Breakdown("naloxone", "Naloxone given", "patients", "wfps_naloxone", WFPS_SOURCE, WFPS_NALOXONE_METRIC),
    ),
    # The source's five-year bands, with the sparse ends folded together.
    age_groups=(
        ("Under 15", ("0 to 4", "5 to 9", "10 to 14")),
        *((band, (band,)) for band in ("15 to 19", "20 to 24", "25 to 29", "30 to 34", "35 to 39", "40 to 44",
                                       "45 to 49", "50 to 54", "55 to 59", "60 to 64")),
        ("65 and over", ("65 to 69", "70 to 74", "75 to 79", "80 to 84", "85 to 89", "90 to 94", "95 to 99",
                         "Over 100")),
    ),
    genders=("Female", "Male"),
    about=(
        ("Paramedic patients by substance: weekly, monthly, by neighbourhood, by age and gender", "opioids"),
        ("Patients given naloxone: weekly, by neighbourhood, by age and gender", "naloxone"),
        ("Take-home naloxone kits, quarterly", "kits"),
        ("Deaths and overdose ED visits in Manitoba, quarterly", "mb_deaths"),
        ("Seized drug exhibits", "das"),
    ),
)

CITIES = {city.slug: city for city in (OTTAWA_CITY, WINNIPEG_CITY)}
