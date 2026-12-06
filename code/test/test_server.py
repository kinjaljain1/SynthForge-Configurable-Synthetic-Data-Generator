"""The web backend: requests shaped exactly like the web app builds them (docs/API.md), run
through the real pipeline. A job must finish, its ledger must match the validator, and the
results must have the shape the web app reads (summary, quality_report.sections, artifacts)."""
import csv
import hashlib
import io
import json
import zipfile

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from synthforge.server import create_app, translate  # noqa: E402
from synthforge.server.adapter import RequestError  # noqa: E402

RETAIL_SQL = "01_schemas/relational_etl/retail_orders.sql"


def _browser_retail() -> dict:
    """The web app's own Retail Orders sample, as SF.exportCanonical() sends it."""
    f = lambda name, type_, **o: {"name": name, "type": type_, "required": o.get("required", True), "pk": o.get("pk", False),
                                  "unique": o.get("unique", False), "min": o.get("min"), "max": o.get("max"),
                                  "minLength": None, "maxLength": o.get("maxLength"), "pattern": o.get("pattern"),
                                  "enum": o.get("enum", []), "semantic": "generic"}
    return {
        "canonical_version": "1.0", "name": "Retail Orders", "source_format": "sample",
        "entities": [
            {"name": "customers", "fields": [f("customer_id", "integer", pk=True, unique=True), f("full_name", "string", maxLength=80),
                                             f("email", "string", unique=True, maxLength=120, pattern="^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$"),
                                             f("age", "integer", min=18, max=90),
                                             f("account_type", "enum", enum=["STANDARD", "PREMIUM", "BUSINESS"]),
                                             f("city", "string", required=False, maxLength=60), f("created_at", "datetime")]},
            {"name": "orders", "fields": [f("order_id", "integer", pk=True, unique=True), f("customer_id", "integer"),
                                          f("order_date", "datetime"),
                                          f("status", "enum", enum=["PLACED", "SHIPPED", "DELIVERED", "CANCELLED", "RETURNED"]),
                                          f("delivered_at", "datetime", required=False), f("total_amount", "decimal", min=0)]},
            {"name": "order_items", "fields": [f("item_id", "integer", pk=True, unique=True), f("order_id", "integer"),
                                               f("sku", "string", pattern="^SKU-\\d{5}$"), f("quantity", "integer", min=1, max=10),
                                               f("unit_price", "decimal", min=1, max=2500), f("line_total", "decimal", min=0)]},
        ],
        "relationships": [
            {"parent": "customers", "parentField": "customer_id", "child": "orders", "childField": "customer_id", "cardinality": "1:N"},
            {"parent": "orders", "parentField": "order_id", "child": "order_items", "childField": "order_id", "cardinality": "1:N"},
        ],
        "rules": [
            {"type": "derived", "entity": "order_items", "target": "line_total", "expression": "quantity * unit_price"},
            {"type": "aggregate", "entity": "orders", "target": "total_amount", "expression": "SUM(order_items.line_total)"},
            {"type": "condition", "entity": "orders", "when": {"field": "status", "op": "=", "value": "DELIVERED"},
             "then": {"field": "delivered_at", "op": "not_null", "value": ""}},
            {"type": "cross_field", "entity": "orders", "left": "delivered_at", "op": ">=", "right": "order_date"},
        ],
    }


def _rule(rid, defect, entity, field="*", count=2, cls="invalid", **params):
    return {"config_rule_id": rid, "defect_id": defect, "case_class": cls, "enabled": True,
            "target": {"entity": entity, "field": field}, "targeting": {"mode": "count", "value": count, "resolved_count": count},
            "selection": {"strategy": "random", "condition": None}, "params": params}


