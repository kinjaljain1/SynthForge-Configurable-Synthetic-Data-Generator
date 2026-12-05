"""The organisers' sample files as answer keys, read straight from their zip (never unpacked or changed).

Stage 1 (converters): each schema folder gives one model twice, as a native file (SQL, JSON
Schema, OpenAPI, CSV dictionary) and as the organisers' canonical JSON. Converting the native
file must give the canonical file, apart from known gaps: things the native format has no
way to say, which no converter can recover.

Stage 3 (output engines): the packs hold the same rows in every format. We read their JSON
rows, write all formats ourselves, and compare file by file with theirs (see output_check.py).
"""
from __future__ import annotations

import datetime as dt
import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .canonical import CanonicalSchema
from .compare import CompareReport, compare_schemas
from .converters import ConversionResult, Hints, convert_text
from .dataset import Dataset, read_rows
from .engines import EngineResult, WriteOptions, write_formats
from .output_check import compare_files

SAMPLE_ZIP = Path("docs") / "Data and FAQs" / "UC08_SynthForge_Sample_Data.zip"
ENV_VAR = "SYNTHFORGE_SAMPLES"          # optional: a sample zip or an unzipped folder


class SampleFiles:
    """Reads sample files by their path inside the organisers' package, from the zip or a folder."""

    def __init__(self, location: Path) -> None:
        self.location = Path(location)
        self._zip = zipfile.ZipFile(self.location) if self.location.is_file() else None

    @classmethod
    def locate(cls, start: Path | None = None) -> SampleFiles | None:
        """$SYNTHFORGE_SAMPLES if set, else docs/Data and FAQs/...zip in start or any folder above it."""
        if os.environ.get(ENV_VAR):
            return cls(Path(os.environ[ENV_VAR]))
        start = Path(start or Path.cwd()).resolve()
        for folder in [start, *start.parents]:
            if (folder / SAMPLE_ZIP).is_file():
                return cls(folder / SAMPLE_ZIP)
        return None

    def read_bytes(self, relative: str) -> bytes:
        if self._zip is not None:
            member = next((n for n in self._zip.namelist() if n == relative or n.endswith("/" + relative)), None)
            if member is None:
                raise FileNotFoundError(f"{relative} is not in {self.location}")
            return self._zip.read(member)
        for candidate in (self.location / relative, self.location / "SynthForge_Sample_Data" / relative):
            if candidate.is_file():
                return candidate.read_bytes()
        raise FileNotFoundError(f"{relative} is not under {self.location}")

    def read_text(self, relative: str) -> str:
        return self.read_bytes(relative).decode("utf-8-sig")

    def __str__(self) -> str:
        return str(self.location)


# ---- stage 1: converters ----------------------------------------------------------------

@dataclass(frozen=True)
class SampleCase:
    source: str                          # native schema, relative to the sample package root
    reference: str                       # the organisers' canonical version of it
    format_id: str
    hints: Hints                         # names the native file does not carry
    known_gaps: dict[str, str] = field(default_factory=dict)   # compare path -> why it can't be recovered

    @property
    def name(self) -> str:
        return PurePosixPath(self.source).name


_SQL_NO_MIN_LENGTH = "SQL has no way to say 'not empty' (min_length 1)"
_OPENAPI_NO_TIME_RANGE = "OpenAPI has no min/max for date-time strings"

SAMPLE_CASES: tuple[SampleCase, ...] = (
    SampleCase("01_schemas/relational_etl/retail_orders.sql",
               "01_schemas/relational_etl/retail_orders.canonical.json",
               "sql_ddl", Hints(schema_id="retail_orders"),
               {f"{e}.{f}.min_length": _SQL_NO_MIN_LENGTH for e, f in
                (("suppliers", "supplier_name"), ("products", "product_name"), ("customers", "full_name"))}),
    SampleCase("01_schemas/event_pipeline/shipment_event.v1.schema.json",
               "01_schemas/event_pipeline/shipment_event.v1.canonical.json",
               "json_schema", Hints(schema_id="shipment_events", entity_name="shipment_events")),
    SampleCase("01_schemas/event_pipeline/shipment_event.v2.schema.json",
               "01_schemas/event_pipeline/shipment_event.v2.canonical.json",
               "json_schema", Hints(schema_id="shipment_events", entity_name="shipment_events")),
    SampleCase("01_schemas/api_contract/appointments.openapi.yaml",
               "01_schemas/api_contract/appointments.canonical.json",
               "openapi", Hints(schema_id="service_appointments_api"),
               {f"appointment_request.{f}.{k}": _OPENAPI_NO_TIME_RANGE
                for f in ("start_time", "end_time") for k in ("min", "max")}),
    SampleCase("01_schemas/web_form/event_registration.data_dictionary.csv",
               "01_schemas/web_form/event_registration.canonical.json",
               "csv_dictionary", Hints(schema_id="event_registration", entity_name="registrations")),
)


@dataclass(frozen=True)
class ConverterCheck:
    case: SampleCase
    result: ConversionResult
    report: CompareReport


