# CANASK — updating production

Day-to-day companion to `DEPLOY_LIGHTSAIL.md` (first-time provisioning, TLS, disaster recovery) and
`LAUNCH_TODO.md` (security checklist). This doc is the "how do I ship a change to prod" reference —
**keep it updated as the process changes** (new Makefile targets, new data sources, new conventions).

All `make prod-*` commands are run **on the prod host itself**, from `~/CANASK` (same as
`DEPLOY_LIGHTSAIL.md`), not remotely.

There are three kinds of update:

- **[A — Code-only](#a--code-only-update)**: app/template/JS changes, migrations, manifest edits, an
  already-committed gazetteer refresh. No new raw source data.
- **[B — Data-only](#b--data-only-update)**: a newly scraped/ingested source file (DAS workbook, drug
  checking export, a provincial scrape) needs to land in prod's database. No code changes.
- **[C — Combined](#c--combined-update)**: both at once (e.g. a new cleaner *and* the data it cleans).

## Always: back up first

Regardless of which procedure you're running:

```
make prod-backup > canask-$(date +%F).sql
```

## A — Code-only update

```
cd ~/CANASK
git -c core.sshCommand="ssh -i ~/.ssh/canask_deploy" pull
make prod-up            # rebuilds images and recreates only changed containers
```

The `init` service (part of `prod-up`) automatically runs `db upgrade`, `init-db`, and
`define-visuals`, so schema migrations and manifest changes in `app_config/visuals/*.json` are picked
up on every `prod-up` — no separate step needed, with two exceptions:

- **A release that changes `deploy/nginx/canask.conf`**: run `make prod-restart-nginx` afterwards. The
  file is a single-file bind mount and `prod-up` leaves the nginx container in place, so nginx keeps
  the old file until it restarts (a reload is not enough).
- **A release that changes how a chart's facts are keyed** (a manifest's `geo_type`, `metric`,
  `dimension_type`, ...): the chart has no data from the moment `define-visuals` runs until its target is
  rebuilt. Rebuild it straight after `prod-up`: Publish or Roll back the source on the Data Updates
  page, or `make prod-gen-visuals only=<target>` with the target's files in the container's `output/`.
  The release notes or `DEPLOY_LIGHTSAIL.md` §12 say when this applies (it does for the release that
  moved drug checking from sites to provinces: target `canada`).

`init-db` only bootstraps: once any site admin exists it does nothing, whatever `BOOTSTRAP_ADMIN_*`
still says in `.env.prod`. So the bootstrap admin can change their email or username on the My
account page without affecting the next `prod-up`.

If something regresses, see `DEPLOY_LIGHTSAIL.md` §11 (Rollback / recovery).

## B — Data-only update

`DATA_UPDATES.md` explains every state and button named below; this is the procedure.

A source with a scraper (see the registry in `data_scraping/registry.py`) refreshes itself every night
**once its Scheduled switch is on** — `beat` enqueues a scrape per scheduled source at 01:00
America/Edmonton, validation runs in the `scrape-worker` container, and a clean result publishes itself
(if the source has Auto-publish on) or waits as a **held** run for a site admin's decision. Both
switches are **off** for every source until someone turns them on. Publish a source's first version
before turning Scheduled on: the scraper's "anything new?" check compares with the live version only,
so with nothing published every night repeats the full pull.

The nightly report (06:00) summarizes what ran, what updated, and anything that needs attention. It is
**opt-in**: each site admin who should get it turns it on under My account → Notifications → Pipeline
report, and with nobody subscribed no report is sent. With it on, a data-only update is usually **read
the email**, then open `/v1/admin/data-updates` and click **Publish** on a held run.

To get a scraped source's data sooner than its nightly slot, click **Run now** on its row. **Never
upload a raw BC Coroners or Ottawa paramedic workbook**: only their scrapers merge each pull onto the
history already collected.

Three sources have no scraper and come in by **Upload** on the Data Updates page:

- `drugChecking` — the harmonized workbook, as received.
- `nationalDAS` — the monthly workbook, as received.
- `onODPRN` — odprn.ca turns away automated downloads, so download the "Monthly Data" workbook by hand
  and reshape it first: `python -m data_scraping.sources.onODPRN <downloaded.xlsx>` writes the file to
  upload.

1. **Ingest and spot-check locally first**, in dev, before touching prod (upload it there too, or use
   `make ingest-das` / `make build-visuals` as before — dev is unaffected by any of this).

2. **DAS-specific — refresh the city gazetteer if new cities appeared:**
   ```
   make build-das-gazetteer
   ```
   Hand-add any stragglers it prints to `MANUAL_COORDS` in `data_viz/das_gazetteer.py` and re-run.
   Commit and push the refreshed `data_viz/static/assets/das_city_coords.json` (and any
   `MANUAL_COORDS` edit) — it is a **git-tracked asset**, not something rebuilt against prod. It
   reaches prod via Procedure A on the next code update.

3. **Back up prod** (see [Always: back up first](#always-back-up-first)). With Auto-publish **off** for
   the source (the default), an upload only ever produces a `held` or `rejected` run and never touches
   the live data. With Auto-publish **on**, a file that passes the checks goes live by itself, a first
   version included.

4. **Upload on the Data Updates page**: sign in as a site admin, open `/v1/admin/data-updates`, find the
   source's row, click **Upload**, pick the file and its `data_until` date. The request itself only does
   quick checks (extension, size) and stores the file to the S3 archive's `incoming/` prefix; the new run
   appears in the log as **Validating…** and the page checks on it every 4 seconds until it resolves:
   - **Rejected** — tier-1 structure check failed (missing/renamed column, bad sheet); the run shows the
     problem and, for a renamed column, a same-string-similarity hint. Fix the source file or the
     source's contract in `data_scraping/registry.py` (and its cleaner) and re-upload.
   - **Held** — waiting for a decision: Auto-publish is off for the source (the default), or a tier-2
     check failed (data-until earlier than the live version's, more rows lost than the source's limit,
     BC Coroners history lost). A tier-2 *warning* does not hold a run. Review the check results on the
     row and open **Compare**, then **Publish** or **Discard**.
   - **Published** — Auto-publish was on and no check failed; the affected dashboards are already
     rebuilt.
   - **Failed** — the checks could not be run (the run's details say why). Upload the file again.

   **DAS only — "Older data".** The Upload form asks whether the file is the newest data or older data.
   Choose **Older data** for any month older than the live version (it is required for months before
   December 2024, which are in an older layout). The month is added without changing the live version.
   An older month uploaded as the newest data is held because its data-until is earlier than the live
   version's; **discard it** and upload it again as Older data. (Publish refuses it and says so.)

5. **Verify on the live site** — load the relevant dashboard or DAS Explorer page and confirm the new
   data renders: date range, row counts, and a couple of spot-checked values. If something's wrong,
   open the previous version's details in the run log and click **Roll back to this version** (DAS:
   **Replay the DAS history to here**) — no restore needed, the previous archived version is still
   there. A roll back also turns Auto-publish off for the source.

### Fallback: manual file transfer (no scraper/upload path available)

If you need to bypass the web upload entirely — e.g. debugging the pipeline itself, or a file too large
for a comfortable browser upload — the old scp path still works for getting a file onto the box, but it
no longer ingests itself:

```
scp -i <your-login-key> <file> ubuntu@<static-ip>:~/CANASK/output/    # your own login key, not canask_deploy
make prod-copy-output file=<filename>                                 # host output/ -> the web container
```

From there, run the pre-pipeline CLI commands directly against the container's `output/` copy — this
bypasses the pipeline's validation and S3 archiving entirely, so reserve it for troubleshooting the
pipeline itself, not routine updates:
```
make prod-ingest-das file=<filename>          # DAS workbook, cumulative
make prod-build-visuals                       # any other V1 source: define-visuals then gen-visuals
make prod-gen-visuals only=<target>           # one target only, e.g. only=canada
```
These CLI commands don't create a `ScrapeRun` or archive the file to S3 — they're a direct line to
`gen-visuals`/`ingest-das`, same as before this pipeline existed. Three things to know before using them:

- **Every file the target reads must be in the container's `output/`** (see `TARGET_SOURCES` in
  `data_viz/generate_visuals.py`; British Columbia reads four). A target missing one of its files is
  skipped, and the command still ends with "complete": read its output for the skip line.
- **Anything loaded this way is overwritten by the next Publish or Roll back that rebuilds the same
  target**, because those rebuild from the archive's live version. Upload the same file afterwards so
  the archive and the database agree.
- **Do not use `prod-ingest-das` for a month older than the data already loaded.** It has no
  older-data mode: it would overwrite newer sample records and move the source's dates back. Upload
  the file as Older data instead.

Prefer the Upload modal (step 4 above, uploading straight from your own machine) so the run is recorded,
checked, and shows up in the nightly report.

## C — Combined update

Run **Procedure A first** (so any new cleaner code, manifest changes, or migrations are live), then
**Procedure B** (so the new data is cleaned/ingested with the new code already in place).

## If something goes wrong

- `ingest-das`, `define-visuals`, and `gen-visuals` are all idempotent — a bad data-only update can
  usually be fixed by re-running the same command with corrected input, rather than a full restore.
- For anything more serious (bad app release, corrupted data you can't re-derive, lost instance), see
  `DEPLOY_LIGHTSAIL.md` §11 (Rollback / recovery).
