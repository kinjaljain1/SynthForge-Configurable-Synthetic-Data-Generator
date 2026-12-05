"""The command line: python -m synthforge formats / convert / export / compare / samples."""
import json

from synthforge.cli import main

DDL = "CREATE TABLE pets (pet_id INT NOT NULL PRIMARY KEY, kind VARCHAR(5) CHECK (kind IN ('CAT','DOG')));\n"


def test_formats_lists_converters_and_engines(capsys):
    assert main(["formats"]) == 0
    out = capsys.readouterr().out
    for name in ("sql_ddl", "json_schema", "openapi", "csv_dictionary", "canonical_json",
                 "csv", "json, jsonl", "xml", "xlsx", "parquet", "sql_insert"):
        assert name in out


def test_convert_writes_canonical_json_and_compare_matches_itself(tmp_path, capsys):
    source = tmp_path / "pets.sql"
    source.write_text(DDL)
    out = tmp_path / "pets.canonical.json"
    assert main(["convert", str(source), "-o", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["schema_id"] == "pets" and data["entities"][0]["primary_key"] == ["pet_id"]
    assert "read as sql_ddl" in capsys.readouterr().err
    assert main(["compare", str(out), str(out)]) == 0


def test_export_writes_every_format_from_json_rows(tmp_path, capsys):
    schema = tmp_path / "pets.sql"
    schema.write_text(DDL)                       # any schema format: it is converted first
    data = tmp_path / "pets.jsonl"
    data.write_text('{"pet_id": 1, "kind": "CAT"}\n{"pet_id": 2, "kind": "DOG"}\n')
    out = tmp_path / "out"
    assert main(["export", str(schema), str(data), "--out", str(out)]) == 0
    for path in ("csv/pets.csv", "json/pets.json", "jsonl/pets.jsonl", "xml/pets.xml", "parquet/pets.parquet",
                 "sql_insert/pets_inserts.sql", "xlsx/pets.xlsx"):
        assert (out / path).is_file(), path
    assert (out / "csv/pets.csv").read_text() == "pet_id,kind\n1,CAT\n2,DOG\n"
    assert "(2 rows)" in capsys.readouterr().out


def test_export_rejects_an_unknown_format(tmp_path, capsys):
    schema = tmp_path / "pets.sql"
    schema.write_text(DDL)
    data = tmp_path / "pets.json"
    data.write_text("[]")
    assert main(["export", str(schema), str(data), "--formats", "pdf", "--out", str(tmp_path)]) == 1
    assert "unknown output format 'pdf'" in capsys.readouterr().err


def test_convert_reports_errors_without_a_traceback(tmp_path, capsys):
    source = tmp_path / "notes.txt"
    source.write_text("hello")
    assert main(["convert", str(source)]) == 1
    assert capsys.readouterr().err.startswith("error:")


def test_samples_command_scores_both_stages(samples, tmp_path, capsys):
    assert main(["samples", "--samples", str(samples.location), "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "retail_orders.sql" in out and "refused as expected" in out
    assert len(list((tmp_path / "canonical").glob("*.canonical.json"))) == 5
    assert (tmp_path / "engines_1" / "csv" / "customers.csv").is_file()