def run_converter_samples(files: SampleFiles) -> list[ConverterCheck]:
    checks = []
    for case in SAMPLE_CASES:
        result = convert_text(files.read_text(case.source), case.format_id, case.hints, filename=case.name)
        reference = CanonicalSchema.from_json(files.read_text(case.reference))
        checks.append(ConverterCheck(case, result, compare_schemas(result.schema, reference)))
    return checks


# ---- stage 3: output engines ------------------------------------------------------------

RETAIL_ENTITIES = ("suppliers", "products", "customers", "loyalty_accounts", "orders", "order_items")
_P01 = "03_sample_packs/P01_retail_orders_valid/output/data"
_P02 = "03_sample_packs/P02_retail_orders_mixed_quality/output/data"
_NESTED = "04_format_examples/nested_shipment_events"
_PER_ENTITY_FORMATS = ("csv", "json", "jsonl", "xml", "parquet")

# The organisers' XLSX files record this creator and time; we use the same so the files inside the zip can match.
ORGANISER_XLSX_OPTIONS = {"creator": "SynthForge sample data", "created_at": dt.datetime(2026, 11, 25, 10, 0)}


@dataclass(frozen=True)
class EngineSample:
    name: str
    schema: str                          # canonical schema, relative to the sample package root
    data: dict[str, str]                 # entity -> JSON file whose rows are the input
    references: dict[str, str]           # our file (relative to the output folder) -> the organisers' file
    refused: tuple[str, ...] = ()        # what typed formats must refuse: "parquet/order_items", "sql_insert"


ENGINE_SAMPLES: tuple[EngineSample, ...] = (
    EngineSample(
        "P01 retail orders (valid)",
        "01_schemas/relational_etl/retail_orders.canonical.json",
        {e: f"{_P01}/json/{e}.json" for e in RETAIL_ENTITIES},
        {**{f"{fmt}/{e}.{fmt}": f"{_P01}/{fmt}/{e}.{fmt}" for fmt in _PER_ENTITY_FORMATS for e in RETAIL_ENTITIES},
         "sql_insert/retail_orders_inserts.sql": f"{_P01}/sql_insert/retail_orders_inserts.sql",
         "xlsx/retail_orders.xlsx": f"{_P01}/xlsx/retail_orders.xlsx"}),
    EngineSample(
        "Nested shipment events",
        "01_schemas/event_pipeline/shipment_event.v1.canonical.json",
        {"shipment_events": f"{_NESTED}/events.json"},
        {"csv/shipment_events.csv": f"{_NESTED}/events_flattened.csv",
         "json/shipment_events.json": f"{_NESTED}/events.json",
         "jsonl/shipment_events.jsonl": f"{_NESTED}/events.jsonl",
         "xml/shipment_events.xml": f"{_NESTED}/events.xml",
         "parquet/shipment_events.parquet": f"{_NESTED}/events.parquet",
         "xlsx/shipment_events.xlsx": f"{_NESTED}/events_flattened.xlsx"}),
    EngineSample(
        "P02 retail orders (bad data)",
        "01_schemas/relational_etl/retail_orders.canonical.json",
        {e: f"{_P02}/json/{e}.json" for e in ("customers", "order_items")},
        {f"{fmt}/{e}.{fmt}": f"{_P02}/{fmt}/{e}.{fmt}" for fmt in ("csv", "json") for e in ("customers", "order_items")},
        refused=("parquet/order_items", "sql_insert")),
)

GOOD_VERDICTS = ("identical", "same content", "same values", "refused as expected")


@dataclass(frozen=True)
class EngineCheck:
    sample: str
    format: str
    target: str          # our file, or what was refused ("parquet/order_items", "sql_insert")
    verdict: str         # identical | same content | same values | different | missing | refused as expected | ...
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.verdict in GOOD_VERDICTS


def run_engine_sample(files: SampleFiles, sample: EngineSample, out_dir: Path) -> tuple[EngineResult, list[EngineCheck]]:
    """Write every format from the sample's JSON rows into out_dir and check each file against the reference."""
    schema = CanonicalSchema.from_json(files.read_text(sample.schema))
    tables = {name: read_rows(files.read_text(path), schema.entity(name)) for name, path in sample.data.items()}
    result = write_formats(Dataset(schema, tables), "all", WriteOptions(out_dir, **ORGANISER_XLSX_OPTIONS))

    written = {f.path.relative_to(out_dir).as_posix(): f for f in result.files}
    checks = []
    for ours, theirs in sample.references.items():
        fmt = ours.split("/")[0]
        if ours not in written:
            checks.append(EngineCheck(sample.name, fmt, ours, "missing"))
            continue
        verdict = compare_files(fmt, written[ours].path.read_bytes(), files.read_bytes(theirs))
        checks.append(EngineCheck(sample.name, fmt, ours, verdict))

    refused = {s.format + (f"/{s.entity}" if s.entity else ""): s for s in result.skipped}
    for target in sample.refused:
        skipped = refused.pop(target, None)
        checks.append(EngineCheck(sample.name, target.split("/")[0], target,
                                  "refused as expected" if skipped else "not refused", skipped.reason if skipped else ""))
    for target, skipped in refused.items():
        checks.append(EngineCheck(sample.name, skipped.format, target, "refused unexpectedly", skipped.reason))
    return result, checks
