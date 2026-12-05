"""One generation run, in a fixed order:

    1. generate   the full volume of valid rows               (synthforge.generator)
    2. validate   every row against the schema and the config  (synthforge.validator)
                  -> must be zero findings, or the run stops here
    3. mutate     defects, anomalies and boundary values, by the config's and the
                  profile's percentages and counts; every change goes in the ledger
                                                               (synthforge.mutation)
    4. re-check   validate the changed rows (schema only) and match the findings with
                  the ledger: every bad entry found, nothing else -> or the run stops
    5. write      the requested formats and anomaly_ledger.csv (synthforge.engines)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .canonical import CanonicalSchema
from .converters import convert_file
from .dataset import Dataset
from .engines import EngineResult, WriteOptions, write_formats
from .generator import GenerationConfig, GenerationError, generate
from .mutation import MutationResult, PlanError, Reconciliation, mutate, reconcile, write_ledger
from .profiles import Profile, apply_to_config, load_profile
from .validator import ValidationReport, validate


@dataclass
class RunResult:
    dataset: Dataset                      # what was written (after step 4)
    validation: ValidationReport          # the valid rows, checked against schema + config: 0 findings
    profile: Profile
    mutation: MutationResult
    final_validation: ValidationReport    # the written rows, checked against the schema
    reconciliation: Reconciliation        # the ledger vs final_validation
    ledger_path: Path
    written: EngineResult
    settings_from_profile: list[str] = field(default_factory=list)


def run(schema: CanonicalSchema, config: GenerationConfig, out_dir: str | Path,
        formats: list[str] | None = None, profile: Profile | None = None,
        config_path: str | Path | None = None, pack_id: str | None = None) -> RunResult:
    out = Path(out_dir)
    profile = profile or load_profile(config.raw, config_path)
    settings = apply_to_config(profile, config.raw)

    clean = generate(schema, config)
    report = validate(clean, config)
    if not report.ok:
        raise GenerationError(f"the generated rows are not valid ({report.summary()}):\n{_first(report)}")

    try:
        mutation = mutate(clean, config, profile)
    except PlanError as exc:
        if config.mode == "dataset":
            raise
        raise PlanError(f"{exc}\n(this config is in {config.mode} mode; step 4 handles dataset mode so far: "
                        "event-stream defects and nested API fields are not done yet)") from None
    final = validate(mutation.dataset)
    reconciliation = reconcile(mutation.ledger, final.findings)
    if not reconciliation.ok:
        raise GenerationError(f"the changed rows don't match the ledger: {reconciliation.summary()}\n{_first(final)}")

    out.mkdir(parents=True, exist_ok=True)
    ledger_path = out / "anomaly_ledger.csv"
    write_ledger(mutation.ledger, ledger_path, pack_id or config.config_id or schema.schema_id)
    written = write_formats(mutation.dataset, formats or config.formats or "all", WriteOptions(out / "data"))
    return RunResult(mutation.dataset, report, profile, mutation, final, reconciliation, ledger_path, written, settings)


def find_schema(config: GenerationConfig, config_path: str | Path, schema_path: str | None = None) -> CanonicalSchema:
    """The schema given on the command line, else the config's schema.path, looked up from the
    current folder and from the config's folder and every folder above it."""
    if schema_path:
        return convert_file(schema_path).schema
    if not config.schema_path:
        raise FileNotFoundError("the config names no schema (schema.path); pass one with --schema")
    config_dir = Path(config_path).resolve().parent
    for base in [Path.cwd(), config_dir, *config_dir.parents]:
        candidate = base / config.schema_path
        if candidate.is_file():
            return convert_file(candidate).schema
    raise FileNotFoundError(f"schema {config.schema_path} not found next to the config or above it; pass --schema")


def pack_id_for(config_path: str | Path) -> str | None:
    """The organisers' packs keep the config in <pack>/input/: the pack's folder name is its id."""
    path = Path(config_path).resolve()
    return path.parent.parent.name if path.parent.name == "input" else None


def _first(report: ValidationReport, limit: int = 20) -> str:
    return "\n".join(f"  {f}" for f in report.findings[:limit])
