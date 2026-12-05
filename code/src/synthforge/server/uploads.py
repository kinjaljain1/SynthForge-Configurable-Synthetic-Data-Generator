"""Upload and generate: the files a user uploads -> one pipeline run -> one zip to download.

The user uploads their generation_config.json together with the schema file it names (any
format we read: SQL DDL, JSON Schema, OpenAPI, CSV data dictionary, canonical JSON), and
optionally a profile file. A .zip holding these files works too. What each file is gets
worked out from its content, so the names don't matter:

    config    JSON with the generation config's keys (seed, volume, defects, schema, ...)
              (on its own is enough when its schema.path is in the repo or the organisers' samples)
    profile   JSON with profile_id and quality_mix
    schema    anything else; its format is detected by stage 1 (converters.detect_format)

Then the same run as `python -m synthforge generate`: valid data checked against schema and
config, the config's and profile's defects, the ledger checked against the validator, every
output format, the quality report and the manifest. All of it comes back as one zip.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..converters import convert_text, detect_format
from ..generator import GenerationConfig
from ..pipeline import run
from ..profiles import Profile, load_profile

CONFIG_KEYS = {"seed", "volume", "defects", "quality_mix", "distributions", "boundary_cases", "outputs", "mode",
               "config_id", "config_version", "date_range"}


class UploadError(ValueError):
    """The uploaded files can't be run as they are; the message says what to change."""


@dataclass
class UploadedFile:
    name: str
    data: bytes

    @property
    def text(self) -> str:
        return self.data.decode("utf-8-sig")


@dataclass
class RunOutcome:
    run_id: str
    folder: Path
    bundle: Path
    status: str
    steps: list[str]
    files: list[dict[str, Any]]
    notes: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def public(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "status": self.status, "steps": self.steps, "files": self.files,
                "notes": self.notes, "seconds": round(self.seconds, 2), "download": f"/api/v1/runs/{self.run_id}/download"}


def unpack(files: list[UploadedFile]) -> list[UploadedFile]:
    """Zips are opened; folders inside them are ignored (only the file names count)."""
    out: list[UploadedFile] = []
    for f in files:
        if f.name.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(f.data)) as z:
                for info in z.infolist():
                    base = Path(info.filename).name
                    if not info.is_dir() and base and not base.startswith((".", "__MACOSX")):
                        out.append(UploadedFile(base, z.read(info)))
        else:
            out.append(f)
    return out


def sort_files(files: list[UploadedFile]) -> tuple[UploadedFile, UploadedFile | None, list[UploadedFile]]:
    """(config, profile or None, the other files). Fails if there is no config, or more than one."""
    configs, profiles, others = [], [], []
    for f in files:
        doc = _json(f)
        if isinstance(doc, dict) and "profile_id" in doc and "quality_mix" in doc:
            profiles.append(f)
        elif isinstance(doc, dict) and len(CONFIG_KEYS & doc.keys()) >= 2 and "entities" not in doc:
            configs.append(f)
        else:
            others.append(f)
    if not configs:
        raise UploadError("no generation config among the uploaded files: upload your generation_config.json "
                          "(a JSON file with seed, volume, defects, ...)")
    if len(configs) > 1:
        raise UploadError("more than one generation config uploaded: " + ", ".join(f.name for f in configs))
    return configs[0], (profiles[0] if profiles else None), others


def choose_schema(config: dict[str, Any], others: list[UploadedFile]) -> tuple[UploadedFile, str]:
    """The schema file: the one named in the config's schema.path if uploaded, else the only one."""
    wanted = Path(str((config.get("schema") or {}).get("path") or "")).name
    readable = []
    for f in others:
        try:
            readable.append((f, detect_format(f.text, f.name)))
        except Exception:
            continue
    if not readable:
        found = find_known_schema(str((config.get("schema") or {}).get("path") or ""))
        if found is not None:
            return found, detect_format(found.text, found.name)
        hint = f" ({wanted})" if wanted else ""
        raise UploadError(f"no schema file among the uploaded files, and {wanted or 'the schema'} is not one we have: "
                          f"upload the schema the config uses{hint} as SQL, JSON Schema, OpenAPI, a CSV data "
                          "dictionary or canonical JSON")
    for f, fmt in readable:
        if wanted and f.name == wanted:
            return f, fmt
    if len(readable) == 1:
        return readable[0]
    raise UploadError(f"several schema files uploaded ({', '.join(f.name for f, _ in readable)}) and none is called "
                      f"{wanted or 'what the config names'}; upload only the one to use")


