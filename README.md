# SynthForge

Configurable synthetic data and test scenario generator (CodeItOn 2026, use case UC08, team T36).

## Table of Contents
- [Problem](#problem)
- [Solution](#solution)
- [Architecture](#architecture)
- [How to run](#how-to-run)
- [Tech stack](#tech-stack)
- [Security](#security)
- [Assumptions](#assumptions)
- [Limitations](#limitations)
- [Team](#team)

## Problem
QA engineers, data engineers and developers who test ETL jobs, event pipelines, APIs and web forms need realistic
test data with a known mix of good records, bad records, anomalies and edge cases. Production data cannot be used
(privacy, access and compliance), and hand-made test files are small, slow to build, hard to reproduce and do not
say which records are meant to fail. The gap is a tool that turns a schema definition into large, fictional,
reproducible test data whose defects are planned, recorded and then proven by checking the files actually written.
The full use case is in [`USE_CASE.md`](USE_CASE.md) and the official statement is
[`docs/Use case/UC08_SynthForge_Problem_Statement.pdf`](docs/Use%20case/UC08_SynthForge_Problem_Statement.pdf).

## Solution
SynthForge turns a schema definition into a seeded, reproducible synthetic dataset, adds a planned mix of
defects, anomalies and boundary values, checks the written files, and reports what it found against what it injected.
It is for testers and engineers who need trustworthy test data without touching real data. It covers the four
demonstration use cases: relational ETL (multi-table data with keys), event pipelines (batches of events with
late, missing and drifting data), API payloads (request and response cases) and web forms (field-level edge cases).

- **Schema in:** SQL DDL, JSON Schema, OpenAPI, CSV + data dictionary, or canonical JSON. Every format is converted to one canonical schema.
- **Generate:** volumes, seed, date range and distributions come from `generation_config.json`. The same seed gives the same rows.
- **Defects:** the chosen error profile (`profile.json`) sets the quality mix and the defect rules. Every injected change is recorded in `anomaly_ledger.csv`. An uploaded profile is checked before anything runs, and a wrong one is refused with the reason (see [Input checks](#input-checks)).
- **Check and export:** the written files are validated, and a quality report (`quality_report.json` / `.md`) and `manifest.json` are produced. Run `python -m synthforge formats` for the full list of output formats.

**Core user flow (the web app).** Open the app and follow the six-step wizard: (1) schema, (2) relationships and
rules, (3) generation configuration, (4) scenario builder (error profile), (5) review and generate, (6) results and
export. Nothing is sent to the backend before step 5: every input stays in the browser until the user has reviewed
it, and **Generate Synthetic Dataset** then sends everything together in **one** request. Step 1 offers four ways to start:

| Step 1 option | What you provide | Steps used | Request sent at step 5 |
|---|---|---|---|
| **Import a file** | One schema file (SQL DDL, JSON Schema, OpenAPI, CSV template + data dictionary, or canonical JSON), uploaded or pasted. You then design the config (step 3) and the error profile (step 4) in the wizard | 1 to 6 | `POST /api/v1/generation-jobs` with the schema (canonical form plus the original file), `generation_config` and `profile` |
| **Upload config + profile** | A ready-made `generation_config.json`, one or more schema files in any of the formats above, and the error profile (`profile.json`), required when the config asks for defects or anomalies | 1, 5, 6 | `POST /api/v1/runs` with all the uploaded files as one multipart request |
| **Start with a sample** | Nothing: pick one of the built-in sample schemas | 1 to 6 | as for Import a file |
| **Create manually** | Nothing: build the schema in the designer | 1 to 6 | as for Import a file |

At step 5 you can also download `generation_config.json` and `profile.json` (the chosen error profile) on their own
or together as a zip, without sending anything. Step 6 shows the summary, the quality report and the downloads, plus
the exact `generation_config.json` and `profile.json` that were used for that dataset.

The same pipeline is available from the command line (`python -m synthforge --help`).

### Input checks
Files are checked in the browser as soon as they are uploaded, so problems show up immediately, and the backend
checks them again on every request (it is the authority, and its message is shown in the wizard if it refuses).

- **Missing profile:** if the config asks for defects or anomalies (a non-empty `defects` or `boundary_cases` list,
  or a `quality_mix` percentage above 0) and no profile is uploaded, the request is refused. The message lists what
  asks for defects and names the profile the config refers to.
- **Incorrect profile:** an uploaded profile must be a JSON object with a `profile_id`, a `quality_mix` holding
  `bad_pct`, `anomaly_pct` or `boundary_valid_pct` as numbers from 0 to 100, and, if given, `suggested_defects` whose
  `defect_id`s exist in the defect catalogue. Anything else is refused with the exact reason, including a generation
  config put in the profile slot and the unfilled `custom.json` template. A profile is checked even when the config
  asks for valid data only.
- **Config and schemas:** the config must be a JSON generation config (not a schema or a profile). Schema files must
  be one of the supported formats; the backend detects each file's format from its content, not its name. The wizard
  also refuses empty files and files larger than 10 MB (the backend does not limit size itself).

### Supported features
**Schema inputs** (`python -m synthforge formats` prints this list):

| Format | Files | Notes |
|---|---|---|
| SQL DDL | `.sql`, `.ddl` | `CREATE TABLE` with primary, foreign and unique keys, `NOT NULL`, `CHECK` (ranges, `IN` lists) |
| JSON Schema | `.schema.json`, `.schema.yaml` | Object schemas (one entity per `$defs` / `definitions` object), enums, formats, min/max, patterns, arrays |
| OpenAPI 3.x | `.openapi.yaml`, `.openapi.json` | Component schemas, used for API payload cases |
| CSV + data dictionary | `.csv` | A header template plus one dictionary row per field (type, required, unique, min, max, length, allowed values, pattern) |
| Canonical JSON | `.canonical.json` | SynthForge's own model; it holds everything, including cross-field rules other formats cannot express |

**Field types:** `integer`, `decimal`, `boolean`, `string`, `text`, `date`, `timestamp`, `uuid`, `email`, `url`,
`category` (enum), `array` and `object`, with constraints for required, nullable, unique, min/max, length, pattern,
allowed values and array size. Fields can also carry a semantic type (for example a person's name or a phone
number) so values look realistic while staying fictional.

**Relationships and rules:** one-to-many and one-to-one foreign keys (children are generated per parent, so every
key resolves), plus cross-field rules: `compare` (for example `end_date >= start_date`), `conditional_required`,
`derived_sum` (a parent total equals the sum of its children), `derived_product`, `max_duration_minutes` and `min_age`.

**Distributions:** sequential, uniform, normal, weighted categories and skewed (a fixed value is a weighted category
with one value), with a date range for dates.

**Defects and anomalies** (each recorded in `anomaly_ledger.csv` with the check expected to catch it):
- Invalid data: `NULL_VALUE`, `BLANK_VALUE`, `MISSING_FIELD`, `INVALID_TYPE`, `MALFORMED_DATE`, `OUT_OF_RANGE`,
  `EXCESSIVE_LENGTH`, `ILLEGAL_CHARACTERS`, `INVALID_ENUM`, `DUPLICATE_RECORD`, `DUPLICATE_KEY`, `BROKEN_FOREIGN_KEY`,
  `ORPHAN_RECORD`, `INCONSISTENT_FIELD_COMBINATION`.
- Anomalies (valid but unusual): `VALUE_OUTLIER`.
- Boundary cases (valid, at the limit): `BOUNDARY_VALUE`.
- Pipeline mode only: `LATE_OR_OUT_OF_ORDER_EVENT`, `MISSING_BATCH`, `SCHEMA_DRIFT`, `TIMESTAMP_GAP`, `VOLUME_SPIKE`,
  `DISTRIBUTION_SHIFT`.

**Testing profiles:** valid, mixed quality, negative, boundary, anomaly rich, sparse, high volume, schema drift and
custom. A profile sets the quality mix (bad, anomaly and boundary percentages) and the suggested defects; the
config's own values always win.

**Outputs:** CSV, JSON, JSON Lines, XML, Excel (XLSX), Parquet and SQL `INSERT` statements, plus
`anomaly_ledger.csv`, `quality_report.json` / `.md` (counts, quality mix, defects by type, schema, referential
integrity and rule checks, missed defects and unexplained findings) and `manifest.json` (seed, versions and SHA-256
of every input and output). Everything downloads as one zip.

**Validation:** the written files are read back and checked, not the in-memory rows. Every finding is matched with
the ledger in both directions: a ledger entry nobody detected is reported as a missed defect, and a finding with no
ledger entry as an unexplained finding. A run passes only when both lists are empty.

## Architecture
See the [workflow chart](artifacts/arch/) or download the [chart and explanation (PDF)](artifacts/arch/synthforge-architecture.pdf).

The wizard is a single page of plain HTML, CSS and JavaScript that the FastAPI backend serves at `/`; it keeps every
input in the browser and sends one request at the review step. The backend translates that request (or the uploaded
files) into one canonical schema, a generation config and a profile, then runs the same pipeline the command line
uses. The pipeline has four stages: convert each schema format to the canonical model, generate valid rows from the
seed (parents before children, so foreign keys resolve), inject the planned defects while recording each one in the
ledger, and write every output format. Finally the validator reads the written files back, reconciles its findings
with the ledger and writes the quality report and manifest, which the wizard shows and offers as downloads.

| Part | Where |
|---|---|
| Wizard web app (no build step, plain HTML/CSS/JS) | [`code/frontend/`](code/frontend/) |
| Backend (FastAPI) serving the wizard and the API | [`code/src/synthforge/server/`](code/src/synthforge/server/) |
| Converters, generator, defect injection, validator, output engines, reports | [`code/src/synthforge/`](code/src/synthforge/) |
| Tests | [`code/test/`](code/test/) |
| API contract between the wizard and the backend | [`code/frontend/docs/API.md`](code/frontend/docs/API.md) |

## How to run
```bash
# Clone
git clone <this-repo-url>
cd <this-repo>

# Run locally (Python 3.11+ recommended)
pip install -r code/requirements.txt
cd code/src
python -m synthforge serve                                  # http://127.0.0.1:8000
python -m synthforge serve --host 0.0.0.0 --port 8080       # reachable from other machines
```
(Running from `code/src` puts the `synthforge` package on the path; the Docker image sets `PYTHONPATH=/app/code/src` instead.)

Open `http://<host>:<port>/` in a browser to get the wizard.

```bash
# Docker (runs as a non-root user, listens on 0.0.0.0:8080, health check on /health)
docker build -t synthforge .
docker run --rm --env-file .env.example -p 8080:8080 synthforge     # then open http://127.0.0.1:8080/
docker run --rm --network=none synthforge python -m pytest -q       # the tests, offline

# Or with Docker Compose (same image, .env.example, port 8080)
docker compose up --build
```

The image serves the wizard and the API from one container, and needs no network at run time.

**Routes**

| Route | What it is |
|---|---|
| `GET /` | The six-step wizard (main page) |
| `GET /wizard` | The same wizard, kept for old links |
| `GET /upload` | A plain upload page with the same three slots as the wizard's "Upload config + profile" option, kept as a fallback |
| `GET /health` | Health check for containers and probes (200 JSON) |
| `GET /api/v1/health` | Health check under the API prefix |
| `POST /api/v1/generation-jobs` | Submit a generation job (the wizard's single request at step 5 when the config and profile were designed in the wizard) |
| `GET /api/v1/generation-jobs/{job_id}` | Job status, then summary, quality report and artifact list |
| `GET /api/v1/generation-jobs/{job_id}/artifacts/{artifact_id}` | One output file |
| `GET /api/v1/generation-jobs/{job_id}/bundle` | All output files as one zip |
| `POST /api/v1/runs` | Multipart upload of `config`, `schemas` (one or more), `profile` and `formats`; checks the files, runs the pipeline and returns a summary, or 422 with the reason. Used by the wizard's "Upload config + profile" option and by `/upload` |
| `GET /api/v1/runs/{run_id}` | Summary of an upload run |
| `GET /api/v1/runs/{run_id}/download` | Everything an upload run wrote, as one zip |

FastAPI also serves its interactive API docs at `/docs`.

```bash
# Command line
cd code/src
python -m synthforge formats                                # what we read and write
python -m synthforge convert retail_orders.sql -o retail_orders.canonical.json
python -m synthforge generate generation_config.json --out output

# Tests (from the repo root)
pip install -r code/requirements.txt
python -m pytest -q
```

**Reproducibility:** the same config, schema and seed give byte-identical data files. Set `SOURCE_DATE_EPOCH` (a
Unix timestamp) to make `manifest.json` identical as well; otherwise only its `generated_at` time differs. The manifest
records the SHA-256 of the config, the schema file and every output file.

## Tech stack
- **Frontend:** single-page app in plain HTML, CSS and JavaScript ([`code/frontend/`](code/frontend/)), no build tools or dependencies.
- **Backend:** Python, FastAPI and Uvicorn; Pydantic for the canonical schema model; sqlglot for SQL DDL; PyYAML for OpenAPI.
- **Database:** none. Jobs are kept in memory and output files are written to a working folder.
- **Other (LLM/GenAI APIs, infra, etc.):** no LLM or external service. pyarrow and openpyxl for Parquet and Excel output; pytest and httpx for tests. Runs fully offline.

## Security
- No secrets are needed: there are no API keys or external services. `.env.example` holds only harmless example values (`APP_PORT`, the port used by the Docker image); never commit `.env` or real secrets.
- Optional environment variables (all listed in `.env.example`): `SYNTHFORGE_FRONTEND` (folder of the wizard, if it lives elsewhere), `SOURCE_DATE_EPOCH` (fixed manifest timestamp) and `SYNTHFORGE_SAMPLES` (organiser sample zip, used by tests and `samples`).
- The Docker image runs as a non-root user, and the application code in it is read-only to that user.
- SynthForge is meant for definitions only (schemas, configurations, data dictionaries), not real records. All generated values are fictional: names and text come from built-in fictional lists, emails use reserved example domains (such as `example.test`), websites use `example.com`, and phone numbers use the reserved `555-01xx` range. No personal data is stored; jobs live in memory and in a temporary working folder.
- Schema rules and expressions are parsed as data; the code does not call `eval` or `exec` on them.
- Uploads are checked for their kind (config, schema, profile), format and size, but there is no automatic check that rejects real records or personal data, so do not upload production data, credentials or confidential material.

## Assumptions
- Inputs are definitions only (schemas, configs, profiles, data dictionaries), never real records.
- When the same model is given in several formats, the canonical JSON is the most complete and is used as it is.
- A config that asks for defects or anomalies needs an uploaded profile; there is no hidden default profile. A
  config that asks for valid data only runs without one.
- The same config, schema, seed and SynthForge version must give the same data, so randomness comes only from the seed.
- The organisers' sample packs are used to check behaviour and consistency (counts, defects, reconciliation, edge
  values), not to reproduce their exact random rows.
- AI is not used: generation is fully deterministic and offline.

## Limitations
- Jobs and upload runs are kept in memory, so they are lost when the server restarts. One server process is assumed.
- Output files are named after the schema's entities (for example `event_registration.xlsx`); a config's
  `file_naming` pattern is not applied yet.
- Parquet output contains every row, bad rows included, as long as the values fit the column types.
- On the upload path the ledger's `pack_id` is the config's `config_id` (for example `P05-event-registration-boundary`),
  while the organisers' reference packs use underscores.
- The wizard's own SQL and schema importers mark every foreign key as one-to-many. The backend caps a unique foreign
  key at one child per parent and says so in the run notes, so the generated count can be lower than the wizard's plan.
- The wizard lets you type fixed values for unique or patterned fields; the backend refuses them with a 422 that names
  the field.
- The wizard's fonts and the `/docs` API page load assets from a CDN. Offline, the wizard falls back to system fonts
  and `/docs` does not render; everything else works offline.
- The backend does not limit upload size (the wizard refuses files over 10 MB).
- The wizard's locale and date seasonality settings are sent but not used by the generator yet; the run notes say so.
- Stream defects (late events, missing batches, schema drift, gaps, spikes, distribution shift) apply in pipeline mode only.
- When the backend cannot be reached, the wizard can run a simpler in-browser generator instead; its results are
  labelled as generated in the browser and are not the backend's validated output.
- There is no reliable way to detect real personal data in an upload; this is a documented safeguard limit, not a check.

## Team
Team T36. Members (from `submission.yaml`):
- [kinjaljain1](https://github.com/kinjaljain1): frontend (the wizard web app)
- [khushi-infinity](https://github.com/khushi-infinity): frontend (the wizard web app)
- [Aricode2005](https://github.com/Aricode2005): backend and core engine
- [sufianabcy](https://github.com/sufianabcy): backend and core engine
- [utkrshm](https://github.com/utkrshm): backend and core engine
