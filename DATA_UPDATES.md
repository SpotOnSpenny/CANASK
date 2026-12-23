# Data updates: how a file becomes what the site shows

This is the reference for the scrape pipeline's **state**: what a run is, which states it moves
through, what Upload, Publish, Discard and Roll back each change, and what stays the same. The
day-to-day steps are in `UPDATE_PROD.md` (procedure B); the AWS setup is in `DEPLOY_LIGHTSAIL.md` §12.

The code is in four places:

| File | What it holds |
| --- | --- |
| `data_scraping/registry.py` | Every source: its key, its scraper (or none), its file contract |
| `data_scraping/orchestrator.py` | Every change of a run's state. Nothing else moves a run |
| `data_scraping/checks.py` | The two tiers of checks |
| `data_viz/data_updates.py` | The Data Updates page (`/v1/admin/data-updates`) |

## The four things to keep apart

- **Source**: one kind of file from one publisher, for example `bcCoronersReport`. Its switches
  (Scheduled, Auto-publish) are a row in `source_settings` and both start **off**.
- **Run**: one attempt to bring a file in (a `scrape_runs` row). A run never changes source.
- **Archive**: every file that passes the structure check is stored once, under
  `scrapes/<source>/<run id>_<scraped>_<until>_<source>.<ext>`, and is never overwritten or deleted by
  the app. A file that fails the structure check goes to `rejected/`. An upload waits in `incoming/`
  until a worker has checked it.
- **Live version**: the one run per source with `is_active` set. It answers "which archived file is
  the site built from?". A database index allows at most one per source.

The archive holds files and the database holds which one is live. Neither is enough alone: a database
dump has no files in it, and the archive does not know which file is live.

## A run's states

| Status | Shown as | Meaning | What can happen next |
| --- | --- | --- | --- |
| `validating` | Validating | An upload is saved to `incoming/` and waiting for a worker | Becomes `running` when a worker picks it up. Closed as `failed` if it could not be queued, or after 6 hours with no worker |
| `running` | Running | A worker is scraping or checking | Any of the end states below. Closed as `failed` if it outlives the source's time limit by 15 minutes |
| `no_new_data` | No new data | The source had nothing new, or the file is byte-for-byte the live version | Final. Nothing is archived |
| `rejected` | Rejected | An **uploaded** file failed the structure check (tier 1), or an "Older data" file was not older | Final. The file is kept in `rejected/` for diagnosis |
| `failed` | Failed | The scraper raised, a **scraped** file failed tier 1, the worker was lost, or the run could not start | Final. The traceback is on the run (site admins only) |
| `held` | Held | The file is archived and is waiting for a person | **Publish** or **Discard** |
| `published` | Published | See "Published means three things" below | A live version can later be rolled back to |
| `discarded` | Discarded | A person decided not to use a held file | Final. The file stays in the archive |
| `publish_failed` | Publish failed | The file was accepted but rebuilding the charts from it failed | Final. The previous live version is still live, untouched |

Only the names in `ScrapeRun.STATUSES` and `ScrapeRun.TRIGGERS` can be stored: the model refuses any
other spelling.

### Published means three things

The status is the same; the **trigger** tells them apart.

| Trigger | Shown as | A `published` run of this kind is |
| --- | --- | --- |
| `schedule`, `manual`, `upload`, `bootstrap` | Scheduled, Run now, Upload, Bootstrap | A version that **was or is live**. These four are `ScrapeRun.LIVE_TRIGGERS` |
| `history` | Upload (older data) | Older data added underneath the live version. It was **never live** and never will be |
| `rollback` | Roll back | The **log entry** of a roll back. It has no file of its own; `rollback_of_run_id` names the version that was made live again |

Everything that asks "which versions were live?" filters on `LIVE_TRIGGERS`: the list of versions you
can roll back to, Compare's "version before", the report's staleness clock, the "new data" emails and
the DAS replay. If you add a trigger, decide which side of that line it is on.

## How a file comes in

### A scrape (nightly, or Run now)

1. **Lock.** One run per source at a time. If another run of the source holds the lock (or a worker
   that was killed left it behind), this run is recorded as `failed` with "Not run: another run of this
   source was in progress" and does **not** count as a failure. The lock clears by itself after the
   source's time limit plus five minutes.
2. **Scrape.** The scraper is given the live version's dates so it can ask the source "anything new?"
   before downloading. If not: `no_new_data`.
3. **Tier 1, structure.** Required sheets and columns, column types. A failure archives the file to
   `rejected/` and the run is `failed`. New columns or new category values pass with a notice. A typed
   column with a few cells that cannot be read passes with a **warning** that counts them and shows
   examples (5% or more is a failure).
4. **Tier 2, against the live version.** Identical content: `no_new_data`, nothing archived. "Data
   until" going backwards, or too many rows lost: **hold**. Changed values in settled periods: a
   warning. Skipped when the source has no live version yet.
5. **Archive** to `scrapes/`.
6. **Hold or publish.** The run publishes itself only when tier 2 said "ok" **and** Auto-publish is on
   for the source. Everything else is `held`, including any answer the code does not recognise.

### An upload

The same pipeline, started from the page. The web request only checks the extension and size, saves
the file to `incoming/` and creates the run as `validating`; a worker does steps 3 to 6. The two
differences from a scrape:

- A file that fails tier 1 is `rejected` (not `failed`) and does not count towards the automatic pause.
- An upload's "scraped" date is the day it was uploaded, which says nothing about what the source
  holds. So while an upload is the live version, the next scrape is given **no** "already seen" date:
  it pulls the source in full and tier 2 decides whether anything changed.

If the task cannot be queued (the broker is down), the run is closed as `failed` straight away and the
upload form says so.

### An "Older data" upload (DAS only)

