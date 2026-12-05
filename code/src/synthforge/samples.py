"""The organisers' sample schemas, read straight from their zip (never unpacked or changed).

Each sample folder gives one model in two formats: a native file (SQL, JSON Schema,
OpenAPI, CSV dictionary) and the organisers' canonical JSON of the same model. That
pair is our answer key: converting the native file must give the canonical file.

Known gaps are the few things a native format has no way to say. The organisers'
canonical file has them, the native file does not, so no converter can recover them.
"""
from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .converters import Hints

SAMPLE_ZIP = Path("docs") / "Data and FAQs" / "UC08_SynthForge_Sample_Data.zip"
ENV_VAR = "SYNTHFORGE_SAMPLES"          # optional: a sample zip or an unzipped folder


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

    def read_text(self, relative: str) -> str:
        if self._zip is not None:
            member = next((n for n in self._zip.namelist() if n == relative or n.endswith("/" + relative)), None)
            if member is None:
                raise FileNotFoundError(f"{relative} is not in {self.location}")
            return self._zip.read(member).decode("utf-8-sig")
        for candidate in (self.location / relative, self.location / "SynthForge_Sample_Data" / relative):
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8-sig")
        raise FileNotFoundError(f"{relative} is not under {self.location}")

    def __str__(self) -> str:
        return str(self.location)
