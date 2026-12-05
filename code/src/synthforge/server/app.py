"""The web backend.

The wizard web app (code/frontend, its contract in code/frontend/docs/API.md), the main page:
    GET  /                                               the wizard (code/frontend), built on request
    GET  /wizard                                         the same page, kept for old links
    POST /api/v1/generation-jobs                         submit; 202 {job_id, status}
    GET  /api/v1/generation-jobs/{job_id}                status, then summary, report, artifacts
    GET  /api/v1/generation-jobs/{job_id}/artifacts/{id} one file
    GET  /api/v1/generation-jobs/{job_id}/bundle         every file in one zip

Upload and generate (a plain page for ready-made config and schema files):
    GET  /upload                          the upload page
    POST /api/v1/runs                     multipart: config (generation_config.json), schemas (one or more),
                                          profile (required when the config asks for defects or
                                          anomalies, else ignored): runs the pipeline, returns the summary
    GET  /api/v1/runs/{run_id}/download   everything written, as one zip

Health:
    GET  /health, GET /api/v1/health      is the backend up (200 JSON)

Run it with:  python -m synthforge serve   (then open http://127.0.0.1:8000)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from .adapter import RequestError, translate
from .jobs import JobStore
from .uploads import RunStore, UploadedFile, UploadError, generate_from_upload

UPLOAD_PAGE = Path(__file__).parent / "static" / "index.html"

FRONTEND_CANDIDATES = ("code/frontend", "frontend")


FRONTEND_ENV = "SYNTHFORGE_FRONTEND"     # optional: the web app's folder, when it lives somewhere else

FRONTEND_MISSING = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>SynthForge</title></head>
<body style="font-family:system-ui,sans-serif;max-width:40rem;margin:3rem auto;line-height:1.5">
<h1>SynthForge</h1>
<p>The API is running, but the web app was not found. It is looked up in <code>code/frontend</code>
(or <code>frontend</code>) from the current folder and the folders above the server code, or in the
folder named by <code>$SYNTHFORGE_FRONTEND</code>.</p>
<p>Meanwhile, use the <a href="/upload">upload page</a> or the <a href="/docs">API docs</a>.</p>
</body></html>"""


def _is_frontend(folder: Path) -> bool:
    return (folder / "src" / "index.template.html").is_file()


def find_frontend(start: Path | None = None) -> Path | None:
    """The web app's folder (holding build.py and src/): $SYNTHFORGE_FRONTEND if set, else looked up
    from the current folder and from every folder above this file (so it works from any cwd, in the
    repo and in the Docker image, where the code sits at /app/code/src and the web app at /app/code/frontend)."""
    if os.environ.get(FRONTEND_ENV):
        folder = Path(os.environ[FRONTEND_ENV]).resolve()
        return folder if _is_frontend(folder) else None
    here = Path(start or __file__).resolve()
    for base in [Path.cwd(), *here.parents]:
        for name in FRONTEND_CANDIDATES:
            folder = base / name
            if _is_frontend(folder):
                return folder
    return None


def build_frontend(folder: Path) -> str:
    """The single-page app: index.template.html with styles.css and src/js/*.js inlined (as build.py does)."""
    src = folder / "src"
    css = (src / "styles.css").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((src / "js").glob("*.js")))
    return (src / "index.template.html").read_text(encoding="utf-8").replace("/*__CSS__*/", css).replace("/*__JS__*/", js)