def _request(schema: dict, rules: list, profile="mixed", source="sample", files=(), fmt="sample", volumes=None) -> dict:
    volumes = volumes or [{"entity": "customers", "volume_mode": "fixed", "count": 40, "resolved_count": 40},
                          {"entity": "orders", "volume_mode": "ratio", "parent_entity": "customers", "records_per_parent": 2, "resolved_count": 80},
                          {"entity": "order_items", "volume_mode": "ratio", "parent_entity": "orders", "records_per_parent": 2, "resolved_count": 160}]
    return {
        "request_id": "req_test", "submitted_at": "2026-12-06T10:15:00.000Z", "client": {"app": "synthforge-web", "version": "1.0"},
        "project": {"id": "prj_1", "name": "Retail Order ETL Testing", "description": "", "use_case": "relational_etl"},
        "schema": {"source": source, "source_format": fmt, "source_files": list(files), "canonical": schema},
        "generation_config": {"config_version": "1.0", "random_seed": 20261206, "locale": "en-US",
                              "date_range": {"start": "2026-01-01", "end": "2026-11-30"}, "seasonality": "none",
                              "output_formats": ["csv", "json", "jsonl"], "entities": volumes,
                              "distributions": [{"entity": "orders", "field": "status", "distribution": "weighted",
                                                 "params": {"weights": {"PLACED": 20, "SHIPPED": 20, "DELIVERED": 50, "CANCELLED": 10}}},
                                                {"entity": "customers", "field": "age", "distribution": "normal",
                                                 "params": {"mean": 40, "std": 10, "min": 18, "max": 90}}]},
        "profile": {"profile_version": "1.0", "pack_id": "PK-TEST0001", "profile": profile, "profile_name": "Mixed Quality",
                    "random_seed": 20261206, "quality_mix": {"valid_pct": 85, "invalid_pct": 10, "anomalous_pct": 5}, "rules": rules},
    }


@pytest.fixture
def client():
    return TestClient(create_app(wait=True))


def _run(client, body) -> dict:
    r = client.post("/api/v1/generation-jobs", json=body)
    assert r.status_code in (200, 202), r.text
    job = client.get(f"/api/v1/generation-jobs/{r.json()['job_id']}").json()
    assert job["status"] == "completed", job.get("error")
    return job


def test_browser_schema_with_defects_runs_end_to_end(client):
    rules = [_rule("def_1", "null_values", "customers", "full_name"), _rule("def_2", "out_of_range", "order_items", "quantity", direction="above"),
             _rule("def_3", "duplicate_pk", "customers"), _rule("def_4", "broken_fk", "orders", "customer_id"),
             _rule("def_5", "value_outlier", "order_items", "unit_price", cls="anomalous"),
             _rule("def_6", "inconsistent_totals", "orders", "total_amount"),
             _rule("def_7", "volume_spike", "orders", cls="anomalous")]
    job = _run(client, _request(_browser_retail(), rules))
    s = job["summary"]
    assert s["records_generated"] >= 280 and s["schema_validation_status"] == "passed" and s["status"] == "PASS"
    sections = {x["key"]: x for x in job["quality_report"]["sections"]}
    assert sections["schema"]["status"] == sections["reconciliation"]["status"] == "pass"
    assert "def_7" in sections["notes"]["detail"]                      # a pipeline defect is reported, not dropped
    names = {a["name"] for a in job["artifacts"]}
    assert {"anomaly_ledger.csv", "quality_report.json", "manifest.json", "canonical_schema.json"} <= names
    ledger_id = next(a["artifact_id"] for a in job["artifacts"] if a["name"] == "anomaly_ledger.csv")
    ledger = list(csv.DictReader(io.StringIO(client.get(f"/api/v1/generation-jobs/{job['job_id']}/artifacts/{ledger_id}").text)))
    assert {r["pack_id"] for r in ledger} == {"PK-TEST0001"}
    assert {r["config_rule_id"] for r in ledger} == {"def_1", "def_2", "def_3", "def_4", "def_5", "def_6"}
    bundle = zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/generation-jobs/{job['job_id']}/bundle").content))
    assert "anomaly_ledger.csv" in bundle.namelist()


