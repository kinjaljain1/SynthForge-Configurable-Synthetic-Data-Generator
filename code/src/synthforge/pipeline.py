"""One generation run, in a fixed order:

    1. generate   the full volume of valid rows               (synthforge.generator)
    2. validate   every row against the schema and the config  (synthforge.validator)
                  -> must be zero findings, or the run stops here
    3. mutate     defects, anomalies and boundary values, by the config's and the
                  profile's percentages and counts; every change goes in the ledger
                                                               (synthforge.mutation)
    4. re-check   validate the changed rows (schema only) and match the findings with
                  the ledger: every bad entry found, nothing else -> or the run stops
    5. write      the requested formats and anomaly_ledger.csv (synthforge.engines);
                  in api mode the requests, responses, batch call, contract cases and
                  expected outcomes instead (synthforge.api)

In api mode the row counts come from the config's api block (valid cases plus one case per
defect), and each defect rule only changes rows of its own group of cases.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path

from .api import ApiCases, echo_requests, order_ledger, plan_cases, write_api
from .canonical import CanonicalSchema
from .converters import convert_file
from .dataset import Dataset
from .engines import EngineResult, WriteOptions, write_formats
from .generator import ConfigError, GenerationConfig, GenerationError, generate
from .mutation import MutationResult, PlanError, Reconciliation, mutate, reconcile, write_ledger
from .profiles import Profile, apply_to_config, load_profile
from .validator import ValidationReport, validate


@dataclass
class Made:
    """Steps 1 to 4 of a run: the rows, made, checked, changed and checked again (nothing written yet)."""
    config: GenerationConfig              # as used: in api mode with the volume the cases imply
    validation: ValidationReport          # the valid rows, checked against schema + config: 0 findings
    profile: Profile
    mutation: MutationResult
    final_validation: ValidationReport    # the changed rows, checked against the schema
    reconciliation: Reconciliation        # the ledger vs final_validation
    settings_from_profile: list[str] = field(default_factory=list)
    api: ApiCases | None = None           # api mode: the cases (single requests, batch items, responses)

    @property
    def dataset(self) -> Dataset:
        return self.mutation.dataset


@dataclass
class RunResult(Made):
    ledger_path: Path = Path("anomaly_ledger.csv")
    written: EngineResult = field(default_factory=EngineResult)


def make(schema: CanonicalSchema, config: GenerationConfig, profile: Profile | None = None,
         config_path: str | Path | None = None) -> Made:
    """Generate, validate (must be 0 findings), mutate, and check the ledger against the validator."""
    profile = profile or load_profile(config.raw, config_path)
    settings = apply_to_config(profile, config.raw)

    cases = plan_cases(schema, config) if config.mode == "api" else None
    if cases is None:
        clean = generate(schema, config)
    else:
        config = _with_api_volume(config, cases)
        clean = echo_requests(generate(schema, dataclasses.replace(config, volume=cases.generation_volume())), cases)
    report = validate(clean, config)
    if not report.ok:
        raise GenerationError(f"the generated rows are not valid ({report.summary()}):\n{_first(report)}")

    try:
        mutation = mutate(clean, config, profile, cases.scope if cases else None)
    except PlanError as exc:
        if config.mode != "pipeline":
            raise
        raise PlanError(f"{exc}\n(this config is in pipeline mode; step 4 handles dataset and api mode so far: "
                        "event-stream defects are not done yet)") from None
    if cases is not None:
        mutation.ledger = order_ledger(mutation.ledger, cases)
    final = validate(mutation.dataset)
    reconciliation = reconcile(mutation.ledger, final.findings)
    if not reconciliation.ok:
        raise GenerationError(f"the changed rows don't match the ledger: {reconciliation.summary()}\n{_first(final)}")
    return Made(config, report, profile, mutation, final, reconciliation, settings, cases)


def run(schema: CanonicalSchema, config: GenerationConfig, out_dir: str | Path,
        formats: list[str] | None = None, profile: Profile | None = None,
        config_path: str | Path | None = None, pack_id: str | None = None) -> RunResult:
    """make(), then write: the data and anomaly_ledger.csv under out_dir."""
    made = make(schema, config, profile, config_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ledger_path = out / "anomaly_ledger.csv"
    pack = pack_id or made.config.config_id or schema.schema_id
    ledger = made.mutation.ledger
    if made.api is None:
        write_ledger(ledger, ledger_path, pack)
        written = write_formats(made.dataset, formats or made.config.formats or "all", WriteOptions(out / "data"))
    else:
        write_ledger(ledger, ledger_path, pack, position_text=lambda e: e.record_ref)
        tables = {e.name: list(made.dataset.rows(e.name)) for e in made.dataset.entities()}
        written = EngineResult(write_api(made.api, schema, made.config, tables, made.final_validation.findings,
                                         ledger, out / "data"))
    return RunResult(**{f.name: getattr(made, f.name) for f in dataclasses.fields(Made)},
                     ledger_path=ledger_path, written=written)


def _with_api_volume(config: GenerationConfig, cases: ApiCases) -> GenerationConfig:
    """The config with the row counts the api block implies (a volume entry must agree with them)."""
    volume = cases.volume()
    for entity, rows in volume.items():
        given = config.volume.get(entity)
        if given is not None and given != rows:
            raise ConfigError(f"volume.{entity} is {given}, but the api block makes {rows} cases")
    return dataclasses.replace(config, volume={**config.volume, **volume})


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
