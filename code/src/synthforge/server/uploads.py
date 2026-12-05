"""Upload and generate: the uploaded files -> one pipeline run -> one zip to download.

The page has a slot for each kind of file, so nothing is guessed and nothing is read from
the server's own disk:

    config    generation_config.json (required)
    schemas   one or more schema files (required): SQL DDL, JSON Schema, OpenAPI, a CSV data
              dictionary or canonical JSON. Stage 1 detects the format of each from its content;
              canonical JSON is used as it is, and the other formats are converted to canonical
              JSON (kept with the run) only when the canonical JSON uploaded is not enough. File
              names and the config's schema.path are not used. The schema with the config's entities is the main one;
              a later version of it is a schema drift's target (P03 drifts to version 2).
    profile   a profile JSON, required when the config asks for defects or anomalies (defects,
              boundary_cases or a quality_mix percentage above 0) and ignored otherwise. There is
              no built-in or default profile: a run of valid data only uses no profile at all.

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
from ..pipeline import SchemaFile, run
from ..profiles import Profile, profile_problems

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
class ReadSchema:
    """One uploaded schema file, as stage 1 read it."""
    upload: UploadedFile
    format: str
    schema: CanonicalSchema

    @property
    def converted(self) -> bool:
        return self.format != "canonical_json"

    def describe(self) -> str:
        return f"{self.upload.name} ({self.format}, {self.schema.schema_id} {self.schema.schema_version})"


@dataclass
class SchemaChoice:
    """The schemas a run uses. main: the schema the data is made from. drift: each schema drift's
    params.to_schema -> the uploaded schema it drifts to. unused: uploads the run does not need
    (for example the same schema in a second format). unused_uploads: uploads in another format
    that were not converted at all, because the canonical JSON uploaded was enough."""
    main: ReadSchema
    drift: dict[str, ReadSchema]
    unused: list[ReadSchema]
    uploads: list[UploadedFile]                             # the uploads that were read
    notes: list[str] = field(default_factory=list)
    unused_uploads: list[UploadedFile] = field(default_factory=list)   # not converted: canonical JSON was enough


def conversion_hints(config: dict[str, Any]) -> Hints:
    """What the config says that a schema file may not: the name of the record type a CSV data
    dictionary or a JSON Schema describes without naming it. That is the stream's entity in
    pipeline mode, else the one entity the volume names."""
    entity = _config_entities(config)
    return Hints(entity_name=entity[0] if len(entity) == 1 else None)


def _config_entities(config: dict[str, Any]) -> list[str]:
    """The entities the config makes data for: the pipeline's stream, else the volume's keys."""
    pipeline = config.get("pipeline")
    if isinstance(pipeline, dict) and pipeline.get("stream"):
        return [str(pipeline["stream"])]
    volume = config.get("volume")
    return [str(k) for k in volume] if isinstance(volume, dict) else []


def _drift_targets(config: dict[str, Any]) -> list[str]:
    """Each SCHEMA_DRIFT rule's params.to_schema, in the config's order."""
    found: list[str] = []
    for item in config.get("defects") or []:
        if isinstance(item, dict) and item.get("defect_id") == "SCHEMA_DRIFT":
            target = (item.get("params") or {}).get("to_schema")
            if target and str(target) not in found:
                found.append(str(target))
    return found


def _version(schema: CanonicalSchema) -> tuple:
    """schema_version for sorting: 1.10.0 after 1.9.0; anything that is not numbers sorts as text."""
    parts = str(schema.schema_version or "").split(".")
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts)


def read_schemas(schemas: list[UploadedFile], config: dict[str, Any]) -> SchemaChoice:
    """Read the uploaded schemas by their format; file names and the config's schema.path play
    no part. Canonical JSON is used as it is. Any other format (SQL DDL, JSON Schema, OpenAPI,
    a CSV data dictionary) is converted to canonical JSON by stage 1, and only when the canonical
    JSON uploaded does not already give the run what it needs (see _choose)."""
    if not schemas:
        raise UploadError("upload at least one schema file")
    names = [f.name for f in schemas]
    if len(set(names)) != len(names):
        raise UploadError("two schema files have the same name: " + ", ".join(sorted({n for n in names if names.count(n) > 1})))
    canonical: list[ReadSchema] = []
    others: list[tuple[UploadedFile, str]] = []
    for f in schemas:
        try:
            fmt = detect_format(f.text, f.name)
        except Exception:
            raise UploadError(f"{f.name} is not a schema we can read (SQL DDL, JSON Schema, OpenAPI, CSV data "
                              "dictionary or canonical JSON)") from None
        if fmt != "canonical_json":
            others.append((f, fmt))
            continue
        try:
            canonical.append(ReadSchema(f, fmt, CanonicalSchema.from_json(f.text)))
        except Exception as e:
            raise UploadError(f"{f.name} is canonical JSON that does not follow the canonical model: {e}") from None

    if canonical:                                           # canonical JSON alone, if it is enough
        try:
            choice = _choose(canonical, config)
        except UploadError:
            if not others:
                raise
        else:
            choice.unused_uploads = [f for f, _ in others]
            return choice

    hints = conversion_hints(config)                        # else stage 1 converts the other formats
    readable = list(canonical)
    notes: list[str] = []
    for f, fmt in others:
        try:
            readable.append(ReadSchema(f, fmt, convert_text(f.text, fmt, hints, filename=f.name).schema))
        except Exception as e:                              # stage 1 says why (for example a CSV of sample rows)
            notes.append(f"{f.name} not used: it could not be read as {fmt}: {e}")
    if not readable:
        raise UploadError("none of the uploaded schemas could be read: " + "; ".join(notes))
    choice = _choose(readable, config)
    choice.notes = notes + choice.notes
    return choice


def _choose(readable: list[ReadSchema], config: dict[str, Any]) -> SchemaChoice:
    """The main schema and the drift targets among the schemas read.

    Schemas with the same entities and version are one schema in several formats; canonical
    JSON is used when it is among them, else the first other format. The main schema is the one
    with the entities the config makes data for, at the lowest version; the later versions go,
    in order, to the config's schema drifts."""
    groups: dict[tuple, list[ReadSchema]] = {}
    for r in readable:
        key = (frozenset(e.name for e in r.schema.entities), _version(r.schema))
        groups.setdefault(key, []).append(r)
    unused: list[ReadSchema] = []
    picked: list[ReadSchema] = []
    for members in groups.values():
        best = next((r for r in members if not r.converted), members[0])
        picked.append(best)
        unused += [r for r in members if r is not best]

    wanted = set(_config_entities(config))
    fits = [r for r in picked if wanted <= {e.name for e in r.schema.entities}] if wanted else picked
    if not fits:
        raise UploadError(f"none of the uploaded schemas has the entities the config makes data for "
                          f"({', '.join(sorted(wanted))}): " + "; ".join(
                              f"{r.describe()} has {', '.join(e.name for e in r.schema.entities)}" for r in picked))
    fits.sort(key=lambda r: _version(r.schema))
    main = fits[0]
    later = [r for r in fits[1:] if _version(r.schema) > _version(main.schema)]

    targets = _drift_targets(config)
    if len(later) < len(targets):
        raise UploadError(f"the config's schema drift needs {len(targets)} later version(s) of "
                          f"{main.schema.schema_id} than {main.schema.schema_version}, and {len(later)} "
                          "was uploaded; add the version it drifts to, in any schema format")
    drift = dict(zip(targets, later))
    unused += [r for r in picked if r is not main and r not in drift.values()]
    return SchemaChoice(main, drift, unused, [r.upload for r in readable])