For a month older than data already loaded. Chosen in the Upload form ("Older data"); stored with the
trigger `history`.

- It must be from a **month before** the live version's month. The comparison is by month, not by
  day, because the DAS ingest replaces rows by month: a mid-month file would rewrite the live month.
- It is checked in the layout of its own month (the workbook's layout changed in December 2024).
- There is no tier 2: there is nothing to compare an older month with.
- A file whose content is already held or published is `no_new_data`.
- Publishing it **adds** its month. A sample that a newer month also lists keeps the newer record. The
  live version, the source's dates and the "new data" emails do not change.
- The month rule is asked again at Publish, because the live version may have changed while the file
  was held.

## Decisions on a held run

**Publish** makes the run the live version and rebuilds the charts that read the source, in one
database transaction: the flip of `is_active` is committed together with the rebuilt data. If the
rebuild fails, the transaction is undone, the run becomes `publish_failed` and the previous version is
still live with its data intact.

Publish is refused, with the reason shown in the confirmation, when the held run's "data until" is
**older than the live version's**. Held runs can pile up, and each was checked against whatever was
live when it was held; the rule is asked again against what is live now. A held run with the *same*
date can be published (a corrected re-issue). To go back to earlier data, use Roll back; to add an
older DAS month, upload it as Older data.

**Discard** only changes the run's status. The file stays in the archive and can still be downloaded.

Both write a `UserActivity` row. What the cleaners warn about during a rebuild (lines they print
starting with `!`, such as "3 rows left out") is kept on the run as a `rebuild` warning, so it shows in
the run's details and in the nightly report.

## Roll back

Roll back makes an earlier **live** version live again. It:

1. adds a `rollback` run to the log, naming the version it went back to;
2. flips `is_active` to that version;
3. rebuilds from that version's archived file;
4. turns **Auto-publish off** for the source, so the next night's scrape of the same bad data waits for
   a person instead of going live again.

Steps 1 to 3 are one transaction, as for Publish. A failure leaves the version that was live, live.

A roll back never deletes anything: the version rolled away from stays in the archive and in the log
as `published`, and you can roll "forward" to it again.

### DAS: a roll back is a replay

The DAS tables are cumulative: each monthly workbook replaces the samples it lists and leaves the
rest. So "the tables as they stood when version X was live" cannot be had from X's file alone. A DAS
roll back **empties the tables and loads them again from the archive**, in one transaction:

1. **X's lineage**: the versions that were live, in order, up to X. A version that an earlier roll back
   withdrew is not in it, and neither is a version that went live after X, even one with the same
   "data until" date. The order is the moment each went live, not the run number (a run can wait as
   held while later runs are published).
2. **Older data**: every published Older-data run from a month before X's month.
3. Current-layout files go in first, oldest first; legacy-layout files after them, because a
   legacy month's drug list has no everyday names and must take them from the newer lists.
4. The source's dates are set from X.

The button reads "Replay the DAS history to here". It takes longer than a V1 roll back.

## What "failed" costs: the automatic pause

Three failures in a row turn a source's **Scheduled** switch off (the row shows why). What counts:

| Counts | Does not count |
| --- | --- |
| The scraper raised | An upload that was rejected or failed |
| A scraped file failed tier 1 | A run skipped because the lock was held |
| The archive or tier 2 failed after tier 1 passed | An upload no worker picked up |
| A nightly publish that ended `publish_failed` | |
| A scheduled or manual run whose worker was lost | |

The count goes back to zero only when a run gets all the way through: `no_new_data`, `held` or
`published`. Passing tier 1 is not enough.

## Runs that stop moving

An hourly task (`sweep_stuck_runs`) closes runs nothing else will ever finish:

- `running` for longer than the source's time limit plus 15 minutes: "worker lost".
- `validating` for longer than 6 hours: "never picked up by a worker". Upload the file again.

## What is sent about it

- **Nightly report** (06:00, site admins who switched it on under My account → Notifications): every
  run that **started or finished** in the last 24 hours. A version held one night and published by
  hand the next morning therefore appears twice: as held, then as updated. A source is "stale" when
  its last live version is older than its expected cycle; a roll back and Older data do not reset
  that clock.
- **"New data" email** (07:00, any user following a source): sent when the source's live version is a
  newer run than the last one the user was told about, and it came in as new data. Roll backs,
  bootstrap and Older data send nothing.

A site admin outside a restricted source's agreement sees none of its runs, on the page or in either
email.

## Rules that must stay true

1. Only `orchestrator.py` changes a run's status or `is_active`.
2. At most one live version per source, and it is always a `published` run with a live trigger.
3. A flip of `is_active` commits together with the rebuild, or not at all.
4. Nothing publishes itself unless tier 2 said "ok" and Auto-publish is on.
5. Publish never moves the site to older data. Roll back is the only way back.
6. The app never overwrites or deletes an archived file.
7. A history run never becomes the live version and is never a roll back target.

Each has tests in `tests/integration/test_scrape_orchestrator_db.py`,
`tests/integration/test_das_replay_db.py` and `tests/routes/test_data_updates_routes.py`.

## Things not to do

- **Do not upload a raw BC Coroners workbook or a raw Ottawa paramedic workbook.** Their scrapers merge
  each pull onto the live version's history; an upload skips the merge. A raw BC Coroners file is held
  by the history check: discard it. Use Run now instead.
- **Do not switch Scheduled on before the first version is published.** The scraper's "anything new?"
  check compares with the live version only, so with nothing live (or with a run waiting as held) every
  night repeats the full pull. Publish or discard a held run the same day.
- **Do not fix data with `make prod-build-visuals` or `make prod-ingest-das`** except to debug the
  pipeline: they create no run and archive nothing, and the next Publish rebuilds from the archive.
