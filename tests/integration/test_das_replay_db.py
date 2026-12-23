import pytest

from data_viz import das_ingest
from data_viz.database import db
from data_viz.database.models import DasSamples
from tests.factories import make_das_sample


def test_das_replay_ingests_published_runs_up_to_target_in_order(db_session, tmp_path, monkeypatch):
    import datetime as dt
    from data_scraping import orchestrator, storage as storage_mod
    from data_viz.database.models import ScrapeRun
    store = storage_mod.LocalStorage(tmp_path / "bucket")
    runs = []
    for i, until in enumerate([dt.date(2025, 1, 31), dt.date(2025, 2, 28), dt.date(2025, 3, 31)], start=1):
        src = tmp_path / f"{i}.xlsx"
        src.write_bytes(b"x")
        key = storage_mod.object_key("scrapes", "nationalDAS", i, dt.date(2026, 9, 8), until, "xlsx")
        store.put(str(src), key)
        run = ScrapeRun(source_key="nationalDAS", trigger="upload", status="published", s3_key=key,
                        data_until=until, scraped_on=dt.date(2026, 9, 8), is_active=(i == 3))
        db.session.add(run)
        db.session.flush()
        runs.append(run)
    ingested, cleared = [], []
    monkeypatch.setattr("data_viz.das_ingest.clear_das_tables", lambda: cleared.append(True))
    monkeypatch.setattr("data_viz.das_ingest.ingest_das_file",
                        lambda path, scraped, until, commit=True: ingested.append((until, commit)))
    orchestrator.rollback_source("nationalDAS", runs[1].id, None, storage=store)
    assert cleared == [True]
    assert ingested == [(dt.date(2025, 1, 31), False), (dt.date(2025, 2, 28), False)]
    assert runs[1].is_active and not runs[2].is_active


def test_clear_das_tables_empties_rows_without_commit(db_session, monkeypatch):
    calls = []
    make_das_sample()
    monkeypatch.setattr(db.session, "commit", lambda: calls.append("commit"))
    das_ingest.clear_das_tables()
    assert DasSamples.query.count() == 0
    assert calls == []


