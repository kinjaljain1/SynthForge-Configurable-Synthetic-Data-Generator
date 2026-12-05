# Source code: `synthforge`

SynthForge works in three stages. Each stage only talks to the next through a common format:

```
schema file: SQL, JSON Schema, OpenAPI, CSV dictionary or canonical JSON
   │   STAGE 1  converters, one per schema format
   ▼
canonical schema (the common format)
   │   STAGE 2  generator (next step)
   ▼
dataset: the rows, made once
   │   STAGE 3  output engines, one per data format
   ▼
CSV · JSON · JSON Lines · XML · XLSX · Parquet · SQL INSERT
```

Stages 1 and 3 are built. Until the generator exists, the engines take rows from existing
JSON files (the organisers' sample packs), which is also how we test them.

## Layout

| Path | What it does |
| --- | --- |
| `synthforge/canonical/` | The common schema format as Pydantic models, plus consistency checks |
| `synthforge/converters/` | **Stage 1.** One module per schema format, all producing the common format |
| `synthforge/dataset/` | The rows: `Dataset` (schema + rows per entity), how each type is held, readers for JSON data |
| `synthforge/engines/` | **Stage 3.** One output engine per format family, all writing the same `Dataset` |
| `synthforge/compare.py` | Compares two canonical schemas (ours against the organisers') |
| `synthforge/output_check.py` | Compares a file we wrote with a reference file |
| `synthforge/samples.py` | The organisers' samples as answer keys, read straight from their zip |
| `synthforge/cli.py` | The command line |

Inside `converters/` and `engines/` the shape is the same: `base.py` says what every
converter or engine looks like, `registry.py` picks one by format, each format has its
own module, and `common/` holds the helpers they share.

## Stage 3: the output engines

| Engine | Formats | How the data is written |
| --- | --- | --- |
| `json_engine.py` | `json`, `jsonl` | Objects stay objects, arrays stay lists, decimals are numbers (12.5), a missing field is absent |
| `csv_engine.py` | `csv` | Nested objects as dotted columns (`location.city`), arrays joined with `\|`, decimals at fixed scale (12.50), null is an empty cell |
| `xml_engine.py` | `xml` | One `<record>` per row, null is `nil="true"`, arrays use `<item>`, a missing field has no element |
| `xlsx_engine.py` | `xlsx` | One sheet per entity, same columns as CSV, valid dates as real Excel dates |
| `parquet_engine.py` | `parquet` | Typed columns (int64, decimal128, date32, timestamp UTC, struct, list) |
| `sql_engine.py` | `sql_insert` | One file, parent tables first so it loads with foreign keys on |

Every engine writes the same rows, so all formats agree. A deliberately broken value (for
example `quantity = "3.5"`) is written as it is in the text formats. Parquet and SQL have
typed columns that can't hold it, so they refuse that entity (or file) and say which value
stopped them. The organisers' bad-data pack P02 does the same.

Big data streams: rows can come from a function instead of a list, and `--rows-per-file`
splits each entity into `part-00000`, `part-00001`, ... files. One million rows takes about
7 seconds per format with flat memory use.

## Run it

From the repo root:

```bash
pip install -r code/requirements.txt
export PYTHONPATH=code/src

python -m synthforge formats                                   # what we read and write
python -m synthforge convert my_schema.sql -o my_schema.canonical.json
python -m synthforge export my_schema.canonical.json my_rows/ --formats csv,parquet --out output/data
python -m synthforge samples                                   # every organiser answer key, scored
```

## How close we get to the organisers' files

**Stage 1**, native schema to canonical JSON:

| Native schema | Format | Match | Conflicts | Gaps the format can't express |
| --- | --- | --- | --- | --- |
| retail_orders.sql | SQL DDL | 98.2% | 0 | 3 × "not empty" (min_length 1) |
| shipment_event.v1.schema.json | JSON Schema | 100% | 0 | none |
| shipment_event.v2.schema.json | JSON Schema | 100% | 0 | none |
| appointments.openapi.yaml | OpenAPI | 94.2% | 0 | 4 × date-time min/max |
| event_registration.data_dictionary.csv | CSV dictionary | 100% | 0 | none |

**Stage 3**, the organisers' rows written in every format and compared file by file:

| Sample | Result |
| --- | --- |
| P01 retail orders (6 tables) | CSV, JSON, JSON Lines, XML, Parquet, SQL INSERT: all 31 files byte-for-byte identical. XLSX: every file inside the zip identical (the compressed zip bytes depend on the machine's zlib) |
| Nested shipment events | CSV, JSON, JSON Lines, XML, Parquet identical; XLSX same content |
| P02 (bad data) | CSV and JSON identical, broken values included; Parquet and SQL refuse the broken `quantity`, as in the organisers' pack |

Byte-for-byte Parquet needs pyarrow 26.0.1 (Python 3.11+), the version the organisers
used. On Python 3.10 the tables are compared by value instead.

## Add a format

- **Schema format:** create `synthforge/converters/<format>.py` with a `Converter` subclass marked
  `@register` that writes `build()`, and add it to the import line in `converters/__init__.py`.
- **Output format:** create `synthforge/engines/<format>_engine.py` with an `OutputEngine` subclass
  marked `@register` that writes `write()`, and add it to the import line in `engines/__init__.py`.