def find_known_schema(path: str) -> UploadedFile | None:
    """The config's schema.path when no schema was uploaded: looked up from the current folder and
    the repo (and every folder above), then inside the organisers' sample package."""
    if not path:
        return None
    for base in [Path.cwd(), *Path.cwd().parents, *Path(__file__).resolve().parents]:
        candidate = base / path
        if candidate.is_file():
            return UploadedFile(candidate.name, candidate.read_bytes())
    from ..samples import SampleFiles
    samples = SampleFiles.locate(Path(__file__).resolve().parent)
    if samples is not None:
        try:
            return UploadedFile(Path(path).name, samples.read_bytes(path))
        except (FileNotFoundError, KeyError):
            return None
    return None


def generate_from_upload(files: list[UploadedFile], root: Path, formats: list[str] | None = None) -> RunOutcome:
    started = time.monotonic()
    files = unpack(files)
    config_file, profile_file, others = sort_files(files)
    raw = _json(config_file)
    schema_file, fmt = choose_schema(raw, others)
    uploaded_names = {f.name for f in files}
    schema = convert_text(schema_file.text, fmt, filename=schema_file.name).schema
    run_id = "run_" + uuid.uuid4().hex[:12]
    folder = root / run_id
    out = folder / "output"
    (folder / "input").mkdir(parents=True)
    for f in (config_file, schema_file, *( [profile_file] if profile_file else [])):
        (folder / "input" / f.name).write_bytes(f.data)
    notes: list[str] = []
    if schema_file.name not in uploaded_names:
        notes.append(f"no schema uploaded: used {schema_file.name}, the schema the config names, from the sample data")
    profile: Profile | None = None
    if profile_file is not None:
        profile = Profile.from_dict(_json(profile_file), profile_file.name)
        notes.append(f"profile {profile.profile_id} from {profile_file.name}")
    else:
        profile = load_profile(raw)                        # the built-in profile the config names
    config = GenerationConfig.from_dict(raw)
    pack_id = re.sub(r"\.json$", "", str(raw.get("config_id") or config_file.name)) or run_id
    result = run(schema, config, out, formats=formats, profile=profile, pack_id=pack_id)

    steps = [
        f"schema {schema_file.name} read as {fmt}: {len(schema.entities)} entities, {len(schema.relationships)} "
        f"relationships, {len(schema.rules)} rules",
        f"valid rows checked against the schema and the config: {result.validation.summary()}",
        f"profile {result.profile.profile_id}: {len(result.mutation.ledger)} ledger entries from "
        f"{len(result.mutation.allocation)} rules",
        f"checked again: {result.final_validation.summary()}",
        f"ledger vs validator: {result.reconciliation.summary()}",
    ]
    if result.reports:
        steps.append(f"quality report: {result.reports.status}")
    notes += [s for s in result.mutation.skipped]
    notes += [f"{a.rule_id} {a.defect_id}: {a.applied} of {a.requested} rows ({a.note})"
              for a in result.mutation.allocation if a.applied != a.requested]
    notes += [f"{s.format} not written: {s}" for s in result.written.skipped]
    bundle = _bundle(folder, out)
    listing = [{"path": p.relative_to(out).as_posix(), "bytes": p.stat().st_size}
               for p in sorted(out.rglob("*")) if p.is_file()]
    status = result.reports.status if result.reports else ("PASS" if result.reconciliation.ok else "FAIL")
    return RunOutcome(run_id, folder, bundle, status, steps, listing, notes, time.monotonic() - started)


def _bundle(folder: Path, out: Path) -> Path:
    path = folder / "synthforge_output.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out.rglob("*")):
            if p.is_file():
                z.write(p, Path("output") / p.relative_to(out))
        for p in sorted((folder / "input").glob("*")):
            z.write(p, Path("input") / p.name)
    return path


def _json(f: UploadedFile) -> Any:
    if not f.name.lower().endswith(".json"):
        return None
    try:
        return json.loads(f.text)
    except (ValueError, UnicodeDecodeError):
        return None


class RunStore:
    """Finished runs, so their zip can be downloaded after the page shows the result."""

    def __init__(self, root: Path | None = None, keep: int = 50) -> None:
        self.root = Path(root or tempfile.mkdtemp(prefix="synthforge-runs-"))
        self.keep = keep
        self.runs: dict[str, RunOutcome] = {}

    def add(self, outcome: RunOutcome) -> None:
        self.runs[outcome.run_id] = outcome
        while len(self.runs) > self.keep:                    # keep the disk tidy
            old = self.runs.pop(next(iter(self.runs)))
            shutil.rmtree(old.folder, ignore_errors=True)