def _canonical_name(r: ReadSchema) -> str:
    """The file name stage 1's canonical JSON is saved under: the upload's name, .canonical.json."""
    stem = PurePosixPath(r.upload.name).name
    stem = stem[:stem.rfind(".")] if "." in stem else stem
    return stem + ".canonical.json"


QUALITY_PCT_KEYS = ("bad_pct", "anomaly_pct", "boundary_valid_pct")


def anomaly_requests(config: dict[str, Any]) -> list[str]:
    """What in the config asks for defects or anomalies, for example ["defects (17)",
    "quality_mix.dataset.bad_pct 60"]: a non-empty defects[] or boundary_cases[], or a quality_mix
    percentage above 0 at the dataset or an entity level (the levels the mutation step reads).
    An empty list means the config asks for valid data only."""
    found = [f"{key} ({len(config[key])})" for key in ("defects", "boundary_cases")
             if isinstance(config.get(key), list) and config[key]]
    mix = config.get("quality_mix")
    if not isinstance(mix, dict):
        return found
    entities = mix.get("entities") if isinstance(mix.get("entities"), dict) else {}
    levels = [("quality_mix.dataset", mix.get("dataset"))]
    levels += [(f"quality_mix.entities.{name}", level) for name, level in entities.items()]
    for where, level in levels:
        if not isinstance(level, dict):
            continue
        for key in QUALITY_PCT_KEYS:
            value = level.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                found.append(f"{where}.{key} {value}")
    return found