def test_ingest_das_file_commit_false_leaves_transaction_open(db_session, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(das_ingest, "_parse_workbook", lambda p, legacy=False: ({}, {}, {}, [], []))
    monkeypatch.setattr(db.session, "commit", lambda: calls.append("commit"))
    import datetime
    das_ingest.ingest_das_file(str(tmp_path / "x.xlsx"), datetime.date(2026, 1, 1), datetime.date(2025, 12, 31), commit=False)
    assert calls == []


def test_parse_das_filename():
    import datetime
    assert das_ingest.parse_das_filename("20260908_20250131_nationalDAS.xlsx") == (
        datetime.date(2026, 9, 8), datetime.date(2025, 1, 31))


def test_a_replay_adds_the_history_after_the_versions_that_were_live(db_session, tmp_path, monkeypatch):
    """History uploads and legacy-layout months go in last, as history, the way they were published;
    the source's dates end on the target's."""
    import datetime as dt
    from data_scraping import orchestrator, storage as storage_mod
    from data_viz.database.models import DataSources, ScrapeRun
    store = storage_mod.LocalStorage(tmp_path / "bucket")
    runs = {}
    months = [(dt.date(2023, 1, 31), "history"), (dt.date(2024, 11, 29), "history"), (dt.date(2024, 12, 30), "history"),
              (dt.date(2025, 1, 31), "bootstrap"), (dt.date(2025, 2, 28), "upload"), (dt.date(2025, 3, 31), "upload")]
    for i, (until, trigger) in enumerate(months, start=1):
        src = tmp_path / f"{i}.xlsx"
        src.write_bytes(b"x")
        key = storage_mod.object_key("scrapes", "nationalDAS", i, dt.date(2026, 9, 8), until, "xlsx")
        store.put(str(src), key)
        runs[until] = ScrapeRun(source_key="nationalDAS", trigger=trigger, status="published", s3_key=key,
                                data_until=until, scraped_on=dt.date(2026, 9, 8), is_active=(until == dt.date(2025, 3, 31)))
        db.session.add(runs[until])
        db.session.flush()
    ingested = []
    monkeypatch.setattr("data_viz.das_ingest.clear_das_tables", lambda: None)
    monkeypatch.setattr("data_viz.das_ingest.ingest_das_file",
                        lambda path, scraped, until, commit=True, history=False: ingested.append((until, history)))
    orchestrator.rollback_source("nationalDAS", runs[dt.date(2025, 2, 28)].id, None, storage=store)
    assert ingested == [(dt.date(2025, 1, 31), False), (dt.date(2025, 2, 28), False),            # what was live, oldest first
                        (dt.date(2024, 12, 30), True),                                            # then the history: the file
                        (dt.date(2023, 1, 31), True), (dt.date(2024, 11, 29), True)]              # with names before the legacy ones
    assert DataSources.query.filter_by(name=das_ingest.DAS_SOURCE_NAME).one().data_until_str == "February 28, 2025"


# --- which versions a replay loads --------------------------------------------------------------

def _das_run(store, tmp_path, number, until, trigger="upload", finished=None, **extra):
    """A published DAS run with a (placeholder) file in the archive."""
    import datetime as dt
    from data_scraping import storage as storage_mod
    from data_viz.database.models import ScrapeRun
    src = tmp_path / f"{number}.xlsx"
    src.write_bytes(b"x")
    key = storage_mod.object_key("scrapes", "nationalDAS", number, dt.date(2026, 9, 8), until, "xlsx")
    if trigger != "rollback":
        store.put(str(src), key)
    run = ScrapeRun(source_key="nationalDAS", trigger=trigger, status="published", s3_key=key, data_until=until,
                    scraped_on=dt.date(2026, 9, 8), finished_at=finished, **extra)
    db.session.add(run)
    db.session.flush()
    return run


def _record_ingests(monkeypatch):
    ingested = []
    monkeypatch.setattr("data_viz.das_ingest.clear_das_tables", lambda: None)
    monkeypatch.setattr("data_viz.das_ingest.ingest_das_file",
                        lambda path, scraped, until, commit=True, history=False:
                        ingested.append(open(path, "rb").read().decode()))
    return ingested


def _named(store, run, name):
    """Make a run's archived file say which run it is, so a replay can be read back by name."""
    with open(store._path(run.s3_key), "wb") as handle:
        handle.write(name.encode())
    return run


def test_a_replay_leaves_out_a_version_published_after_the_target_with_the_same_date(db_session, tmp_path, monkeypatch):
    """A re-issue of a month (same data-until: tier 2 only warns) that turns out bad. Rolling back to
    the first one must not load the re-issue again on top of it."""
    import datetime as dt
    from data_scraping import orchestrator, storage as storage_mod
    store = storage_mod.LocalStorage(tmp_path / "bucket")
    t = dt.datetime(2026, 10, 1)
    august = _named(store, _das_run(store, tmp_path, 1, dt.date(2026, 8, 31), finished=t), "august")
    first = _named(store, _das_run(store, tmp_path, 2, dt.date(2026, 9, 29), finished=t + dt.timedelta(days=1)), "september")
    reissue = _named(store, _das_run(store, tmp_path, 3, dt.date(2026, 9, 29), finished=t + dt.timedelta(days=2),
                                     is_active=True), "september re-issued")
    ingested = _record_ingests(monkeypatch)
    orchestrator.rollback_source("nationalDAS", first.id, None, storage=store)
    assert ingested == ["august", "september"]
    assert first.is_active and not reissue.is_active and not august.is_active


def test_a_replay_leaves_out_a_version_an_earlier_roll_back_withdrew(db_session, tmp_path, monkeypatch):
    """A, then B (bad) and a roll back to A, then C and D on top of A. While C was live the tables
    held A and C, so rolling back to C must not bring B's samples back."""
    import datetime as dt
    from data_scraping import orchestrator, storage as storage_mod
    store = storage_mod.LocalStorage(tmp_path / "bucket")
    t, day = dt.datetime(2026, 10, 1), dt.timedelta(days=1)
    a = _named(store, _das_run(store, tmp_path, 1, dt.date(2026, 6, 30), finished=t), "A")
    b = _named(store, _das_run(store, tmp_path, 2, dt.date(2026, 7, 31), finished=t + day), "B")
    _das_run(store, tmp_path, 3, dt.date(2026, 6, 30), trigger="rollback", finished=t + 2 * day, rollback_of_run_id=a.id)
    c = _named(store, _das_run(store, tmp_path, 4, dt.date(2026, 8, 31), finished=t + 3 * day), "C")
    _named(store, _das_run(store, tmp_path, 5, dt.date(2026, 9, 29), finished=t + 4 * day, is_active=True), "D")
    assert [run.id for run in orchestrator.live_lineages("nationalDAS")[c.id]] == [a.id, c.id]
    assert orchestrator.live_before(c).id == a.id          # what C replaced: A, not the withdrawn B
    ingested = _record_ingests(monkeypatch)
    orchestrator.rollback_source("nationalDAS", c.id, None, storage=store)
    assert ingested == ["A", "C"]
    assert b.is_active is False and c.is_active


def test_a_version_held_for_a_while_is_placed_by_when_it_went_live(db_session, tmp_path, monkeypatch):
    """Run numbers are not the order things went live in: a run can wait as held while later runs
    are published. finished_at (the moment of the publish) is."""
    import datetime as dt
    from data_scraping import orchestrator, storage as storage_mod
    store = storage_mod.LocalStorage(tmp_path / "bucket")
    t, day = dt.datetime(2026, 10, 1), dt.timedelta(days=1)
    waited = _das_run(store, tmp_path, 1, dt.date(2026, 9, 29), finished=t + 2 * day, is_active=True)   # published last
    early = _das_run(store, tmp_path, 2, dt.date(2026, 8, 31), finished=t)
    assert [run.id for run in orchestrator.live_lineages("nationalDAS")[waited.id]] == [early.id, waited.id]
    assert orchestrator.live_before(early) is None


def test_a_replay_takes_older_data_only_from_months_before_the_target(db_session, tmp_path, monkeypatch):
    import datetime as dt
    from data_scraping import orchestrator, storage as storage_mod
    store = storage_mod.LocalStorage(tmp_path / "bucket")
    t, day = dt.datetime(2026, 10, 1), dt.timedelta(days=1)
    target = _named(store, _das_run(store, tmp_path, 1, dt.date(2026, 6, 30), finished=t), "june")
    _named(store, _das_run(store, tmp_path, 2, dt.date(2026, 9, 29), finished=t + day, is_active=True), "september")
    _named(store, _das_run(store, tmp_path, 3, dt.date(2026, 6, 12), trigger="history", finished=t + 2 * day), "mid june")
    _named(store, _das_run(store, tmp_path, 4, dt.date(2026, 5, 29), trigger="history", finished=t + 2 * day), "may")
    ingested = _record_ingests(monkeypatch)
    orchestrator.rollback_source("nationalDAS", target.id, None, storage=store)
    assert ingested == ["june", "may"]        # mid-June was added while September was live: it is June's own month


# --- the real ingest, through publish and roll back ---------------------------------------------

@pytest.fixture()
def das_env(db_session, tmp_path):
    """The real DAS source and its real rebuilders, on a local archive. The savepoint lets the
    orchestrator's own rollback() undo only what it did (see fake_env in test_scrape_orchestrator_db)."""
    from data_scraping import storage as storage_mod
    for conn in db.engines.values():
        conn.begin_nested()
    return storage_mod.LocalStorage(tmp_path / "bucket")


def _workbook(tmp_path, name, samples):
    from test_das_ingest_db import build_workbook, drug_row, sample_row
    return build_workbook(tmp_path / f"{name}.xlsx", quant=[], nps=[], drugs=[drug_row("COC", "Cocaine")],
                          id_all=[sample_row(number, city=city, returned=returned) for number, city, returned in samples])


def _archived(store, path, until, trigger="upload", status="held"):
    import datetime as dt
    from data_scraping import checks, orchestrator
    from data_viz.database.models import ScrapeRun
    run = ScrapeRun(source_key="nationalDAS", trigger=trigger, status=status, data_until=until,
                    scraped_on=dt.date(2026, 12, 1), content_hash=checks.file_hash(path))
    db.session.add(run)
    db.session.flush()
    run.s3_key = orchestrator._archive(store, run, path, "scrapes")
    db.session.commit()
    return run


def _city(number):
    sample = db.session.get(DasSamples, number)
    return sample.city if sample else None


def test_publishing_older_data_keeps_the_newer_records_and_the_live_version(das_env, tmp_path):
    """_rebuild_das_history, not a stand-in: it must ingest AS history."""
    import datetime as dt
    from data_scraping import orchestrator
    from data_viz.database.models import DataSources
    june = _archived(das_env, _workbook(tmp_path, "june", [("S-1", "Toronto", "2026-06-10")]), dt.date(2026, 6, 30))
    assert orchestrator.publish_run(june.id, storage=das_env).status == "published"
    older = _archived(das_env, _workbook(tmp_path, "december", [("S-1", "Old Town", "2024-12-10"), ("S-7", "Halifax", "2024-12-11")]),
                      dt.date(2024, 12, 30), trigger="history")
    run = orchestrator.publish_run(older.id, storage=das_env)
    assert run.status == "published" and not run.is_active
    assert orchestrator.active_run("nationalDAS").id == june.id
    assert _city("S-1") == "Toronto" and _city("S-7") == "Halifax"         # the newer record stands; the old month is in
    assert DataSources.query.filter_by(name=das_ingest.DAS_SOURCE_NAME).one().data_until_str == "June 30, 2026"


def test_a_real_roll_back_reloads_the_tables_as_they_stood(das_env, tmp_path):
    """The same-date case of the replay, end to end with the real ingest."""
    import datetime as dt
    from data_scraping import orchestrator
    first = _archived(das_env, _workbook(tmp_path, "first", [("S-1", "Toronto", "2026-06-10")]), dt.date(2026, 6, 30))
    orchestrator.publish_run(first.id, storage=das_env)
    reissue = _archived(das_env, _workbook(tmp_path, "reissue", [("S-1", "Hamilton", "2026-06-10"), ("S-5", "Guelph", "2026-06-11")]),
                        dt.date(2026, 6, 30))
    orchestrator.publish_run(reissue.id, storage=das_env)
    assert _city("S-1") == "Hamilton" and _city("S-5") == "Guelph"
    log_row = orchestrator.rollback_source("nationalDAS", first.id, None, storage=das_env)
    assert log_row.status == "published" and orchestrator.active_run("nationalDAS").id == first.id
    assert _city("S-1") == "Toronto" and _city("S-5") is None


def test_a_replay_that_fails_part_way_leaves_the_tables_and_the_live_version_alone(das_env, tmp_path):
    """One transaction: a file that cannot be read in the middle of a replay must not leave the
    Explorer half filled."""
    import datetime as dt
    from data_scraping import orchestrator
    june = _archived(das_env, _workbook(tmp_path, "june", [("S-1", "Toronto", "2026-06-10")]), dt.date(2026, 6, 30))
    july = _archived(das_env, _workbook(tmp_path, "july", [("S-2", "Ottawa", "2026-07-10")]), dt.date(2026, 7, 31))
    august = _archived(das_env, _workbook(tmp_path, "august", [("S-3", "Sudbury", "2026-08-10")]), dt.date(2026, 8, 31))
    for run in (june, july, august):
        orchestrator.publish_run(run.id, storage=das_env)
    with open(das_env._path(july.s3_key), "wb") as handle:
        handle.write(b"not a workbook")
    log_row = orchestrator.rollback_source("nationalDAS", july.id, None, storage=das_env)
    assert log_row.status == "publish_failed"
    assert orchestrator.active_run("nationalDAS").id == august.id
    assert DasSamples.query.count() == 3 and _city("S-3") == "Sudbury"
