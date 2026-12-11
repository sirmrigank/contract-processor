# Bulk Contract Document Processing

A Django + DRF + Celery application that accepts a ZIP of up to 1,000 contract
documents, extracts a user-specified set of variables from each one in the
background (via a mocked extraction provider), and exposes the results for
human review.

Built as a take-home systems-design exercise. See also:

- [`docs/design.md`](docs/design.md) — architecture, data model, state machines, idempotency/reliability design
- [`docs/assumptions_and_tradeoffs.md`](docs/assumptions_and_tradeoffs.md)
- [`docs/known_limitations.md`](docs/known_limitations.md)
- [`docs/production_issue_case_study.md`](docs/production_issue_case_study.md) — a production-incident case study
- [`docs/future_architecture.md`](docs/future_architecture.md) — where this could go next
- [`docs/architecture_diagram.md`](docs/architecture_diagram.md)
- [`docs/requirements_checklist.md`](docs/requirements_checklist.md) — requirement → implementation → test mapping

## Stack

Python 3.12 · Django 5.0 · DRF 3.15 · Celery 5.4 · Redis 7 (broker + result
backend) · PostgreSQL 16 · pytest/pytest-django · drf-spectacular (OpenAPI)
· Docker Compose.

## Quick start

```bash
cp .env.example .env
docker compose up --build
```

This starts: `db` (Postgres), `redis`, `migrate` (runs migrations once and
exits), `web` (Gunicorn on `:8000`), `worker` (Celery worker), `beat`
(Celery Beat — runs the stuck-document recovery sweep every minute).

Once `web` is healthy:

- **Web UI: `http://localhost:8000/`** — upload a batch, watch it process, review findings
- API: `http://localhost:8000/api/`
- Swagger UI: `http://localhost:8000/api/docs/`
- OpenAPI schema: `http://localhost:8000/api/schema/`
- Django admin: `http://localhost:8000/admin/` (create a superuser first — see below)

```bash
docker compose exec web python manage.py createsuperuser
```

Stop everything: `docker compose down` (add `-v` to also drop the Postgres
volume and uploaded media).

## Web UI

`http://localhost:8000/` serves a small single-page UI (one Django template,
vanilla JS, no build step, no CORS to configure — it's same-origin with the
API) so the whole flow can be driven from a browser instead of curl:

- **Upload** a ZIP with a chip-style input for the variables to extract. No
  sample contracts on hand? "Download a sample ZIP" (`GET /api/sample-zip/`)
  builds one on the fly and pre-fills matching variable chips — download it,
  then pick it in the file field below, no terminal needed.
- **Batch list** with live status badges; click a row for the batch detail
  page, which polls every 2.5s while the batch is still `pending`/`processing`
  and stops once it reaches a terminal status.
- **Document list** inside a batch, each row linking to its findings.
- **Finding review** — Accept/Reject buttons per finding, calling the same
  `POST /api/findings/{id}/review/` endpoint; a 409 (someone else already
  decided it) surfaces as a toast instead of silently failing.

This is a thin client over the existing API — `batches/ui_views.py` renders
one template, and `batches/templates/batches/index.html` does the rest via
`fetch()`. It adds nothing to the domain/service layer.

## Local development (without Docker)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then point POSTGRES_HOST/REDIS_URL at localhost services
python manage.py migrate
python manage.py runserver
# in separate terminals:
celery -A config worker --loglevel=info
celery -A config beat --loglevel=info
```

For quick unit-test iteration without standing up Postgres, set
`DJANGO_TEST_SQLITE=1` (see "Running tests" below).

## Running tests

```bash
# Fast unit suite (SQLite, Celery eager, mocked extraction, isolated tmp media).
# Covers validation, serializers, views, task logic, review logic, recovery logic.
DJANGO_TEST_SQLITE=1 pytest batches/tests -q

