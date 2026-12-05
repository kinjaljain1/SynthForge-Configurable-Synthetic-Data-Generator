"""API mode (P04): request and response payloads, a batch call and response-contract cases.

P04 has fixed counts (every rule a count, every group a fixed number of valid cases), so our
run must equal the organisers' expected_results.json check for check. The responses come from
the validator and the answer sheet from the ledger; they must agree case by case."""
import csv
import json
from collections import Counter

import pytest
from synthforge.api import plan_cases
from synthforge.canonical import CanonicalSchema
from synthforge.generator import ConfigError, GenerationConfig
from synthforge.mutation import PlanError
from synthforge.pipeline import make, run

P04 = "03_sample_packs/P04_appointments_api_negative/"
API_FILES = ("requests.jsonl", "responses.jsonl", "batch_request.json", "batch_response.json",
             "response_contract_cases.jsonl", "expected_validation_outcomes.csv")


def _load(samples, seed=None, **changes):
    raw = json.loads(samples.read_text(P04 + "input/generation_config.json"))
    if seed is not None:
        raw["seed"] = seed
    raw.update(changes)
    config = GenerationConfig.from_dict(raw)
    return CanonicalSchema.from_json(samples.read_text(config.schema_path)), config


@pytest.fixture(scope="module")
def p04(samples, tmp_path_factory):
    schema, config = _load(samples)
    out = tmp_path_factory.mktemp("p04")
    return run(schema, config, out), out


def _jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_cases_come_from_the_api_block(samples):
    schema, config = _load(samples)
    cases = plan_cases(schema, config)
    assert (cases.singles, cases.batch_items, cases.responses) == (20, 8, 4)
    assert (cases.request_entity, cases.response_entity) == ("appointment_request", "appointment_created")
    assert [cases.case_id("appointment_request", p) for p in (1, 20, 21, 28)] == \
        ["API-001", "API-020", "BATCH-01#0", "BATCH-01#7"]
    assert cases.case_id("appointment_created", 4) == "RSP-004"


def test_p04_equals_the_organisers_expected_results(samples, p04):
    result, _ = p04
    expected = json.loads(samples.read_text(P04 + "expected_results.json"))
    assert result.final_validation.records == expected["record_counts"]
    bad_rows = Counter(e.entity for e in result.mutation.ledger if e.case_class == "bad")
    assert {m["entity"]: m["generated_bad_rows"] for m in expected["quality_mix"]} == dict(bad_rows)
    found = Counter((f.entity, f.check) for f in result.final_validation.findings)
    assert {(e["entity"], e["check"]): e["count"] for e in expected["expected_failures_by_check"]} == dict(found)
    rules = Counter(f.check[5:] for f in result.final_validation.findings if f.check.startswith("rule:"))
    assert expected["expected_rule_violations"] == dict(rules)
    allocation = {a.rule_id: (a.requested, a.applied) for a in result.mutation.allocation}
    assert {d["id"]: (d["requested_rows"], d["requested_rows"]) for d in expected["defect_allocation"]} == allocation
    assert result.reconciliation.ok


def test_each_rule_stays_in_its_group_of_cases(p04):
    result, _ = p04
    prefix = {"D": "API-", "B": "BATCH-01#", "R": "RSP-"}
    for entry in result.mutation.ledger:
        assert entry.record_ref.startswith(prefix[entry.config_rule_id[0]]), entry


def test_requests_and_responses(p04):
    _, out = p04
    requests, responses = _jsonl(out / "data/requests.jsonl"), _jsonl(out / "data/responses.jsonl")
    outcomes = {row["case_id"]: row for row in csv.DictReader((out / "data/expected_validation_outcomes.csv").open())}
    assert len(requests) == len(responses) == 20 and len(outcomes) == 32
    assert Counter(r["case_class"] for r in requests) == {"valid": 8, "invalid": 12}
    for request, response in zip(requests, responses):
        case = outcomes[request["case_id"]]
        assert request["request"]["method"] == "POST" and request["request"]["path"] == "/v1/appointments"
        assert str(response["response"]["status"]) == case["expected_status"]
        if response["response"]["status"] == 201:
            body, sent = response["response"]["body"], request["request"]["body"]
            assert body["customer_ref"] == sent["customer_ref"] and body["start_time"] == sent["start_time"]
        else:
            errors = response["response"]["body"]["errors"]
            said = [f"{e['path']}:{'rule:' + e['rule_id'] if e['check'] == 'rule' else e['check']}" for e in errors]
            assert said == case["expected_errors"].split(";")