def test_uploaded_sql_is_converted_by_our_stage_1(client, samples):
    sql = samples.read_text(RETAIL_SQL)
    rules = [_rule("d1", "invalid_enum", "orders", "status", token="ON_HOLD"), _rule("d2", "illegal_chars", "customers", "email", chars="<>")]
    volumes = [{"entity": e, "volume_mode": "fixed", "count": n, "resolved_count": n}
               for e, n in (("suppliers", 5), ("products", 20), ("customers", 30), ("loyalty_accounts", 10), ("orders", 60))]
    volumes.append({"entity": "order_items", "volume_mode": "ratio", "parent_entity": "orders", "records_per_parent": 2, "resolved_count": 120})
    body = _request({"canonical_version": "1.0", "name": "retail", "entities": [{"name": "x", "fields": []}]}, rules, source="import",
                    fmt="sql", files=[{"role": "schema", "filename": "retail_orders.sql", "content": sql}], volumes=volumes)
    body["generation_config"]["distributions"] = []
    job = _run(client, body)
    sections = {x["key"]: x for x in job["quality_report"]["sections"]}
    assert "converted from retail_orders.sql" in sections["schema_source"]["detail"]
    assert sections["reconciliation"]["status"] == "pass"


def test_every_web_profile_runs(client):
    for profile in ("all_valid", "boundary", "negative", "mixed", "sparse", "anomaly", "high_volume", "schema_drift", "custom"):
        rules = [] if profile == "all_valid" else [_rule("b1", "boundary_values", "customers", "age", cls="boundary", edge="max"),
                                                   _rule("n1", "missing_fields", "customers", "full_name")]
        job = _run(client, _request(_browser_retail(), rules, profile=profile))
        assert job["summary"]["status"] == "PASS", (profile, job["quality_report"])


def test_bad_requests_get_a_clear_422(client):
    r = client.post("/api/v1/generation-jobs", json={"schema": {}})
    assert r.status_code == 422 and r.json()["message"]
    assert client.get("/api/v1/generation-jobs/job_nope").status_code == 404
    with pytest.raises(RequestError):
        translate({"schema": {"source": "sample"}, "generation_config": {}, "profile": {}})


def test_the_health_routes_answer(client):
    for path in ("/health", "/api/v1/health"):
        r = client.get(path)
        assert r.status_code == 200 and r.json()["status"] == "ok", path


def _template_marker() -> str:
    """A line only the wizard's own template has (its API base meta tag), read from the template itself."""
    from synthforge.server.app import find_frontend
    web = find_frontend()
    assert web is not None, "code/frontend was not found"
    template = (web / "src" / "index.template.html").read_text(encoding="utf-8")
    marker = '<meta name="synthforge-api-base"'
    assert marker in template
    return marker


@pytest.mark.parametrize("path", ["/", "/wizard"])
def test_the_wizard_is_the_main_page(client, path):
    r = client.get(path)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    page = r.text
    assert _template_marker() in page and "SF.boot();" in page
    assert "/*__CSS__*/" not in page and "/*__JS__*/" not in page        # styles and scripts were inlined
    from synthforge.server.app import find_frontend
    src = find_frontend() / "src"
    first_js = sorted((src / "js").glob("*.js"))[0].read_text(encoding="utf-8").strip().splitlines()[0]
    assert first_js in page
    assert (src / "styles.css").read_text(encoding="utf-8").strip().splitlines()[0] in page
    assert "<title>SynthForge · Upload and generate</title>" not in page   # not the old upload page


def test_the_upload_page_moved_to_upload(client):
    r = client.get("/upload")
    assert r.status_code == 200
    assert "1. Generation config" in r.text and "/api/v1/runs" in r.text and 'href="/"' in r.text


def test_a_missing_wizard_gets_a_clear_page_not_an_error(tmp_path, monkeypatch):
    """With no web app found, / and /wizard explain it (and point to /upload); the API still runs."""
    monkeypatch.setenv("SYNTHFORGE_FRONTEND", str(tmp_path / "nowhere"))
    bare = TestClient(create_app(wait=True))
    for path in ("/", "/wizard"):
        r = bare.get(path)
        assert r.status_code == 503 and "web app was not found" in r.text and 'href="/upload"' in r.text
    assert bare.get("/health").status_code == 200 and bare.get("/upload").status_code == 200