# Real-concurrency integration suite (needs a real Postgres — the one
# docker-compose brings up works; exercises actual `select_for_update()`
# row locking with real OS threads, which SQLite cannot meaningfully do).
docker compose up -d db redis
POSTGRES_HOST=localhost POSTGRES_PORT=5433 \
REDIS_URL=redis://localhost:6380/0 CELERY_BROKER_URL=redis://localhost:6380/0 CELERY_RESULT_BACKEND=redis://localhost:6380/1 \
pytest batches/tests tests_integration -v
```

Or, inside the running stack:

```bash
docker compose exec web pytest batches/tests tests_integration -v
```

All 52 tests (48 unit + 4 real-concurrency integration) pass as of this
submission; see [`docs/requirements_checklist.md`](docs/requirements_checklist.md)
for which test covers which assignment requirement.

## API usage (curl)

Generate a sample ZIP of fake rent-agreement `.txt` files — either via the
management command, or by hitting the same endpoint the web UI's "Download a
sample ZIP" button uses:

```bash
python manage.py generate_sample_zip sample_data/sample_batch.zip --count 5
# or, without touching the filesystem/management command at all:
curl -o sample_data/sample_batch.zip "http://localhost:8000/api/sample-zip/?count=5"
```

**1. Upload a batch**

```bash
curl -X POST http://localhost:8000/api/batches/ \
  -F "zip_file=@sample_data/sample_batch.zip;type=application/zip" \
  -F 'variables=["effective_date","monthly_rent","security_deposit","notice_period"]'
```

```json
{
  "id": "738e36e1-d00d-44a9-bea3-6ce7581fe07b",
  "status": "processing",
  "total_documents": 5,
  "pending_documents": 5,
  "processing_documents": 0,
  "completed_documents": 0,
  "failed_documents": 0,
  ...
}
```

**2. Poll batch status**

```bash
curl http://localhost:8000/api/batches/738e36e1-d00d-44a9-bea3-6ce7581fe07b/
```

**3. List documents in the batch**

```bash
curl http://localhost:8000/api/batches/738e36e1-d00d-44a9-bea3-6ce7581fe07b/documents/
```

**4. Get a document + its findings**

```bash
curl http://localhost:8000/api/documents/<document_id>/
```

**5. Accept / reject a finding**

```bash
curl -X POST http://localhost:8000/api/findings/<finding_id>/review/ -d "action=accept"
curl -X POST http://localhost:8000/api/findings/<finding_id>/review/ -d "action=reject"
```

A second review of an already-decided finding with a *different* action
returns `409 Conflict`; repeating the *same* decision is an idempotent `200`.

**6. Batch summary (processing + review stats)**

```bash
curl http://localhost:8000/api/batches/738e36e1-d00d-44a9-bea3-6ce7581fe07b/summary/
```

```json
{
  "batch_id": "738e36e1-d00d-44a9-bea3-6ce7581fe07b",
  "status": "completed",
  "total_documents": 5,
  "completed_documents": 5,
  "failed_documents": 0,
  "total_findings": 20,
  "accepted_findings": 0,
  "rejected_findings": 0,
  "pending_review_findings": 20
}
```

**7. List batches**

```bash
curl "http://localhost:8000/api/batches/?page=1"
```

## Manually running recovery

The stuck-document recovery sweep runs automatically every minute via
Celery Beat. To run it on demand:

```bash
docker compose exec web python manage.py recover_stuck_documents
```

## Configuration

All limits and tunables are environment variables — see
[`.env.example`](.env.example) for the full list (batch/document size
limits, allowed extensions, zip-bomb thresholds, retry/backoff settings,
recovery thresholds, and the mocked extraction service's injectable
failure rates for exercising retry paths).

## Building the submission ZIP

```bash
git add -A   # stage everything so git ls-files sees it
./scripts/build_submission_zip.sh
```

Zips exactly the tracked (or stageable, non-ignored) files — no `.venv`,
`media/`, `.env`, `__pycache__`, or other dev artifacts.

## Project layout

```
config/            Django project settings, URLconf, Celery app bootstrap
batches/
  models.py         Batch, Document, Finding
  serializers.py    DRF serializers
  views.py          Thin DRF views — delegate to services
  ui_views.py       Renders the browser UI template (separate delivery
                     mechanism from the API views above)
  templates/batches/index.html   The browser UI (vanilla JS, same-origin fetch)
  pagination.py     Page-number pagination with an opt-in ?page_size= override
  urls.py
  tasks.py          Celery tasks (thin orchestration over services)
  exceptions.py     Domain exceptions + DRF exception handler
  storage/          Storage abstraction (local filesystem today; S3-ready interface)
  extraction/       Extraction-provider abstraction + mocked implementation
  services/         Business logic: zip validation, batch creation, document
                     processing, review, recovery/reconciliation
  tests/            Fast unit tests (SQLite)
tests_integration/  Real-concurrency tests (require Postgres)
docs/               Design doc, case study, future architecture, etc.
sample_data/        generate_sample_zip output lives here
```