def test_missing_field_removes_the_key_and_null_value_keeps_it(p04):
    result, out = p04
    bodies = {r["case_id"]: r["request"]["body"] for r in _jsonl(out / "data/requests.jsonl")}
    missing = next(e for e in result.mutation.ledger if e.config_rule_id == "D01")
    null = next(e for e in result.mutation.ledger if e.config_rule_id == "D02")
    assert "customer_ref" not in bodies[missing.record_ref] and missing.injected_value == "<absent>"
    assert bodies[null.record_ref]["vehicle"] == {**bodies[null.record_ref]["vehicle"], "make": None}


def test_batch_call_and_its_207_answer(p04):
    _, out = p04
    request = json.loads((out / "data/batch_request.json").read_text())
    answer = json.loads((out / "data/batch_response.json").read_text())
    assert request["path"] == "/v1/appointments:batch" and len(request["body"]["items"]) == 8
    assert answer["status"] == 207
    statuses = Counter(r["status"] for r in answer["body"]["results"])
    assert statuses == {201: 5, 422: 3}
    assert all("appointment_id" in r for r in answer["body"]["results"] if r["status"] == 201)


def test_response_contract_cases_echo_a_valid_request(p04):
    _, out = p04
    cases = _jsonl(out / "data/response_contract_cases.jsonl")
    assert [c["case_id"] for c in cases] == ["RSP-001", "RSP-002", "RSP-003", "RSP-004"]
    assert Counter(c["case_class"] for c in cases) == {"valid": 2, "invalid": 2}
    for case in cases:
        body = case["response"]["body"]
        assert body["end_time"] > body["start_time"]               # echoed from a request that obeys R01


def test_ledger_names_cases_and_nested_paths(p04):
    _, out = p04
    rows = list(csv.DictReader((out / "anomaly_ledger.csv").open()))
    assert len(rows) == 17
    assert all(r["record_ref"] == r["record_position"] for r in rows)
    assert {"vehicle.make", "vehicle.model_year", "vehicle.plate"} <= {r["field"] for r in rows}


def test_same_seed_same_bytes(samples, tmp_path):
    schema, config = _load(samples)
    run(schema, config, tmp_path / "a")
    schema, config = _load(samples)
    run(schema, config, tmp_path / "b")
    for name in ("anomaly_ledger.csv", *(f"data/{f}" for f in API_FILES)):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name


@pytest.mark.parametrize("seed", [1, 7, 20261202])
def test_other_seeds_still_reconcile(samples, seed):
    schema, config = _load(samples, seed=seed)
    made = make(schema, config)
    assert made.reconciliation.ok
    assert all(a.applied == a.requested for a in made.mutation.allocation)


def test_api_rules_need_a_count(samples):
    schema, config = _load(samples)
    config.defects[0] = {**config.defects[0], "weight": 1}
    del config.defects[0]["count"]
    with pytest.raises(ConfigError, match="needs a count"):
        plan_cases(schema, config)


def test_a_named_batch_rule_must_exist(samples):
    raw = json.loads(samples.read_text(P04 + "input/generation_config.json"))
    raw["api"]["batch"]["invalid_items_from"].append("B99")
    config = GenerationConfig.from_dict(raw)
    schema = CanonicalSchema.from_json(samples.read_text(config.schema_path))
    with pytest.raises(ConfigError, match="B99"):
        plan_cases(schema, config)


