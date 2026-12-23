# Development
dev-up:
	docker compose --env-file app_config/.env.dev -f docker-compose.yml -f docker-compose.dev.yml up --build

dev-down:
	docker compose --env-file app_config/.env.dev -f docker-compose.yml -f docker-compose.dev.yml down

web-logs:
	docker compose --env-file app_config/.env.dev -f docker-compose.yml -f docker-compose.dev.yml logs -f web

worker-logs:
	docker compose --env-file app_config/.env.dev -f docker-compose.yml -f docker-compose.dev.yml logs -f worker

scrape-logs:
	docker compose --env-file app_config/.env.dev -f docker-compose.yml -f docker-compose.dev.yml logs -f scrape-worker

# Tests. The `test` service image layers pytest onto the webapp requirements
# (docker-compose.test.yml); tests/conftest.py rewrites the database name in
# DATABASE_URL to <name>_test before the app imports, so the dev DB is never touched.
# `run --rm` works without a running dev stack (compose auto-starts db) and shares the
# dev compose project, so an already-running db container is reused.
TESTC = docker compose --env-file app_config/.env.dev -f docker-compose.yml -f docker-compose.dev.yml -f docker-compose.test.yml

# Full suite. Usage: make test          -> everything
#                    make test k=das    -> pytest -k "das"
test:
	$(TESTC) run --rm test pytest -v $(if $(k),-k "$(k)")

# Pure unit tests only: no DB started, fast inner loop.
test-fast:
	$(TESTC) run --rm --no-deps test pytest tests/unit -v