def test_the_wizard_is_found_from_any_folder(tmp_path, monkeypatch):
    """The lookup walks up from the server code, so the current folder does not matter."""
    from synthforge.server.app import find_frontend
    monkeypatch.delenv("SYNTHFORGE_FRONTEND", raising=False)
    monkeypatch.chdir(tmp_path)
    web = find_frontend()
    assert web is not None and (web / "src" / "index.template.html").is_file()
    fake = tmp_path / "elsewhere"
    (fake / "src").mkdir(parents=True)
    (fake / "src" / "index.template.html").write_text("<p>a fictional web app</p>", encoding="utf-8")
    monkeypatch.setenv("SYNTHFORGE_FRONTEND", str(fake))
    assert find_frontend() == fake.resolve()


# ---- upload and generate (the main page) -------------------------------------------------------

PACKS = {"P01": "P01_retail_orders_valid", "P02": "P02_retail_orders_mixed_quality",
         "P04": "P04_appointments_api_negative", "P05": "P05_event_registration_boundary"}


def _profile(samples, pack):
    """The profile file the pack's config names, as an upload for the profile slot."""
    path = json.loads(samples.read_bytes(f"03_sample_packs/{pack}/input/generation_config.json"))["profile_file"]
    return ("profile", (path.rsplit("/", 1)[-1], samples.read_bytes(path), "application/json"))


def _upload(samples, pack, extra_schemas=(), schema_name=None, profile=True):
    """config, schema, any extra schemas, then (last) the profile the config names."""
    config = samples.read_bytes(f"03_sample_packs/{pack}/input/generation_config.json")
    path = json.loads(config)["schema"]["path"]
    files = [("config", ("generation_config.json", config, "application/json")),
             ("schemas", (schema_name or path.rsplit("/", 1)[-1], samples.read_bytes(path), "application/octet-stream"))]
    files += [("schemas", (name, data, "application/octet-stream")) for name, data in extra_schemas]
    return files + ([_profile(samples, pack)] if profile else [])


@pytest.mark.parametrize("pack", PACKS)
def test_upload_config_and_schema_and_download_the_zip(client, samples, pack):
    r = client.post("/api/v1/runs", files=_upload(samples, PACKS[pack]))
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "PASS", run
    assert any("nothing else" in s for s in run["steps"])
    names = zipfile.ZipFile(io.BytesIO(client.get(run["download"]).content)).namelist()
    assert {"output/anomaly_ledger.csv", "output/quality_report.json", "output/manifest.json",
            "input/generation_config.json"} <= set(names)


@pytest.mark.parametrize("pack", PACKS)
def test_the_manifest_records_the_hash_of_the_uploaded_schema(client, samples, pack):
    files = _upload(samples, PACKS[pack])
    name, data = files[1][1][0], files[1][1][1]
    run = client.post("/api/v1/runs", files=files).json()
    bundle = zipfile.ZipFile(io.BytesIO(client.get(run["download"]).content))
    schema = json.loads(bundle.read("output/manifest.json"))["schema"]
    assert schema["sha256"] == hashlib.sha256(data).hexdigest(), schema
    assert schema["file"].endswith(name), schema


def test_canonical_json_is_used_as_it_is_and_nothing_else_is_converted(client, samples):
    sql = ("retail_orders.sql", samples.read_bytes(RETAIL_SQL))
    r = client.post("/api/v1/runs", files=_upload(samples, PACKS["P02"], extra_schemas=[sql]), data={"formats": "csv"})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["steps"][0].startswith("schema retail_orders.canonical.json read as canonical_json")
    assert "also uploaded: retail_orders.sql" in run["steps"][0]
    assert "retail_orders.sql not converted: the canonical JSON uploaded is enough" in run["notes"]
    assert all(f["path"].startswith(("data/csv/", "anomaly", "quality", "manifest")) for f in run["files"])


