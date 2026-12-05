# Source code: `synthforge`

**Stage 1: schema converters.** We read a schema in any supported format and turn it
into one common format, the organisers' canonical JSON (`canonical_version` 1.0).
Everything after this stage (the generator and the output writers) reads only the
common format, never the original file.

```
retail_orders.sql  (SQL DDL)               ─┐
shipment_event.v1.schema.json  (JSON Schema)─┤
appointments.openapi.yaml  (OpenAPI)        ─┼─►  one converter per format  ─►  canonical JSON
event_registration.data_dictionary.csv      ─┤                                  (the common format)
*.canonical.json  (already common)          ─┘
```

## Layout

| Path | What it does |
| --- | --- |
| `synthforge/canonical/` | The common format as Pydantic models, plus consistency checks |
| `synthforge/converters/base.py` | What every converter looks like, and the steps all of them share |
| `synthforge/converters/registry.py` | The list of converters; picks the right one for a file |
| `synthforge/converters/sql_ddl.py`, `json_schema.py`, `openapi.py`, `csv_dictionary.py`, `canonical_json.py` | One module per input format |
| `synthforge/converters/common/` | Helpers the converters share: names, values, rules written as text, JSON Schema fields |
| `synthforge/compare.py` | Compares two canonical schemas (ours against the organisers') |
| `synthforge/samples.py` | Reads the organisers' sample files straight from their zip, without unpacking it |
| `synthforge/cli.py` | The command line |

Every converter does only the format-specific part: it returns the schema as a plain
dictionary. The shared steps then run the same way for every format: semantic hints,
tidy-ups, validation against the models, and a consistency check. Each converter also
writes **notes**: what it guessed (`inferred`), what the source could not say (`lost`).

## Run it

From the repo root:

```bash
pip install -r code/requirements.txt
export PYTHONPATH=code/src

python -m synthforge formats                                   # what we can read
python -m synthforge convert my_schema.sql -o my_schema.canonical.json
python -m synthforge samples --out build/canonical             # all organiser samples, scored
```

## How close we get to the organisers' canonical files

| Native schema | Format | Match | Conflicts | Gaps the format can't express |
| --- | --- | --- | --- | --- |
| retail_orders.sql | SQL DDL | 98.2% | 0 | 3 × "not empty" (min_length 1) |
| shipment_event.v1.schema.json | JSON Schema | 100% | 0 | none |
| shipment_event.v2.schema.json | JSON Schema | 100% | 0 | none |
| appointments.openapi.yaml | OpenAPI | 94.2% | 0 | 4 × date-time min/max |
| event_registration.data_dictionary.csv | CSV dictionary | 100% | 0 | none |

## Add a new input format

1. Create `synthforge/converters/<format>.py` with a class that extends `Converter`,
   sets `format_id`, `label` and `extensions`, and writes `build()`.
2. Mark the class with `@register`.
3. Add the module to the import line in `synthforge/converters/__init__.py`.