# The JavaScript unit tests (tests/js, node's built-in runner; needs node 20+ on the host -- the
# test image has no node). The *.dom.test.js files use jsdom, installed on first run from
# package-lock.json. CI runs the same files through tests/unit/test_js_units.py after `npm ci`.
test-js:
	@test -d node_modules/jsdom || npm ci --no-audit --no-fund
	node --test tests/js/*.test.js

# Full suite with a line-by-line coverage report.
test-cov:
	$(TESTC) run --rm test pytest -v --cov=data_viz --cov-report=term-missing

# Full suite + report files: htmlcov/index.html (browsable per-line coverage) and
# pytest-results.xml (junit, same format CI uploads). Both are gitignored.
test-report:
	$(TESTC) run --rm test pytest -v --cov=data_viz --cov-report=html --junitxml=pytest-results.xml
	@echo ""
	@echo "Coverage report: htmlcov/index.html"
	@echo "JUnit results:   pytest-results.xml"

# Production. APP_ENV_FILE makes the base compose load .env.prod (not .env.dev) into the app services;
# the prod override adds the nginx TLS front, the one-shot init bootstrap, Redis auth, and restart
# policies. The init service auto-runs `db upgrade` + `init-db` + `define-visuals` on `prod-up`.
PROD = APP_ENV_FILE=app_config/.env.prod docker compose --env-file app_config/.env.prod -f docker-compose.yml -f docker-compose.prod.yml

prod-up:
	$(PROD) up --build -d

prod-down:
	$(PROD) down

prod-logs:
	$(PROD) logs -f

# Bring up ONLY the database first (for restoring a dump into a fresh volume before the app starts).
prod-db-up:
	$(PROD) up -d db

# Load a Postgres dump captured with `make prod-backup` (or pg_dump elsewhere). Usage: make prod-restore DUMP=backup.sql
# ON_ERROR_STOP + --single-transaction: psql's default is to keep going past failed statements and
# exit 0, which would report a silently partial restore as success.
prod-restore:
	$(PROD) exec -T db sh -c 'psql -v ON_ERROR_STOP=1 --single-transaction -U $$POSTGRES_USER $$POSTGRES_DB' < "$(DUMP)"

# Dump the running database to stdout -> a file. Usage: make prod-backup > canask-$(date +%F).sql
# The @ is load-bearing: without it make echoes the recipe to stdout, which lands as the first line
# of the redirected dump and corrupts every backup (deploy/backup.sh pipes this into gzip).
prod-backup:
	@$(PROD) exec -T db sh -c 'pg_dump -U $$POSTGRES_USER $$POSTGRES_DB'

# Manual maintenance against prod (the init service already runs these on prod-up).
prod-migrate:
	$(PROD) exec web flask db upgrade

prod-build-visuals:
	$(PROD) exec web flask define-visuals
	$(PROD) exec web flask gen-visuals

# Rebuild one target's data from the files in the web container's output/ (no define-visuals).
# Usage: make prod-gen-visuals only=canada
prod-gen-visuals:
	$(PROD) exec web flask gen-visuals $(if $(only),--only $(only))

# nginx's config is a single-file bind mount: after a pull that changes deploy/nginx/canask.conf the
# container keeps the old file until it is restarted (a reload is not enough).
prod-restart-nginx:
	$(PROD) restart nginx

# Ingest a newly-transferred DAS workbook into prod's das_* tables (mirrors dev's `ingest-das`).
# Usage: make prod-ingest-das [file=20260908_20260731_nationalDAS.xlsx]
prod-ingest-das:
	$(PROD) exec web flask ingest-das $(if $(file),--file "$(file)")

# One-time: archive output/ files to the scrape store (S3) as each source's initial active version.
prod-bootstrap-sources:
	$(PROD) exec web flask bootstrap-sources

# Copy source file(s) already scp'd into this host's ~/CANASK/output/ into the running web
# container's output/ dir. Prod has no bind mount and .dockerignore excludes output/ from the
# image, so new scraped/ingested files never arrive automatically -- see UPDATE_PROD.md.
# With no file= given, copies everything in output/ -- note the trailing "/." on the source:
# docker cp's trailing "/" (unlike scp/rsync) still copies the directory itself, nesting the
# files one level too deep; "/." is what makes it copy the directory's *contents*.
# Usage: make prod-copy-output [file=20260908_20260731_nationalDAS.xlsx]
prod-copy-output:
	$(PROD) exec web mkdir -p output
	$(PROD) cp output/$(if $(file),$(file),.) web:/canask_webapp/output/

prod-clear-invites:
	$(PROD) exec web flask clear-invites $(if $(email),--email "$(email)")

# Break-glass set/rotate of the shared site admin key. Default: generates and prints a strong
# secret once. Usage: make prod-rotate-site-admin-key [key=...]
prod-rotate-site-admin-key:
	$(PROD) exec web flask rotate-site-admin-key $(if $(key),--key "$(key)")

# Restricted data sources (data sharing agreements), prod. See the dev targets of the same names.
# Usage: make prod-source-access [source="Source Name"]
#        make prod-set-group-role email=a@b.org group="Group Name" role="Data Owner" | remove=1
#        make prod-set-group-source group="Group Name" source="Source Name" [remove=1]
# Only remove=1 removes: any other value (remove=0, remove=no) is ignored, never read as "remove".
prod-source-access:
	$(PROD) exec web flask source-access $(if $(source),"$(source)")

prod-set-group-role:
	$(PROD) exec web flask set-group-role "$(email)" "$(group)" $(if $(filter 1,$(remove)),--remove,"$(role)")

prod-set-group-source:
	$(PROD) exec web flask set-group-source "$(group)" "$(source)" $(if $(filter 1,$(remove)),--remove)

clear-cache:
	docker compose --env-file app_config/.env.dev exec web rm -rf data_viz/static/.webassets-cache
	docker compose --env-file app_config/.env.dev exec web rm -f data_viz/static/assets/main.css
	docker compose --env-file app_config/.env.dev exec web rm -f data_viz/static/assets/main.js

# Database
new-migration:
	docker compose --env-file app_config/.env.dev exec web flask db migrate -m "$(msg)"
	docker compose --env-file app_config/.env.dev exec web flask db upgrade

migrate:
	docker compose --env-file app_config/.env.dev exec web flask db upgrade

seed:
	docker compose --env-file app_config/.env.dev exec web flask seed-db

define-visuals:
	docker compose --env-file app_config/.env.dev exec web flask define-visuals

gen-visuals:
	docker compose --env-file app_config/.env.dev exec web flask gen-visuals

# Sync visual definitions from the manifests, then (re)generate their data points.
build-visuals: define-visuals gen-visuals

# Ingest the monthly Drug Analysis Service workbook into the das_* row-level tables.
ingest-das:
	docker compose --env-file app_config/.env.dev exec web flask ingest-das

# One-time: archive output/ files to the scrape store (S3) as each source's initial active version.
bootstrap-sources:
	docker compose --env-file app_config/.env.dev exec web flask bootstrap-sources

# Rebuild the DAS city gazetteer (static/assets/das_city_coords.json) after an ingest
# introduces new cities. Needs output/geonames_CA.zip (GeoNames CA dump).
build-das-gazetteer:
	docker compose --env-file app_config/.env.dev exec web flask build-das-gazetteer

init-db:
	docker compose --env-file app_config/.env.dev exec web flask init-db

drop-db:
	docker compose --env-file app_config/.env.dev exec web flask drop-db

# Purge revoked invites (they're hidden from the UI but linger in the DB).
# Usage: make clear-invites            -> delete all revoked invites
#        make clear-invites email=x@y  -> delete ALL invites for that email, any status
clear-invites:
	docker compose --env-file app_config/.env.dev exec web flask clear-invites $(if $(email),--email "$(email)")

# Who can see a data source right now (the list to check against a data sharing agreement).
# Usage: make source-access                       -> list every source and its restricted flag
#        make source-access source="Source Name"  -> the full access report for one source
source-access:
	docker compose --env-file app_config/.env.dev exec web flask source-access $(if $(source),"$(source)")

# Break-glass: set (or remove=1 drop) a user's role in a group from the server -- for a group
# holding a restricted source that nobody can manage in the app any more.
# Usage: make set-group-role email=a@b.org group="Group Name" role="Data Owner"
#        make set-group-role email=a@b.org group="Group Name" remove=1
set-group-role:
	docker compose --env-file app_config/.env.dev exec web flask set-group-role "$(email)" "$(group)" $(if $(filter 1,$(remove)),--remove,"$(role)")

# Break-glass: give a group a data source (or remove=1 take it away) from the server -- for a
# restricted source that no group holds yet, which nobody can attach in the app.
# Usage: make set-group-source group="Group Name" source="Source Name" [remove=1]
set-group-source:
	docker compose --env-file app_config/.env.dev exec web flask set-group-source "$(group)" "$(source)" $(if $(filter 1,$(remove)),--remove)

# Break-glass set/rotate of the shared site admin key (dev).
# Usage: make rotate-site-admin-key            -> generate + print a strong secret once
#        make rotate-site-admin-key key=X -> use an explicit value (lands in shell history)
rotate-site-admin-key:
	docker compose --env-file app_config/.env.dev exec web flask rotate-site-admin-key $(if $(key),--key "$(key)")