def test_record_adding_defects_are_refused(samples):
    raw = json.loads(samples.read_text(P04 + "input/generation_config.json"))
    raw["defects"].append({"id": "D13", "defect_id": "DUPLICATE_RECORD",
                           "target": {"entity": "appointment_request"}, "count": 1})
    config = GenerationConfig.from_dict(raw)
    schema = CanonicalSchema.from_json(samples.read_text(config.schema_path))
    with pytest.raises(PlanError, match="fixed cases"):
        make(schema, config)


# ---- the web wizard's generation jobs (POST /api/v1/generation-jobs) ----------------------------
#
# The request bodies in fixtures/web_requests/ were built by the web app's own code, not by hand:
#     node code/test/frontend_payloads.js code/test/fixtures/web_requests --volume 40 --only <names>
# loads code/frontend/src/js/*.js, clicks through the wizard (sample / example file / manual schema,
# a testing profile, the distribution editor, "Total record volume") and saves SF.buildSubmission(w).
# Re-run it when the web app's request changes. These tests only read the saved JSON (no node).

import io  # noqa: E402
import zipfile  # noqa: E402
from pathlib import Path  # noqa: E402

WEB = Path(__file__).parent / "fixtures" / "web_requests"
WEB_SUMMARY = ("records_generated", "entities_generated", "duration_ms", "schema_validation_status",
               "defects_injected", "defects_detected")
REFUSED = {"sample_retail__distributions"}          # a constant on a unique field: the request is refused


def _web(name):
    return json.loads((WEB / f"{name}.json").read_text(encoding="utf-8"))


def _web_cases():
    return [c["name"] for c in json.loads((WEB / "index.json").read_text(encoding="utf-8")) if c["name"] not in REFUSED]


@pytest.fixture(scope="module")
def web_client(tmp_path_factory):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from synthforge.server import create_app
    from synthforge.server.jobs import JobStore
    return TestClient(create_app(store=JobStore(tmp_path_factory.mktemp("jobs")), frontend=Path("."), wait=True))


def _submit(client, body):
    answer = client.post("/api/v1/generation-jobs", json=body)
    assert answer.status_code in (200, 202), answer.text
    job = answer.json()
    if job.get("status") != "completed":
        job = client.get(f"/api/v1/generation-jobs/{job['job_id']}").json()
    assert job["status"] == "completed", job.get("error")
    return job


def _readable(name, raw):
    kind = name.rsplit(".", 1)[-1]
    if kind == "zip":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            assert z.testzip() is None
            for member in z.namelist():
                _readable(member, z.read(member))
    elif kind == "json":
        json.loads(raw)
    elif kind == "jsonl":
        assert all(json.loads(line) is not None for line in raw.decode("utf-8").splitlines() if line.strip())
    elif kind == "csv":
        list(csv.reader(io.StringIO(raw.decode("utf-8"))))
    else:
        raw.decode("utf-8")


def _section(job, key):
    return next((s for s in job["quality_report"]["sections"] if s["key"] == key), None)


@pytest.mark.parametrize("name", _web_cases())
def test_web_request_runs_and_every_download_reads_back(web_client, name):
    body = _web(name)
    job = _submit(web_client, body)
    assert all(job["summary"].get(k) is not None for k in WEB_SUMMARY)
    assert job["summary"]["schema_validation_status"] == "passed"
    sections = job["quality_report"]["sections"]
    assert sections and all(s["status"] in ("pass", "warn", "fail", "info") and isinstance(s["detail"], str) for s in sections)
    assert not [s["key"] for s in sections if s["status"] == "fail"]
    for a in job["artifacts"]:            # no url in the job: the web app builds this one (11-backend.js)
        raw = web_client.get(f"/api/v1/generation-jobs/{job['job_id']}/artifacts/{a['artifact_id']}")
        assert raw.status_code == 200 and len(raw.content) == a["size_bytes"], a
        _readable(a["name"], raw.content)
        if a["name"] == "anomaly_ledger.csv":
            rows = list(csv.DictReader(io.StringIO(raw.text)))
            assert {r["config_rule_id"] for r in rows} <= {r["config_rule_id"] for r in body["profile"]["rules"]}
            assert {r["pack_id"] for r in rows} <= {body["profile"]["pack_id"]}
    bundle = web_client.get(f"/api/v1/generation-jobs/{job['job_id']}/bundle")
    assert bundle.status_code == 200
    _readable("bundle.zip", bundle.content)