def test_file_names_do_not_matter(client, samples):
    r = client.post("/api/v1/runs", files=_upload(samples, PACKS["P05"], schema_name="my_schema.json"))
    assert r.status_code == 200 and r.json()["status"] == "PASS", r.text
    sql = ("whatever.txt", samples.read_bytes(RETAIL_SQL))                     # SQL found by its content
    files = _upload(samples, PACKS["P02"])[:1] + [("schemas", sql + ("text/plain",)), _profile(samples, PACKS["P02"])]
    r = client.post("/api/v1/runs", files=files, data={"formats": "csv"})
    assert r.status_code == 200 and r.json()["status"] == "PASS", r.text
    assert r.json()["steps"][0].startswith("schema whatever.txt read as sql_ddl, converted to canonical JSON")


@pytest.mark.parametrize("names", [
    ["event_registration.data_dictionary.csv", "event_registration.template.csv"],
    ["event_registration.data_dictionary.csv"],
])
def test_a_schema_in_another_format_is_converted_to_canonical(client, samples, names):
    """P05 from its CSV data dictionary: stage 1 converts it, and the canonical JSON comes back in
    the zip. A CSV of sample rows, which stage 1 can't read as a schema, is passed over with a note."""
    config = samples.read_bytes(f"03_sample_packs/{PACKS['P05']}/input/generation_config.json")
    files = [("config", ("generation_config.json", config, "application/json"))]
    files += [("schemas", (n, samples.read_bytes(f"01_schemas/web_form/{n}"), "text/csv")) for n in names]
    files += [_profile(samples, PACKS["P05"])]
    r = client.post("/api/v1/runs", files=files)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "PASS", run
    assert run["steps"][0].startswith("schema event_registration.data_dictionary.csv read as csv_dictionary, "
                                      "converted to canonical JSON as event_registration.data_dictionary.canonical.json")
    assert any(n.startswith("event_registration.template.csv not used") for n in run["notes"]) == (len(names) == 2)
    z = zipfile.ZipFile(io.BytesIO(client.get(run["download"]).content))
    canonical = json.loads(z.read("input/event_registration.data_dictionary.canonical.json"))
    assert [e["name"] for e in canonical["entities"]] == ["registrations"]


@pytest.mark.parametrize("v1", ["shipment_event.v1.schema.json", "shipment_event.v1.canonical.json"])
def test_a_drift_target_in_another_format_is_converted_too(client, samples, v1):
    """P03 drifts from version 1 to 2: the later version uploaded is the drift's target, whatever its format."""
    config = samples.read_bytes(f"03_sample_packs/P03_shipment_events_pipeline/input/generation_config.json")
    files = [("config", ("generation_config.json", config, "application/json"))]
    files += [("schemas", (n, samples.read_bytes(f"01_schemas/event_pipeline/{n}"), "application/json"))
              for n in ("shipment_event.v2.schema.json", v1)]                    # order does not matter
    files += [_profile(samples, "P03_shipment_events_pipeline")]
    r = client.post("/api/v1/runs", files=files)
    assert r.status_code == 200 and r.json()["status"] == "PASS", r.text
    assert r.json()["steps"][0].startswith(f"schema {v1} read as")
    assert any(n.startswith("schema drift to ") and "shipment_event.v2.schema.json" in n for n in r.json()["notes"])
    r = client.post("/api/v1/runs", files=files[:1] + files[2:])                    # no later version
    assert r.status_code == 422 and "schema drift needs 1 later version" in r.json()["message"]


def test_upload_problems_are_explained(client, samples):
    files = _upload(samples, PACKS["P02"])
    r = client.post("/api/v1/runs", files=files[:1])                                  # no schema
    assert r.status_code == 422 and "schema" in r.json()["message"]
    r = client.post("/api/v1/runs", files=files[1:])                                  # no config
    assert r.status_code == 422 and "generation config" in r.json()["message"]
    r = client.post("/api/v1/runs", files=[("config", files[1][1]), ("schemas", files[1][1])])    # schema as config
    assert r.status_code == 422 and "does not look like a generation config" in r.json()["message"]
    other = samples.read_bytes("01_schemas/web_form/event_registration.canonical.json")
    r = client.post("/api/v1/runs", files=files[:1] + [("schemas", ("x.json", other, "application/json"))])
    assert r.status_code == 422 and "none of the uploaded schemas has the entities" in r.json()["message"]
    page = client.get("/upload").text
    assert "1. Generation config" in page and "2. Schema files" in page and "3. Profile" in page


