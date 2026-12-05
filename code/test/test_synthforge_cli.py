"""The command line: python -m synthforge formats / convert / compare / samples."""
import json

from synthforge.cli import main

DDL = "CREATE TABLE pets (pet_id INT NOT NULL PRIMARY KEY, kind VARCHAR(5) CHECK (kind IN ('CAT','DOG')));\n"


def test_formats_lists_every_converter(capsys):
    assert main(["formats"]) == 0
    out = capsys.readouterr().out
    for format_id in ("sql_ddl", "json_schema", "openapi", "csv_dictionary", "canonical_json"):
        assert format_id in out


def test_convert_writes_canonical_json_and_compare_matches_itself(tmp_path, capsys):
    source = tmp_path / "pets.sql"
    source.write_text(DDL)
    out = tmp_path / "pets.canonical.json"
    assert main(["convert", str(source), "-o", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["schema_id"] == "pets" and data["entities"][0]["primary_key"] == ["pet_id"]
    assert "read as sql_ddl" in capsys.readouterr().err
    assert main(["compare", str(out), str(out)]) == 0


def test_convert_reports_errors_without_a_traceback(tmp_path, capsys):
    source = tmp_path / "notes.txt"
    source.write_text("hello")
    assert main(["convert", str(source)]) == 1
    assert capsys.readouterr().err.startswith("error:")


def test_samples_command_scores_every_sample(samples, tmp_path, capsys):
    assert main(["samples", "--samples", str(samples.location), "--out", str(tmp_path)]) == 0
    assert "retail_orders.sql" in capsys.readouterr().out
    assert len(list(tmp_path.glob("*.canonical.json"))) == 5