def test_web_csv_dictionary_is_read_by_our_converter(web_client):
    # the dictionary has no table name; the web app names the table after the template (loans)
    job = _submit(web_client, _web("import_csv_dict__mixed"))
    assert _section(job, "schema_source")["detail"].startswith("converted from loans_dictionary.csv")


def test_web_constant_on_a_unique_field_is_refused_with_the_field_named(web_client):
    answer = web_client.post("/api/v1/generation-jobs", json=_web("sample_retail__distributions"))
    assert answer.status_code == 422
    assert "customers.email" in answer.json()["message"]
    assert answer.json()["details"]["distributions"][0]["field"] == "customers.email"


def test_web_distributions_the_backend_cannot_use_are_noted_not_applied():
    from synthforge.server import translate
    shipment = translate(_web("sample_shipment__distributions"))
    assert "shipments.shipment_id" not in shipment.config["distributions"]       # sequential on a text key
    assert any("shipments.shipment_id" in n and "sequential" in n for n in shipment.notes)
    retail = translate(_web("sample_retail__careful_distributions"))
    for derived in ("orders.total_amount", "order_items.line_total"):            # set by a schema rule
        assert derived not in retail.config["distributions"]
        assert any(n.startswith(derived + ": calculated by a schema rule") for n in retail.notes)


def test_web_rules_are_the_whole_plan():
    from synthforge.server import translate
    t = translate(_web("sample_retail__mixed"))
    assert t.profile.suggested_defects == [] and t.profile.quality_mix["boundary_valid_pct"] == 0


def test_web_outlier_on_a_field_without_a_maximum(web_client):
    # order_items.quantity only has a minimum (> 0): the outliers go above what the generator makes
    from synthforge.server import translate
    body = _web("import_sql__mixed")
    rule = next(r for r in translate(body).config["defects"] if r["defect_id"] == "VALUE_OUTLIER")
    assert rule["target"]["field"] == "quantity" and rule["params"]["min"] > 1001
    job = _submit(web_client, body)
    assert job["summary"]["defects_injected"] >= rule["count"]


def _rows(client, job, entity):
    raw = client.get(f"/api/v1/generation-jobs/{job['job_id']}/artifacts/data_csv").content
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        name = next(n for n in z.namelist() if n.rsplit("/", 1)[-1] == f"{entity}.csv")
        return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8"))))


# Fictional 1:1 schemas built by the wizard after "Total record volume" 600: the child's foreign
# key is unique (inline UNIQUE in members.sql, a table CONSTRAINT ... UNIQUE in garden_plots.sql),
# but the wizard asks for 3 children per parent. No rule touches the foreign key, so every parent
# must get exactly one child and no foreign key value may repeat.
ONE_TO_ONE = [("import_sql__one_to_one_total_600", "members", "member_cards", "member_id"),
              ("import_sql__one_to_one_table_unique_600", "owners", "garden_plots", "owner_id")]


@pytest.mark.parametrize("name,parent,child,key", ONE_TO_ONE)
def test_web_one_to_one_child_gets_exactly_one_row_per_parent(web_client, name, parent, child, key):
    from synthforge.server import translate
    body = _web(name)
    volumes = {v["entity"]: v for v in body["generation_config"]["entities"]}
    assert volumes[child]["volume_mode"] == "ratio" and volumes[child]["records_per_parent"] > 1
    assert all(r["target"]["field"] != key for r in body["profile"]["rules"] if r["target"]["entity"] == child)
    assert translate(body).config["volume"][child]["per_parent"] == {"min": 1, "max": 1}
    job = _submit(web_client, body)
    parents = [r[key] for r in _rows(web_client, job, parent)]
    owners = [r[key] for r in _rows(web_client, job, child)]
    assert len(owners) == volumes[parent]["resolved_count"]
    assert len(set(owners)) == len(owners) and set(owners) == set(parents)
    assert f"{child}: {parent} can have only one {child} row" in _section(job, "notes")["detail"]
    assert _section(job, "checks")["status"] == "pass"