def _profile_json(profile_file: UploadedFile) -> dict[str, Any]:
    """The uploaded profile as a checked JSON object, or an UploadError saying what is wrong with it."""
    shape = "a profile JSON is an object with profile_id, quality_mix and suggested_defects"
    try:
        data = json.loads(profile_file.text)
    except (ValueError, UnicodeDecodeError):
        raise UploadError(f"{profile_file.name} is not a profile: it is not valid JSON ({shape})") from None
    problems = profile_problems(data)
    if problems:
        raise UploadError(f"{profile_file.name} is not a valid profile: {'; '.join(problems)} ({shape})")
    return data


def read_profile(profile_file: UploadedFile | None, config: dict[str, Any]) -> tuple[Profile, list[str]]:
    """The profile the run uses, and notes about it.

    A profile is needed only when the config asks for defects or anomalies; then it must be
    uploaded, as there is no built-in or default profile. When the config asks for valid data
    only, no profile is used at all (Profile.none()), and an uploaded one is ignored with a note.
    An uploaded profile is always checked first (profile_problems), used or not: a wrong file in
    the profile slot is refused rather than silently ignored or read as an empty profile."""
    data = _profile_json(profile_file) if profile_file is not None else None
    asked = anomaly_requests(config)
    if not asked:
        ignored = [(f"{profile_file.name} not used: the config asks for no defects or anomalies, so no profile "
                    "is applied")] if profile_file is not None else []
        return Profile.none(), ignored
    if profile_file is None:
        named = config.get("profile_file") or config.get("profile")
        hint = f" (the config names {PurePosixPath(str(named)).name})" if named else ""
        raise UploadError(f"the config asks for defects or anomalies ({', '.join(asked)}), so it needs a profile: "
                          f"upload a profile JSON in the profile slot{hint}")
    profile = Profile.from_dict(data, profile_file.name)
    notes = [f"profile {profile.profile_id} from {profile_file.name}"]
    named = config.get("profile")
    if named and str(named) != profile.profile_id:
        notes.append(f"the config names profile {named}, but the uploaded profile is {profile.profile_id}; "
                     "the uploaded one is used")
    return profile, notes


def generate_from_upload(config_file: UploadedFile, schemas: list[UploadedFile], profile_file: UploadedFile | None,
                         root: Path, formats: list[str] | None = None) -> RunOutcome:
    started = time.monotonic()
    raw = read_config(config_file)
    choice = read_schemas(schemas, raw)
    main, schema, all_schemas = choice.main, choice.main.schema, schemas
    profile, profile_notes = read_profile(profile_file, raw)

    run_id = "run_" + uuid.uuid4().hex[:12]
    folder = root / run_id
    inputs = folder / "input"
    inputs.mkdir(parents=True)
    config_path = inputs / "generation_config.json"
    config_path.write_bytes(config_file.data)
    notes: list[str] = list(choice.notes)
    names = {f.name for f in all_schemas}
    for f in all_schemas:                                   # every upload, as it came
        (inputs / f.name).write_bytes(f.data)
    for r in [main, *choice.drift.values()]:                # and stage 1's canonical JSON of each one used
        if r.converted and _canonical_name(r) not in names:
            (inputs / _canonical_name(r)).write_text(r.schema.to_json(), encoding="utf-8")
    for target, r in choice.drift.items():
        notes.append(f"schema drift to {target}: {r.describe()}"
                     + (f", converted to canonical JSON as {_canonical_name(r)}" if r.converted else ""))
    notes += [f"{r.upload.name} not used (the run needs no other schema)" for r in choice.unused]
    notes += [f"{f.name} not converted: the canonical JSON uploaded is enough" for f in choice.unused_uploads]
    if profile_file is not None and anomaly_requests(raw):     # kept with the run only when it is used
        (inputs / profile_file.name).write_bytes(profile_file.data)
    notes += profile_notes
    config = GenerationConfig.from_dict(raw)
    pack_id = str(raw.get("config_id") or run_id)
    out = folder / "output"
    # the schema file the run used, for its hash in the manifest; named as the config names it when it is that file
    named = raw.get("schema", {}).get("path") if isinstance(raw.get("schema"), dict) else None
    label = str(named) if named and PurePosixPath(str(named)).name == main.upload.name else main.upload.name
    schema_file = SchemaFile(inputs / main.upload.name, label)
    result = run(schema, config, out, formats=formats, profile=profile, config_path=config_path, pack_id=pack_id,
                 schema_file=schema_file, drift_schemas={target: r.schema for target, r in choice.drift.items()})

    steps = [
        f"schema {main.upload.name} read as {main.format}"
        + (f", converted to canonical JSON as {_canonical_name(main)}" if main.converted else "")
        + f": {len(schema.entities)} entities, {len(schema.relationships)} relationships, {len(schema.rules)} rules"
        + (f" (also uploaded: {', '.join(f.name for f in all_schemas if f is not main.upload)})"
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
