"""Upload and generate: the uploaded files -> one pipeline run -> one zip to download.

The page has a slot for each kind of file, so nothing is guessed and nothing is read from
the server's own disk:

    config    generation_config.json (required)
    schemas   one or more schema files (required): SQL DDL, JSON Schema, OpenAPI, a CSV data
              dictionary or canonical JSON; the format of each is detected by stage 1. The main
              schema is the one named by the config's schema.path or, if that file is not
              uploaded, by schema.also_available_as. When it is not canonical JSON, stage 1
              converts it and the canonical JSON is kept with the run. The others are there for
              anything else the config names (P03's schema drift names a second schema).
    profile   a profile JSON (optional; otherwise the built-in profile the config names)

Then the same run as `python -m synthforge generate`: valid data checked against schema and
config, the defects of the config and profile, the ledger checked against the validator,
every output format, the quality report and the manifest. All of it comes back as one zip.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from ..canonical import CanonicalSchema
from ..converters import Hints, convert_text, detect_format
from ..generator import GenerationConfig
from ..pipeline import run
from ..profiles import Profile, load_profile

CONFIG_KEYS = {"seed", "volume", "defects", "quality_mix", "distributions", "boundary_cases", "outputs", "mode",
               "config_id", "config_version", "date_range", "schema", "pipeline", "api"}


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


def read_config(f: UploadedFile) -> dict[str, Any]:
    try:
        doc = json.loads(f.text)
    except (ValueError, UnicodeDecodeError):
        raise UploadError(f"{f.name} is not JSON: upload your generation_config.json in the config slot") from None
    if not isinstance(doc, dict) or len(CONFIG_KEYS & doc.keys()) < 2 or "entities" in doc:
        raise UploadError(f"{f.name} does not look like a generation config (seed, volume, schema, defects, ...); "
                          "a schema goes in the schema slot")
    return doc


@dataclass
class SchemaChoice:
    """The schemas a run uses, as stage 1 read them.

    main/format/schema: the main schema's upload, the format stage 1 read it as and the canonical
    schema it became. converted: each canonical JSON file the config names (schema.path, a drift's
    to_schema) that was not uploaded, made by stage 1 from the upload of the same schema in
    another format, as file name -> (upload it came from, canonical schema)."""
    main: UploadedFile
    format: str
    schema: CanonicalSchema
    uploads: list[UploadedFile]
    converted: dict[str, tuple[UploadedFile, CanonicalSchema]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


_FORMAT_TAGS = (".canonical", ".schema", ".openapi", ".data_dictionary", ".dictionary", ".ddl")


def schema_stem(name: str) -> str:
    """The name a schema goes by whatever its format: shipment_event.v2.schema.json,
    shipment_event.v2.canonical.json and shipment_event.v2.sql are all shipment_event.v2."""
    stem = PurePosixPath(name).name
    stem = stem[:stem.rfind(".")] if "." in stem else stem
    for tag in _FORMAT_TAGS:
        if stem.endswith(tag):
            return stem[:-len(tag)]
    return stem


def schema_names(config: dict[str, Any]) -> list[str]:
    """The file names the config accepts as its schema, in order of preference: schema.path, then
    each of schema.also_available_as (the same schema in another format)."""
    block = config.get("schema") or {}
    if not isinstance(block, dict):
        return []
    others = block.get("also_available_as") or []
    paths = [block.get("path")] + ([others] if isinstance(others, str) else list(others))
    names: list[str] = []
    for p in paths:
        name = PurePosixPath(str(p)).name if p else ""
        if name and name not in names:
            names.append(name)
    return names


def conversion_hints(config: dict[str, Any]) -> Hints:
    """What the config says that a schema file in another format may not: the name of the record
    type a CSV data dictionary or a JSON Schema describes without naming it. That is the stream's
    entity in pipeline mode, else the one entity the volume names."""
    pipeline = config.get("pipeline")
    entity = pipeline.get("stream") if isinstance(pipeline, dict) else None
    volume = config.get("volume")
    if not entity and isinstance(volume, dict) and len(volume) == 1:
        entity = next(iter(volume))
    return Hints(entity_name=str(entity) if entity else None)


def _canonical_paths(config: Any) -> list[str]:
    """Every canonical JSON file name the config points at (schema.path, a drift's to_schema, ...)."""
    found: list[str] = []
    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str) and value.endswith(".canonical.json"):
            name = PurePosixPath(value).name
            if name not in found:
                found.append(name)
    walk(config)
    return found