def test_web_table_unique_constraint_is_read_as_one_to_one():
    from synthforge.server import translate
    rel = translate(_web("import_sql__one_to_one_table_unique_600")).schema.relationships[0]
    assert (rel.parent, rel.child, rel.cardinality) == ("owners", "garden_plots", "one_to_one")


def test_web_one_to_one_fractional_ratio_is_a_probability():
    from synthforge.server import translate
    body = _web("import_sql__one_to_one_total_600")
    for v in body["generation_config"]["entities"]:
        if v["entity"] == "member_cards":
            v["records_per_parent"], v["resolved_count"] = 0.5, 43
    t = translate(body)
    assert t.config["volume"]["member_cards"] == {"relationship": "REL1", "per_parent_probability": 0.5}
    assert not any(n.startswith("member_cards:") for n in t.notes)


@pytest.mark.parametrize("name,parent,child,count,expected", [
    # a fixed count above the parent count is capped at one per parent
    ("import_sql__one_to_one_table_unique_600", "owners", "garden_plots", 400, {"relationship": "REL1", "per_parent": {"min": 1, "max": 1}}),
    # one_to_one: the generator gives each row its own parent, so the count stays exact
    ("import_sql__one_to_one_table_unique_600", "owners", "garden_plots", 90, 90),
    # unique key on a one_to_many link: a share per parent, and a note that the count is not exact
    ("import_sql__one_to_one_total_600", "members", "member_cards", 43, {"relationship": "REL1", "per_parent_probability": 0.5}),
])
def test_web_one_to_one_fixed_count(name, parent, child, count, expected):
    from synthforge.server import translate
    body = _web(name)
    for v in body["generation_config"]["entities"]:
        if v["entity"] == parent:
            v["count"] = v["resolved_count"] = 86 if parent == "members" else 150
        if v["entity"] == child:
            v.update(volume_mode="fixed", count=count, resolved_count=count)
            v.pop("parent_entity", None), v.pop("records_per_parent", None)
    t = translate(body)
    assert t.config["volume"][child] == expected
    if isinstance(expected, dict) and "per_parent_probability" in expected:
        assert any(n.startswith(f"{child}:") and "not exact" in n for n in t.notes)
    if isinstance(expected, dict) and "per_parent" in expected:
        assert any(n.startswith(f"{child}: {parent} can have only one") for n in t.notes)


def test_wizard_code_builds_a_request_the_backend_runs(web_client, tmp_path):
    # Runs the web app's own code now (not a saved fixture): needs node, skipped without it
    # (the Docker image has no node).
    import shutil
    import subprocess
    node = shutil.which("node")
    script = Path(__file__).parent / "frontend_payloads.js"
    if node is None or not (Path(__file__).parents[1] / "frontend" / "src" / "js").is_dir():
        pytest.skip("node or the web app's source is not available")
    subprocess.run([node, str(script), str(tmp_path), "--volume", "40",
                    "--only", "import_sql__one_to_one_table_unique_600,sample_retail__mixed"],
                   check=True, capture_output=True, timeout=120)
    for name in ("import_sql__one_to_one_table_unique_600", "sample_retail__mixed"):
        body = json.loads((tmp_path / f"{name}.json").read_text(encoding="utf-8"))
        job = _submit(web_client, body)
        assert job["summary"]["schema_validation_status"] == "passed"
        assert not [x["key"] for x in job["quality_report"]["sections"] if x["status"] == "fail"]