def test_a_valid_data_only_config_runs_without_any_profile(client, samples):
    """P01 asks for no defects or anomalies: no profile is used (there is no default one), and a
    profile uploaded with it is ignored and not kept with the run."""
    r = client.post("/api/v1/runs", files=_upload(samples, PACKS["P01"], profile=False))
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "PASS", run
    assert "profile none: 0 ledger entries from 0 rules" in run["steps"]
    z = zipfile.ZipFile(io.BytesIO(client.get(run["download"]).content))
    assert json.loads(z.read("output/manifest.json"))["profile"] == "none"

    r = client.post("/api/v1/runs", files=_upload(samples, PACKS["P01"]))
    assert r.status_code == 200, r.text
    run = r.json()
    assert "profile none: 0 ledger entries from 0 rules" in run["steps"]
    assert any(n.startswith("valid.json not used: the config asks for no defects or anomalies") for n in run["notes"])
    names = zipfile.ZipFile(io.BytesIO(client.get(run["download"]).content)).namelist()
    assert "input/valid.json" not in names


@pytest.mark.parametrize("pack", ["P02", "P04", "P05"])
def test_a_config_that_asks_for_defects_needs_a_profile(client, samples, pack):
    r = client.post("/api/v1/runs", files=_upload(samples, PACKS[pack], profile=False))
    assert r.status_code == 422, r.text
    message = r.json()["message"]
    assert "asks for defects or anomalies" in message and "upload a profile JSON in the profile slot" in message
    assert _profile(samples, PACKS[pack])[1][0] in message                     # names the profile the config names


def test_the_uploaded_profile_is_the_one_used(client, samples):
    r = client.post("/api/v1/runs", files=_upload(samples, PACKS["P04"]))
    assert r.status_code == 200 and r.json()["status"] == "PASS", r.text
    run = r.json()
    assert "profile negative from negative.json" in run["notes"]
    names = zipfile.ZipFile(io.BytesIO(client.get(run["download"]).content)).namelist()
    assert "input/negative.json" in names

    files = _upload(samples, PACKS["P04"], profile=False)
    files.append(("profile", ("boundary.json", samples.read_bytes("02_generation_config/profiles/boundary.json"),
                              "application/json")))
    r = client.post("/api/v1/runs", files=files)
    assert r.status_code == 200, r.text
    assert any("names profile negative, but the uploaded profile is boundary" in n for n in r.json()["notes"])

    for bad in (b"not json", b"[1, 2]", b'{"suggested_defects": [1]}'):
        files[-1] = ("profile", ("p.json", bad, "application/json"))
        r = client.post("/api/v1/runs", files=files)
        assert r.status_code == 422 and "p.json is not a" in r.json()["message"], (bad, r.text)


# What an uploaded profile must not be, and the reason the server gives (fictional documents).
WRONG_PROFILES = [
    (b"{oops", "not valid JSON"),
    (b'{"profile_id": "x"}', "no quality_mix object"),
    (b'{"quality_mix": {"bad_pct": 5}}', "no profile_id"),
    (b'{"profile_id": "x", "quality_mix": {"note": 1}}', "none of bad_pct, anomaly_pct, boundary_valid_pct"),
    (b'{"profile_id": "x", "quality_mix": {"bad_pct": "<0-100>"}}', 'quality_mix.bad_pct must be a number from 0 to 100, not "<0-100>"'),
    (b'{"profile_id": "x", "quality_mix": {"bad_pct": 140}}', "quality_mix.bad_pct must be a number from 0 to 100, not 140"),
    (b'{"profile_id": "x", "quality_mix": {"bad_pct": 5}, "suggested_defects": [{"defect_id": "MADE_UP"}]}',
     "suggested_defects[0] names an unknown defect MADE_UP"),
    (b'{"seed": 1, "volume": {"a": 1}, "schema": {"path": "a.sql"}}', "looks like a generation config"),
]


