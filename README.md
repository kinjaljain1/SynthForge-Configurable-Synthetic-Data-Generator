# SynthForge

Configurable synthetic data and test scenario generator (CodeItOn 2026, use case UC08, team T36).

## Table of Contents
- [Problem](#problem)
- [Solution](#solution)
- [Architecture](#architecture)
- [How to run](#how-to-run)
- [Tech stack](#tech-stack)
- [Security](#security)
- [Team](#team)

## Problem
Teams that test ETL jobs, data pipelines, APIs and web forms need realistic test data with known good and bad
records, but they cannot use production data. The full use case is in [`USE_CASE.md`](USE_CASE.md) and the
official statement is [`docs/Use case/UC08_SynthForge_Problem_Statement.pdf`](docs/Use%20case/UC08_SynthForge_Problem_Statement.pdf).

## Solution
SynthForge turns a schema definition into a seeded, reproducible synthetic dataset, adds a planned mix of
defects, anomalies and boundary values, checks the written files, and reports what it found against what it injected.

- **Schema in:** SQL DDL, JSON Schema, OpenAPI, CSV + data dictionary, or canonical JSON. Every format is converted to one canonical schema.
- **Generate:** volumes, seed, date range, locale and distributions come from `generation_config.json`. The same seed gives the same rows.
- **Defects:** the chosen error profile (`profile.json`) sets the quality mix and the defect rules. Every injected change is recorded in `anomaly_ledger.csv`.
- **Check and export:** the written files are validated, and a quality report (`quality_report.json` / `.md`) and `manifest.json` are produced. Run `python -m synthforge formats` for the full list of output formats.

**Core user flow (the web app):** open the app and follow the six-step wizard: (1) schema, (2) relationships and
rules, (3) generation configuration, (4) scenario builder (error profile), (5) preview and generate, (6) results and
export. All inputs stay in the browser until step 5. After the user reviews them, **Generate Synthetic Dataset** sends
the schema, `generation_config` and `profile` to the backend in **one** request, and step 6 shows the summary, quality
report and downloads. Step 5 also lets you download `generation_config.json` and `profile.json` (the chosen error
profile) on their own or together as a zip, and step 6 offers the exact copies that were sent for that dataset.

The same pipeline is available from the command line (`python -m synthforge --help`).

## Architecture
See the [workflow chart](artifacts/arch/) or download the [chart and explanation (PDF)](artifacts/arch/synthforge-architecture.pdf).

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
```

**Routes**

| Route | What it is |
|---|---|
| `GET /` | The six-step wizard (main page) |
| `GET /wizard` | The same wizard, kept for old links |
| `GET /upload` | Simple upload page: upload `generation_config.json`, schema files and (if the config asks for defects) `profile.json`, then download a zip |
| `GET /health` | Health check for containers and probes (200 JSON) |
| `GET /api/v1/health` | Health check under the API prefix |
| `POST /api/v1/generation-jobs` | Submit a generation job (the wizard's single request at step 5) |
| `GET /api/v1/generation-jobs/{job_id}` | Job status, then summary, quality report and artifact list |
| `GET /api/v1/generation-jobs/{job_id}/artifacts/{artifact_id}` | One output file |
| `GET /api/v1/generation-jobs/{job_id}/bundle` | All output files as one zip |
| `POST /api/v1/runs` | Upload page backend: multipart upload, runs the pipeline, returns a summary |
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

## Tech stack
- **Frontend:** single-page app in plain HTML, CSS and JavaScript ([`code/frontend/`](code/frontend/)), no build tools or dependencies.
- **Backend:** Python, FastAPI and Uvicorn; Pydantic for the canonical schema model; sqlglot for SQL DDL; PyYAML for OpenAPI.
- **Database:** none. Jobs are kept in memory and output files are written to a working folder.
- **Other (LLM/GenAI APIs, infra, etc.):** no LLM or external service. pyarrow and openpyxl for Parquet and Excel output; pytest and httpx for tests. Runs fully offline.

## Security
- No secrets are needed: there are no API keys or external services. `.env.example` holds only harmless example values (`APP_PORT`, the port used by the Docker image); never commit `.env` or real secrets.
- Optional environment variables: `SYNTHFORGE_FRONTEND` (folder of the wizard, if it lives elsewhere) and `SYNTHFORGE_SAMPLES` (organiser sample zip, used by tests and `samples`).
- SynthForge is meant for definitions only (schemas, configurations, data dictionaries), not real records. All generated values are fictional.
- Schema rules and expressions are parsed as data; the code does not call `eval` or `exec` on them.
- There is no automatic check that rejects real records or personal data in uploads, so do not upload production data, credentials or confidential material.

## Team
Team T36. Members (from `submission.yaml`):
- [kinjaljain1](https://github.com/kinjaljain1)
- [khushi-infinity](https://github.com/khushi-infinity)
- [Aricode2005](https://github.com/Aricode2005)
- [sufianabcy](https://github.com/sufianabcy)
- [utkrshm](https://github.com/utkrshm)

---
### Must-have files (delete this section before submitting)
We build, test and run every repo automatically from a fresh clone, without internet access, before the judges
review the finalists. A repo that builds and runs gets credit for those checks. If it doesn't build in our sandbox,
you don't lose points for it: those checks just aren't scored, and organisers look at it by hand. A repo with **no
Dockerfile** (or still the placeholder) can't earn them at all.

Use the **Submission self-check** to make sure yours works: **Actions → Submission self-check → Run workflow**, then
open the run's Summary (or run `bash .github/scripts/self-check.sh` if you have Docker). It's advisory and doesn't
affect your score. Run it after big changes and once more before the freeze.

| File | Why it matters |
|---|---|
| Your own `Dockerfile` at the repo root (or in `code/`) | We build and start your app from it. The `Dockerfile` in the template is a **placeholder** with the rules in it: replace the whole file |
| Every file your Dockerfile copies, e.g. `code/requirements.txt` / `package.json` / `pom.xml` / `go.mod` | A missing one fails the build: in our dry run, 2 of 10 builds failed on a missing `code/requirements.txt` |
| Your test tool **inside the image**: `pytest` in `requirements.txt` / `jest` in `devDependencies` | We run your tests inside your own image; without the test tool they can't run at all |
| An app that listens on `0.0.0.0` on the port your Dockerfile `EXPOSE`s, ideally with a `GET /health` route | We start the container and check it answers; `127.0.0.1`/`localhost` can't be reached from outside the container |
| Tests under `code/test/` that pass **without internet** | Tests run with no network: mock LLM and other external API calls |
| `README.md` (your own, all sections), `artifacts/arch/` diagram, `artifacts/demo/DEMO.md` link | Scored as artifacts |
| Your deck in `docs/` (`CodeItOn_LT_Demo_UC##_Team##_2026.pptx`), copied from `docs/Presentation template/` | Used for the finalist presentation and judging |
| `.env.example` (names only, no real values) and `submission.yaml` as we filled it in | Needed to start the app; identifies your team |

Or check it by hand from a fresh clone:
```bash
git clone <this-repo-url> check && cd check
docker build -t check .
docker run --rm --network=none check python -m pytest   # or: npm test / mvn -o test
```

### Submission checklist (delete before submitting)
- [ ] Deleted all `Delete this file` placeholder READMEs under `code/src`, `code/test`, `artifacts/arch`, `artifacts/demo`
- [ ] Left `submission.yaml` as the organisers filled it in (team and use case come from the roster)
- [ ] Added a real architecture diagram to `artifacts/arch/`
- [ ] Added a demo link to `artifacts/demo/DEMO.md` **before the 06:00 hard freeze** (unlisted YouTube / Loom)
- [ ] Added your deck to `docs/` as `CodeItOn_LT_Demo_UC##_Team##_2026.pptx`, every `[placeholder]` filled in, guidance slide deleted
- [ ] Replaced the placeholder `Dockerfile` with your own; it builds **from a fresh clone** (every file it copies is committed) and the app responds on its exposed port
- [ ] Tests exist under `code/test`, the test tool is installed in the image, and they pass with no internet
- [ ] `.env.example` lists every required environment variable (no real secrets)
- [ ] No committed secrets, API keys, or real personal data anywhere in the repo
- [ ] Ran **Actions → Submission self-check → Run workflow** on your final code: green (or you know why it isn't)
- [ ] Everything pushed before **06:00**: the repo becomes read-only then, with no grace period