def create_app(store: JobStore | None = None, frontend: Path | None = None, wait: bool = False,
               runs: RunStore | None = None) -> FastAPI:
    """wait=True runs each job before answering (tests)."""
    app = FastAPI(title="SynthForge", version="1.0")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    jobs = store or JobStore()
    app.state.jobs = jobs
    web = frontend or find_frontend()
    finished = runs or RunStore()
    app.state.runs = finished

    def problem(status: int, message: str, details: dict[str, Any] | None = None) -> JSONResponse:
        return JSONResponse({"message": message, "details": details or {}}, status_code=status)

    @app.get("/health")
    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "frontend": str(web) if web else None}

    @app.post("/api/v1/generation-jobs")
    async def submit(request: Request):
        try:
            body = await request.json()
        except Exception:
            return problem(400, "the request body is not valid JSON")
        try:
            translation = translate(body)
        except RequestError as exc:
            return problem(422, str(exc), exc.details)
        except Exception as exc:                                  # a schema our model rejects, say
            return problem(422, f"the request could not be read: {exc}")
        job = jobs.submit(translation, body, wait=wait)
        if job.status == "completed":
            return JSONResponse(job.public(), status_code=200)
        return JSONResponse({"job_id": job.job_id, "status": job.status}, status_code=202)

    @app.get("/api/v1/generation-jobs/{job_id}")
    def status(job_id: str):
        job = jobs.get(job_id)
        return problem(404, f"no job {job_id}") if job is None else job.public()

    @app.get("/api/v1/generation-jobs/{job_id}/artifacts/{artifact_id}")
    def artifact(job_id: str, artifact_id: str):
        job = jobs.get(job_id)
        item = job.artifacts.get(artifact_id) if job else None
        if item is None:
            return problem(404, f"no artifact {artifact_id} in job {job_id}")
        return FileResponse(item.path, filename=item.name)

    @app.get("/api/v1/generation-jobs/{job_id}/bundle")
    def bundle(job_id: str):
        job = jobs.get(job_id)
        if job is None or job.bundle is None:
            return problem(404, f"job {job_id} has no bundle (yet)")
        return FileResponse(job.bundle, filename=f"{job_id}_bundle.zip")

    @app.post("/api/v1/runs")
    def upload_and_generate(config: UploadFile | None = File(None), schemas: list[UploadFile] | None = File(None),
                            profile: UploadFile | None = File(None), formats: str = Form("")):
        read = lambda f: UploadedFile(Path(f.filename or "upload").name, f.file.read())
        chosen = [x.strip() for x in formats.split(",") if x.strip()] or None
        schemas = [f for f in schemas or [] if f.filename]
        if config is None or not config.filename:
            return problem(422, "upload the generation config (generation_config.json)")
        if not schemas:
            return problem(422, "upload at least one schema file")
        try:
            outcome = generate_from_upload(read(config), [read(f) for f in schemas],
                                           read(profile) if profile is not None and profile.filename else None,
                                           finished.root, chosen)
        except UploadError as exc:
            return problem(422, str(exc))
        except (ValueError, KeyError, OSError) as exc:          # config or schema problems: say which
            return problem(422, f"{type(exc).__name__}: {exc}")
        finished.add(outcome)
        return outcome.public()

    @app.get("/api/v1/runs/{run_id}")
    def run_status(run_id: str):
        outcome = finished.runs.get(run_id)
        return problem(404, f"no run {run_id}") if outcome is None else outcome.public()

    @app.get("/api/v1/runs/{run_id}/download")
    def download(run_id: str):
        outcome = finished.runs.get(run_id)
        if outcome is None:
            return problem(404, f"no run {run_id}")
        return FileResponse(outcome.bundle, filename=f"synthforge_{run_id}.zip", media_type="application/zip")

    @app.get("/upload", response_class=HTMLResponse)
    def upload_page():
        return HTMLResponse(UPLOAD_PAGE.read_text(encoding="utf-8"))

    @app.get("/", response_class=HTMLResponse)
    @app.get("/wizard", response_class=HTMLResponse)
    def index():
        if web is None:
            return HTMLResponse(FRONTEND_MISSING, status_code=503)
        try:
            return HTMLResponse(build_frontend(web))
        except OSError as error:       # a file of the web app went missing after start-up
            return HTMLResponse(FRONTEND_MISSING.replace("was not found", f"could not be read ({type(error).__name__})"),
                                status_code=503)

    return app