@pytest.mark.parametrize("document,reason", WRONG_PROFILES)
def test_a_wrong_profile_is_refused_with_the_reason(client, samples, document, reason):
    files = _upload(samples, PACKS["P02"], profile=False) + [("profile", ("wrong.json", document, "application/json"))]
    r = client.post("/api/v1/runs", files=files)
    assert r.status_code == 422, r.text
    assert "wrong.json is not a" in r.json()["message"] and reason in r.json()["message"], r.text


def test_a_wrong_profile_is_refused_even_when_no_profile_is_needed(client, samples):
    files = _upload(samples, PACKS["P01"], profile=False) + [("profile", ("wrong.json", b'{"profile_id": "x"}', "application/json"))]
    r = client.post("/api/v1/runs", files=files)
    assert r.status_code == 422 and "no quality_mix object" in r.json()["message"], r.text


def test_the_organisers_profiles_are_accepted_and_their_template_is_not(samples):
    from synthforge.profiles import profile_problems
    folder = "02_generation_config/profiles/"
    for name in ("anomaly_rich", "boundary", "high_volume", "mixed_quality", "negative", "schema_drift", "sparse", "valid"):
        assert profile_problems(json.loads(samples.read_bytes(f"{folder}{name}.json"))) == [], name
    assert profile_problems(json.loads(samples.read_bytes(f"{folder}custom.json")))      # an unfilled template


def test_a_missing_profile_is_explained_for_the_p02_config(client, samples):
    r = client.post("/api/v1/runs", files=_upload(samples, PACKS["P02"], profile=False))
    assert r.status_code == 422, r.text
    message = r.json()["message"]
    assert "asks for defects or anomalies" in message and "needs a profile" in message and "mixed_quality.json" in message


def test_what_counts_as_asking_for_defects_or_anomalies():
    from synthforge.server.uploads import anomaly_requests
    assert anomaly_requests({}) == []
    assert anomaly_requests({"defects": [], "boundary_cases": [], "quality_mix": {"note": "x"}}) == []
    assert anomaly_requests({"quality_mix": {"dataset": {"bad_pct": 0, "anomaly_pct": 0.0}}}) == []
    assert anomaly_requests({"quality_mix": {"dataset": {"bad_pct": True}}}) == []       # not a number
    assert anomaly_requests({"defects": [{"defect_id": "NULL_VALUE"}]}) == ["defects (1)"]
    assert anomaly_requests({"boundary_cases": [{}, {}]}) == ["boundary_cases (2)"]
    assert anomaly_requests({"quality_mix": {"entities": {"orders": {"anomaly_pct": 2}}}}) == \
        ["quality_mix.entities.orders.anomaly_pct 2"]


ALL_FORMATS = ["csv", "json", "jsonl", "xml", "xlsx", "parquet", "sql_insert"]   # the wizard's "Select all"


def test_the_wizard_can_ask_for_every_output_format(client):
    body = _request(_browser_retail(), [])
    body["generation_config"]["output_formats"] = ALL_FORMATS
    job = _run(client, body)
    names = {a["name"] for a in job["artifacts"]}
    assert {"dataset_csv.zip", "dataset_json.zip", "dataset_jsonl.zip", "dataset_xml.zip", "dataset_parquet.zip",
            "retail_orders.xlsx", "retail_orders_inserts.sql"} <= names, names


def test_an_upload_can_ask_for_every_output_format(client, samples):
    r = client.post("/api/v1/runs", files=_upload(samples, PACKS["P05"]), data={"formats": ",".join(ALL_FORMATS)})
    assert r.status_code == 200 and r.json()["status"] == "PASS", r.text
    written = {f["path"].split("/")[1] for f in r.json()["files"] if f["path"].startswith("data/")}
    assert written == set(ALL_FORMATS), written