def read_schemas(schemas: list[UploadedFile], config: dict[str, Any]) -> SchemaChoice:
    """Pick the main schema from the uploads and turn every schema that is not canonical JSON
    into canonical JSON with stage 1.

    Every format stage 1 reads is accepted (SQL DDL, JSON Schema, OpenAPI, CSV data dictionary,
    canonical JSON). The main schema is the first upload named by schema.path or, failing that,
    by schema.also_available_as; with one usable upload and no name match, that one is used.
    Each other canonical file the config names (a drift's to_schema) and that was not uploaded
    is made from the upload with the same stem. An upload stage 1 can't convert is passed over
    with a note, unless nothing else is left."""
    if not schemas:
        raise UploadError("upload at least one schema file")
    names = [f.name for f in schemas]
    if len(set(names)) != len(names):
        raise UploadError("two schema files have the same name: " + ", ".join(sorted({n for n in names if names.count(n) > 1})))
    hints = conversion_hints(config)
    readable: dict[str, tuple[str, CanonicalSchema]] = {}
    problems: dict[str, str] = {}
    for f in schemas:
        try:
            fmt = detect_format(f.text, f.name)
        except Exception:
            raise UploadError(f"{f.name} is not a schema we can read (SQL DDL, JSON Schema, OpenAPI, CSV data "
                              "dictionary or canonical JSON)") from None
        try:
            readable[f.name] = (fmt, convert_text(f.text, fmt, hints if fmt != "canonical_json" else None,
                                                  filename=f.name).schema)
        except Exception as e:                              # stage 1 says why (for example a sample-data CSV)
            problems[f.name] = f"{f.name} could not be read as {fmt}: {e}"

    wanted = schema_names(config)
    by_name = {f.name: f for f in schemas}
    main = next((by_name[n] for n in wanted if n in readable), None)
    if main is None and len(readable) == 1:
        main = by_name[next(iter(readable))]
    if main is None:
        if not readable:
            raise UploadError("none of the uploaded schemas could be read: " + "; ".join(problems.values()))
        accepted = " or ".join(wanted) if wanted else "no file"
        unusable = [problems[n] for n in wanted if n in problems]
        raise UploadError(f"the config's schema.path (or also_available_as) names {accepted}, and none of the "
                          f"uploaded schemas ({', '.join(names)}) is one of them that can be read; rename one or "
                          "upload only the one to use" + (f" ({'; '.join(unusable)})" if unusable else ""))
    fmt, schema = readable[main.name]

    converted: dict[str, tuple[UploadedFile, CanonicalSchema]] = {}
    main_canonical = wanted[0] if wanted and wanted[0].endswith(".canonical.json") else \
        schema_stem(main.name) + ".canonical.json"
    if fmt != "canonical_json" and main_canonical not in by_name:
        converted[main_canonical] = (main, schema)
    for name in _canonical_paths(config):                   # drift targets and any other canonical file named
        if name in by_name or name in converted or name == main_canonical:
            continue
        source = next((f for f in schemas if f.name in readable and readable[f.name][0] != "canonical_json"
                       and schema_stem(f.name) == schema_stem(name)), None)
        if source is None:
            raise UploadError(f"the config also names {name} (for example a schema drift's to_schema); upload it, "
                              f"or the same schema in another format (named {schema_stem(name)}.<format>)")
        converted[name] = (source, readable[source.name][1])
    notes = [problems[f.name] for f in schemas if f.name in problems]
    return SchemaChoice(main, fmt, schema, schemas, converted, notes)


def _referenced_paths(config: Any, name: str) -> set[str]:
    """Every path string in the config that ends with this file name (schema.path, a drift's to_schema, ...)."""
    found: set[str] = set()
    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str) and PurePosixPath(value).name == name and not PurePosixPath(value).is_absolute() \
                and ".." not in PurePosixPath(value).parts:
            found.add(value)
    walk(config)
    return found


def generate_from_upload(config_file: UploadedFile, schemas: list[UploadedFile], profile_file: UploadedFile | None,
                         root: Path, formats: list[str] | None = None) -> RunOutcome:
    started = time.monotonic()
    raw = read_config(config_file)
    choice = read_schemas(schemas, raw)
    main, fmt, schema, all_schemas = choice.main, choice.format, choice.schema, choice.uploads

    run_id = "run_" + uuid.uuid4().hex[:12]
    folder = root / run_id
    inputs = folder / "input"
    inputs.mkdir(parents=True)
    config_path = inputs / "generation_config.json"
    config_path.write_bytes(config_file.data)
    notes: list[str] = list(choice.notes)
    for name, (source, made) in choice.converted.items():   # stage 1's canonical JSON, kept with the run
        text = made.to_json()
        (inputs / name).write_text(text, encoding="utf-8")
        for ref in _referenced_paths(raw, name):             # where the config expects it
            target = folder / ref
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        if source is not main:
            notes.append(f"{name} made from {source.name} by stage 1")
    canonical = next((n for n, (source, _) in choice.converted.items() if source is main), None)
    for f in all_schemas:                                  # each schema where the config's paths point (inside the run)
        (inputs / f.name).write_bytes(f.data)
        refs = _referenced_paths(raw, f.name)
        for ref in refs:
            target = folder / ref
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.data)
        if f is not main and not refs and not any(src is f for src, _ in choice.converted.values()):
            notes.append(f"{f.name} was uploaded but the config does not name it")
    profile: Profile
    if profile_file is not None:
        try:
            profile = Profile.from_dict(json.loads(profile_file.text), profile_file.name)
        except (ValueError, UnicodeDecodeError):
            raise UploadError(f"{profile_file.name} is not a profile JSON") from None
        (inputs / profile_file.name).write_bytes(profile_file.data)
        notes.append(f"profile {profile.profile_id} from {profile_file.name}")
    else:
        profile = load_profile({k: v for k, v in raw.items() if k != "profile_file"})    # built-in, by name
    config = GenerationConfig.from_dict(raw)
    pack_id = str(raw.get("config_id") or run_id)
    out = folder / "output"
    result = run(schema, config, out, formats=formats, profile=profile, config_path=config_path, pack_id=pack_id)

    steps = [
        f"schema {main.name} read as {fmt}"
        + (f", converted to canonical JSON as {canonical}" if canonical else "")
        + f": {len(schema.entities)} entities, {len(schema.relationships)} "
        f"relationships, {len(schema.rules)} rules" + (f" (also uploaded: {', '.join(f.name for f in all_schemas if f is not main)})"
                                                       if len(all_schemas) > 1 else ""),
        f"valid rows checked against the schema and the config: {result.validation.summary()}",
        f"profile {result.profile.profile_id}: {len(result.mutation.ledger)} ledger entries from "
        f"{len(result.mutation.allocation)} rules",
        f"checked again: {result.final_validation.summary()}",
        f"ledger vs validator: {result.reconciliation.summary()}",
    ]
    if result.reports:
        steps.append(f"quality report: {result.reports.status}")
    notes += list(result.mutation.skipped)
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
