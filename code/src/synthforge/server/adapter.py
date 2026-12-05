"""The frontend's request -> what the pipeline reads.

The web app (code/frontend, docs/API.md) sends one request: the uploaded schema files, the
schema it converted in the browser, its generation_config and its profile. Those use the web
app's own names. This module turns them into a CanonicalSchema, a generation config in the
organisers' format and a Profile, so the very same pipeline as the command line runs.

    schema    uploaded files are converted by our own converters (stage 1). If the user
              changed the schema in the browser (a config or a defect names a field our
              conversion doesn't have), or there are no files (a sample or a hand-built
              schema), the browser's schema is translated instead.
    config    volumes, seed, date range, distributions, output formats
    profile   quality mix, and one defects[] rule per enabled web rule

Everything that can't be carried over is listed in Translation.notes, never dropped silently.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..canonical import CanonicalSchema, Entity, FieldSpec, parent_first
from ..converters import Hints, convert_text
from ..generator.builder import expected_children
from ..generator.values import _number_limits      # the generator's own numeric range for a field
from ..mutation.catalog import derived_fields
from ..profiles import BUILT_IN, Profile
from ..validator.field_checks import check_value


class RequestError(ValueError):
    """The request can't be run; message and details go back to the web app (HTTP 422)."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details = details or {}


@dataclass
class Translation:
    schema: CanonicalSchema
    config: dict[str, Any]                     # the organisers' generation_config format
    profile: Profile
    pack_id: str
    schema_source: str                         # "converted from retail.sql (sql_ddl)" / "the browser's schema"
    notes: list[str] = field(default_factory=list)


# ---- names ------------------------------------------------------------------------------------

FORMATS = {"sql": "sql_ddl", "json_schema": "json_schema", "openapi": "openapi", "csv_dict": "csv_dictionary",
           "canonical": "canonical_json"}
OUTPUT_FORMATS = {"csv": "csv", "json": "json", "jsonl": "jsonl", "xml": "xml", "xlsx": "xlsx", "excel": "xlsx",
                  "parquet": "parquet", "sql": "sql_insert", "sql_insert": "sql_insert"}
TYPES = {"string": "string", "text": "text", "integer": "integer", "int": "integer", "decimal": "decimal",
         "number": "decimal", "float": "decimal", "boolean": "boolean", "bool": "boolean", "date": "date",
         "datetime": "timestamp", "timestamp": "timestamp", "enum": "category", "category": "category",
         "uuid": "uuid", "email": "email", "url": "url", "array": "array", "object": "object"}
PROFILES = {"all_valid": "valid", "valid": "valid", "boundary": "boundary", "negative": "negative",
            "mixed": "mixed_quality", "mixed_quality": "mixed_quality", "sparse": "sparse",
            "anomaly": "anomaly_rich", "anomaly_rich": "anomaly_rich", "high_volume": "high_volume",
            "schema_drift": "schema_drift", "custom": "custom"}
# web defect -> our catalog id; None: no dataset-mode equivalent yet (pipeline mode, or not in the catalog)
DEFECTS: dict[str, str | None] = {
    "boundary_values": "BOUNDARY_VALUE", "null_values": "NULL_VALUE", "blank_strings": "BLANK_VALUE",
    "missing_fields": "MISSING_FIELD", "invalid_type": "INVALID_TYPE", "malformed_date": "MALFORMED_DATE",
    "invalid_enum": "INVALID_ENUM", "out_of_range": "OUT_OF_RANGE", "excessive_length": "EXCESSIVE_LENGTH",
    "illegal_chars": "ILLEGAL_CHARACTERS", "duplicate_records": "DUPLICATE_RECORD", "duplicate_pk": "DUPLICATE_KEY",
    "broken_fk": "BROKEN_FOREIGN_KEY", "orphan_records": "ORPHAN_RECORD",
    "incorrect_derived": "INCONSISTENT_FIELD_COMBINATION", "invalid_combination": "INCONSISTENT_FIELD_COMBINATION",
    "inconsistent_totals": "INCONSISTENT_FIELD_COMBINATION", "value_outlier": "VALUE_OUTLIER",
    "duplicate_unique": None, "distribution_shift": None, "volume_spike": None, "late_arriving": None,
    "out_of_order": None, "missing_batches": None, "timestamp_gaps": None, "schema_drift": None,
}
RULE_KINDS = {"incorrect_derived": ("derived_product",), "inconsistent_totals": ("derived_sum",),
              "invalid_combination": ("conditional_required", "compare", "min_age", "max_duration_minutes")}


def translate(request: dict[str, Any]) -> Translation:
    if not isinstance(request, dict):
        raise RequestError("the request body must be a JSON object")
    for key in ("schema", "generation_config", "profile"):
        if not isinstance(request.get(key), dict):
            raise RequestError(f"the request has no '{key}' object", {"missing": key})
    notes: list[str] = []
    web_config, web_profile = request["generation_config"], request["profile"]
    schema, source = _schema(request["schema"], _names_used(web_config, web_profile), notes)
    config = _config(schema, web_config, request.get("project") or {}, notes)
    profile = _profile(web_profile, notes)
    config["profile"] = profile.profile_id
    config["quality_mix"] = {"dataset": {"bad_pct": profile.quality_mix.get("bad_pct", 0),
                                         "anomaly_pct": profile.quality_mix.get("anomaly_pct", 0)}}
    config["defects"], config["boundary_cases"] = _rules(schema, web_profile.get("rules") or [], config, notes)
    if profile.profile_id == "sparse":
        config.setdefault("optional_field_null_rate", 0.7)
    pack_id = str(web_profile.get("pack_id") or config["config_id"])
    return Translation(schema, config, profile, pack_id, source, notes)


# ---- schema -----------------------------------------------------------------------------------

def _schema(web: dict[str, Any], used: set[tuple[str, str]], notes: list[str]) -> tuple[CanonicalSchema, str]:
    files = [f for f in web.get("source_files") or [] if isinstance(f, dict) and f.get("content")]
    if web.get("source") == "import" and files:
        primary = next((f for f in files if f.get("role") in ("schema", "data_dictionary")), files[0])
        dictionary = next((f for f in files if f.get("role") == "data_dictionary"), None)
        template = next((f for f in files if f.get("role") == "data_template"), None)
        chosen = dictionary or primary                      # our CSV converter reads the dictionary
        fmt = FORMATS.get(str(web.get("source_format")))
        # a dictionary describes one table; the web app names it after the data template
        # (loans_template.csv -> loans), and the config and rules use that name
        entity = (_template_entity(str(template.get("filename") or ""))
                  if fmt == "csv_dictionary" and template is not None else None)
        hints = Hints(source_name=chosen.get("filename"), entity_name=entity)
        try:
            converted = convert_text(chosen["content"], fmt, hints, filename=chosen.get("filename") or "").schema
            missing = sorted(f"{e}.{f}" if f else e for e, f in used if not _has(converted, e, f))
            if not missing:
                return converted, f"converted from {chosen.get('filename') or 'the uploaded file'} by our {fmt or 'detected'} converter"
            notes.append(f"our converter's reading of {chosen.get('filename')} has no " + ", ".join(missing[:5])
                         + (" ..." if len(missing) > 5 else "")
                         + " (named by the configuration), so the browser's schema was used")
        except Exception as exc:                            # a format our converter rejects: say so, go on
            notes.append(f"our converter could not read {chosen.get('filename')} ({_first_line(exc)}); "
                         "the browser's schema was used")
    canonical = web.get("canonical")
    if not isinstance(canonical, dict) or not canonical.get("entities"):
        raise RequestError("the request has no schema: no readable source file and no canonical.entities")
    return _from_browser(canonical, notes), "the browser's schema"


def _template_entity(filename: str) -> str | None:
    """The web app's table name for a CSV template (04-parsers.js parseCSVDict): the file name
    without its extension and a trailing '_template', in snake case."""
    stem = re.sub(r"\.[^.]+$", "", filename)
    stem = re.sub(r"_?template$", "", stem, flags=re.I)
    stem = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", stem)
    stem = re.sub(r"[\s\-]+", "_", stem)
    return re.sub(r"[^\w]", "", stem).lower() or None


def _first_line(exc: Exception, limit: int = 300) -> str:
    """An error in one short line: converter errors can run to dozens of pydantic lines, each
    followed by a 'For further information visit ...' link."""
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip() and not ln.strip().startswith("For further information")]
    text = " ".join(lines) or type(exc).__name__
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _has(schema: CanonicalSchema, entity: str, field_name: str) -> bool:
    e = next((x for x in schema.entities if x.name == entity), None)
    return e is not None and (field_name in ("", "*") or e.has_field(field_name))


def _names_used(config: dict[str, Any], profile: dict[str, Any]) -> set[tuple[str, str]]:
    used = {(str(v.get("entity")), "") for v in config.get("entities") or [] if v.get("entity")}
    used |= {(str(d.get("entity")), str(d.get("field"))) for d in config.get("distributions") or []
             if d.get("entity") and d.get("field") and (d.get("distribution") or "auto") not in ("auto", "relationship")}
    for r in profile.get("rules") or []:
        t = r.get("target") or {}
        if t.get("entity"):
            used.add((str(t["entity"]), str(t.get("field") or "")))
    return used


def _from_browser(web: dict[str, Any], notes: list[str]) -> CanonicalSchema:
    """The web app's schema (type 'enum', pk, maxLength, rules as expressions) -> canonical 1.0."""
    entities, relationships, rules = [], [], []
    for e in web["entities"]:
        fields, pk = [], []
        for f in e.get("fields") or []:
            t = TYPES.get(str(f.get("type", "string")).lower(), "string")
            spec: dict[str, Any] = {"name": f["name"], "type": t, "required": bool(f.get("required") or f.get("pk"))}
            for ours, theirs in (("min", "min"), ("max", "max"), ("min_length", "minLength"), ("max_length", "maxLength"),
                                 ("pattern", "pattern"), ("description", "description")):
                if f.get(theirs) not in (None, ""):
                    spec[ours] = f[theirs]
            if f.get("unique") and not f.get("pk"):
                spec["unique"] = True
            if t == "category":
                spec["enum"] = list(f.get("enum") or []) or ["UNKNOWN"]
            if t == "decimal":
                spec["scale"] = int(f.get("scale", 2))
            if f.get("semantic") and f.get("semantic") != "generic":
                spec["semantic_type"] = f["semantic"]
            if f.get("pk"):
                pk.append(f["name"])
            fields.append(spec)
        entities.append({"name": e["name"], "description": e.get("description") or None, "primary_key": pk, "fields": fields})
    for n, r in enumerate(web.get("relationships") or [], start=1):
        relationships.append({"relationship_id": r.get("relationship_id") or f"REL{n}", "parent": r["parent"],
                              "parent_key": [r["parentField"]], "child": r["child"], "child_key": [r["childField"]],
                              "cardinality": "one_to_one" if str(r.get("cardinality")) in ("1:1", "one_to_one") else "one_to_many",
                              "optional_parent": bool(r.get("optional"))})
    for n, r in enumerate(web.get("rules") or [], start=1):
        if r.get("enabled") is False:
            continue
        rule = _rule_from_browser(r, relationships, f"R{n:02d}")
        if rule is None:
            notes.append(f"rule '{r.get('description') or r.get('type')}' has no canonical equivalent; it is not enforced")
        else:
            rules.append(rule)
    name = str(web.get("name") or "schema")
    schema_id = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or "schema"
    return CanonicalSchema.model_validate({"canonical_version": "1.0", "schema_id": schema_id, "title": name,
                                           "entities": entities, "relationships": relationships, "rules": rules})


def _rule_from_browser(r: dict[str, Any], rels: list[dict[str, Any]], rule_id: str) -> dict[str, Any] | None:
    kind, entity, desc = r.get("type"), r.get("entity"), r.get("description")
    base = {"rule_id": rule_id, "entity": entity, "description": desc}
    if kind == "derived":
        operands = re.findall(r"[A-Za-z_]\w*", str(r.get("expression", "")))
        if "*" in str(r.get("expression", "")) and len(operands) >= 2:
            return {**base, "type": "derived_product", "target": r["target"], "operands": operands}
    if kind == "aggregate":
        m = re.match(r"\s*SUM\(\s*(\w+)\.(\w+)\s*\)", str(r.get("expression", "")), re.I)
        rel = next((x for x in rels if m and x["parent"] == entity and x["child"] == m.group(1)), None)
        if m and rel:
            return {**base, "type": "derived_sum", "target": r["target"], "relationship": rel["relationship_id"],
                    "child_field": m.group(2)}
    if kind == "condition":
        when, then = r.get("when") or {}, r.get("then") or {}
        values = [v.strip() for v in str(when.get("value", "")).split(",")] if when.get("op") == "in" else [when.get("value")]
        if when.get("op") in ("=", "in") and then.get("op") in ("not_null", "is_null"):
            # web: "when X then not null" and "when Y then null" -> one conditional_required (required when X)
            if then["op"] == "not_null":
                return {**base, "type": "conditional_required", "field": then["field"],
                        "when": {"field": when["field"], "in": values}, "otherwise": "may_be_empty"}
    if kind == "cross_field" and r.get("op") in (">", ">=", "<", "<=", "=", "!="):
        return {**base, "type": "compare", "left": r["left"], "operator": r["op"], "right": r["right"]}
    return None


# ---- generation config ------------------------------------------------------------------------

def _config(schema: CanonicalSchema, web: dict[str, Any], project: dict[str, Any], notes: list[str]) -> dict[str, Any]:
    seed = web.get("random_seed", web.get("seed", 1))
    config: dict[str, Any] = {
        "config_id": re.sub(r"[^A-Za-z0-9_-]+", "-", str(project.get("name") or schema.schema_id)).strip("-") or "web",
        "config_version": "1.0", "description": project.get("description") or "",
        "seed": int(seed) if str(seed).lstrip("-").isdigit() else abs(hash(str(seed))) % 2**31,
        "volume": {}, "distributions": {}, "outputs": {"formats": []},
    }
    known = {e.name for e in schema.entities}
    rows = {str(v.get("entity")): int(v.get("resolved_count") or v.get("count") or 0) for v in web.get("entities") or []}
    for v in web.get("entities") or []:
        name = v.get("entity")
        if name not in known:
            notes.append(f"volume for unknown entity {name!r} ignored")
            continue
        config["volume"][name] = _volume(schema, v, rows, notes)
    for e in schema.entities:                                   # an entity the web app sent no volume for
        config["volume"].setdefault(e.name, 10)
    planned = _planned_rows(schema, config["volume"])

    conflicts: list[dict[str, Any]] = []
    for d in web.get("distributions") or []:
        spec = _distribution(schema, d, notes, conflicts, planned)
        if spec is not None:
            config["distributions"][f"{d['entity']}.{d['field']}"] = spec
    if conflicts:
        first = conflicts[0]
        raise RequestError(f"the distribution for {first['field']} asks for values the schema does not allow: "
                           f"{first['problem']}", {"distributions": conflicts})
    dates = web.get("date_range") or {}
    if dates.get("start") and dates.get("end"):
        config["date_range"] = [{"field": f"{e.name}.{f.name}", "start": dates["start"], "end": dates["end"]}
                                for e in schema.entities for f in e.fields
                                if f.type in ("date", "timestamp") and f.min is None and f.max is None
                                and f"{e.name}.{f.name}" not in config["distributions"] and not _in_age_rule(schema, e.name, f.name)]
    for fmt in web.get("output_formats") or ["csv", "json"]:
        ours = OUTPUT_FORMATS.get(str(fmt).lower())
        if ours and ours not in config["outputs"]["formats"]:
            config["outputs"]["formats"].append(ours)
        elif not ours:
            notes.append(f"output format {fmt!r} is not supported; skipped")
    for key in ("locale", "seasonality"):
        if web.get(key) not in (None, "", "none", "en-US"):
            notes.append(f"{key} {web[key]!r} is not used by the generator yet")
    return config


def _planned_rows(schema: CanonicalSchema, volume: dict[str, Any]) -> dict[str, int]:
    """The most rows each entity can get from the config's volumes (after any one-per-parent cap),
    parents first, as the generator makes them."""
    planned: dict[str, int] = {}
    for e in parent_first(schema):
        spec = volume.get(e.name)
        rel = next((r for r in schema.relationships if isinstance(spec, dict)
                    and r.relationship_id == spec.get("relationship")), None)
        high = expected_children(spec, planned.get(rel.parent, 0) if rel else 0)[1]
        planned[e.name] = int(high) if high != math.inf else 0
    return planned


def _one_child_per_parent(schema: CanonicalSchema, rel) -> bool:
    """A parent can have at most one child: the relationship says one-to-one, or the child's
    foreign key is unique on its own (UNIQUE or the whole primary key)."""
    child = schema.entity(rel.child)
    if rel.cardinality == "one_to_one":
        return True
    return len(rel.child_key) == 1 and (bool(child.field(rel.child_key[0]).unique) or child.primary_key == rel.child_key)


def _volume(schema: CanonicalSchema, v: dict[str, Any], rows: dict[str, int], notes: list[str]) -> Any:
    """One web volume -> the config's volume: a row count, or children per parent row.

    Where a parent can have only one child (a unique foreign key), more than one child per parent
    would repeat the key and break the base rows, so the ratio is capped at one per parent and a
    smaller share becomes a per-parent probability."""
    name = v["entity"]
    count = int(v.get("resolved_count") or v.get("count") or 10)
    parent = v.get("parent_entity") if v.get("volume_mode") == "ratio" else None
    rel = next((r for r in schema.relationships if r.child == name and r.parent == parent), None) if parent else None
    if parent and rel is None:
        notes.append(f"{name}: no relationship to {parent}, so {count} rows were made instead")
        return count
    if rel is None:                                             # a fixed count: does a one-to-one link limit it?
        rel = next((r for r in schema.relationships if r.child == name and r.parent != name
                    and _one_child_per_parent(schema, r) and rows.get(r.parent)), None)
        if rel is None:
            return count
        per = count / rows[rel.parent]
    else:
        raw = v.get("records_per_parent")
        per = max(0.0, float(raw)) if raw not in (None, "") else 1.0
    if _one_child_per_parent(schema, rel):
        if per > 1:
            notes.append(f"{name}: {rel.parent} can have only one {name} row ({rel.relationship_id}, "
                         f"{name}.{rel.child_key[0]} is unique), so {per:g} per parent was capped at 1 "
                         f"({rows.get(rel.parent, '?')} rows at most instead of {count})")
        if per >= 1:
            return {"relationship": rel.relationship_id, "per_parent": {"min": 1, "max": 1}}
        if parent is None and rel.cardinality == "one_to_one":
            return count                                        # the generator gives each its own parent
        if parent is None:
            notes.append(f"{name}: {name}.{rel.child_key[0]} is unique, so each {rel.parent} row gets at most one "
                         f"{name} row; {count} of {rows[rel.parent]} became a {per:.0%} chance per {rel.parent} row, "
                         f"so the row count is close to {count}, not exact")
        return {"relationship": rel.relationship_id, "per_parent_probability": round(per, 6)}
    if per != int(per):                                         # 2.5 per parent: the exact total, parents at random
        return count
    return {"relationship": rel.relationship_id, "per_parent": {"min": int(per), "max": int(per)}}


def _fixed_values_problem(schema: CanonicalSchema, entity: Entity, f: FieldSpec, values: list[str],
                          d: dict[str, Any]) -> str | None:
    """Why the field can't hold these typed-in values in valid rows, or None when it can."""
    if f.name in entity.primary_key or f.unique:
        return (f"{entity.name}.{f.name} must be unique, so its values can't come from "
                f"{'one fixed value' if len(values) == 1 else f'a list of {len(values)} values'}")
    for raw in values:
        try:
            value = _as_field_type(f, raw)
        except (TypeError, ValueError, ArithmeticError):
            return f"{raw!r} is not a {f.type} value for {entity.name}.{f.name}"
        problem = check_value(value, f)
        if problem:
            return f"{raw!r} for {entity.name}.{f.name}: {problem[1]}"
    return None


def _as_field_type(f: FieldSpec, raw: str) -> Any:
    """A value typed in the web app (always text) in the field's own type, as the generator makes it."""
    if f.type == "integer":
        number = Decimal(str(raw).strip())
        if number != number.to_integral_value():
            raise ValueError(raw)
        return int(number)
    if f.type == "decimal":
        return Decimal(str(raw).strip())
    if f.type == "boolean":
        if str(raw).lower() not in ("true", "false"):
            raise ValueError(raw)
        return str(raw).lower() == "true"
    return raw


def _in_age_rule(schema: CanonicalSchema, entity: str, name: str) -> bool:
    return any(r.entity == entity and r.type == "min_age" and name in (r.params.get("field"), r.params.get("reference"))
               for r in schema.rules)


NUMERIC = ("integer", "decimal")


def _distribution(schema: CanonicalSchema, d: dict[str, Any], notes: list[str],
                  conflicts: list[dict[str, Any]], rows: dict[str, int]) -> dict[str, Any] | None:
    """One web distribution -> a generation_config distribution, or None (the field's default).

    Values the user typed (a constant, weighted categories) must be values the field may hold:
    otherwise the "clean" rows would break the schema, so the request is refused (conflicts)
    instead of producing rows the validator rejects after generation."""
    kind, p = d.get("distribution") or "auto", d.get("params") or {}
    if kind == "relationship":
        return None
    e = next((x for x in schema.entities if x.name == d.get("entity")), None)
    if e is None or not e.has_field(str(d.get("field"))):
        if kind != "auto":
            notes.append(f"distribution for unknown field {d.get('entity')}.{d.get('field')} ignored")
        return None
    f = e.field(d["field"])
    where = f"{e.name}.{f.name}"
    if p.get("nullRate") not in (None, ""):
        notes.append(f"{where}: a per-field null rate ({p['nullRate']}%) is not supported; optional fields use the run's null rate")
    if kind == "auto" and f.type in NUMERIC and (p.get("min") not in (None, "") or p.get("max") not in (None, "")):
        kind = "uniform"                                    # the range the user typed, without a chosen shape
        notes.append(f"{where}: 'automatic' with a range is generated as uniform in that range")
    if kind == "auto":
        return None
    if kind == "pattern":
        notes.append(f"{where}: pattern templates are not used by the backend generator; "
                     "values follow the field's own type and pattern")
        return None
    if f.name in derived_fields(schema, e):
        notes.append(f"{where}: calculated by a schema rule, so its distribution ({kind}) is not used")
        return None
    num = lambda k: float(p[k]) if p.get(k) not in (None, "") else None
    if kind == "weighted" and f.type == "boolean":
        if isinstance(p.get("weights"), dict):
            weights = {str(k).lower(): float(v) for k, v in p["weights"].items() if float(v or 0) > 0}
        elif p.get("pTrue") is not None:
            t = max(0.0, min(100.0, float(p["pTrue"])))
            weights = {k: w for k, w in (("true", t), ("false", 100 - t)) if w}
        else:
            return None
        return {"type": "weighted", "weights": weights} if weights else None
    if kind == "uniform" and f.type == "category" and f.enum:
        return {"type": "weighted", "weights": {str(v): 1 for v in f.enum}}
    if kind in ("weighted", "constant"):
        if kind == "constant":
            values = [p.get("value")] if p.get("value") not in (None, "") else []
            weights = {str(v): 1.0 for v in values}
        elif isinstance(p.get("weights"), dict):
            weights = {str(k): float(v) for k, v in p["weights"].items() if float(v or 0) > 0}
        else:
            weights = {c.strip(): 1.0 for c in str(p.get("categories") or "").split(",") if c.strip()}
        if not weights:
            notes.append(f"{where}: '{kind}' has no values; the field's default is used")
            return None
        problem = _fixed_values_problem(schema, e, f, list(weights), d)
        if problem:
            conflicts.append({"field": where, "distribution": kind, "values": list(weights), "problem": problem})
            return None
        return {"type": "weighted", "weights": weights}
    if f.type in ("date", "timestamp"):
        if kind in ("sequential", "skewed"):
            notes.append(f"{where}: {kind} dates are generated as uniform dates in the date range")
        return None                                         # the date range covers it
    if f.type not in NUMERIC:
        notes.append(f"{where}: distribution {kind!r} applies to numbers; the field's default "
                     f"({'unique ' if f.unique or f.name in e.primary_key else ''}{f.type} values) is used")
        return None
    if kind == "uniform":
        spec = {"type": "uniform", "min": num("min"), "max": num("max")}
    elif kind == "normal":
        spec = {"type": "normal", "mean": num("mean"), "stddev": num("std") or num("stddev"), "min": num("min"), "max": num("max")}
        if spec["mean"] is None or not spec["stddev"]:
            notes.append(f"{where}: a normal distribution needs a mean and a standard deviation; the field's default is used")
            return None
    elif kind == "skewed":
        skew = num("skew") or 2.0
        spec = {"type": "skewed", "min": num("min"), "max": num("max"), "decay": round(1 / max(skew, 1.01), 3)}
    elif kind == "sequential":
        spec = {"type": "sequential", "start": num("start") if num("start") is not None else 1, "step": num("step") or 1}
        last = spec["start"] + spec["step"] * (max(rows.get(e.name, 1), 1) - 1)
        outside = [v for v in (spec["start"], last) if (f.min is not None and v < float(f.min)) or (f.max is not None and v > float(f.max))]
        if outside:
            conflicts.append({"field": where, "distribution": kind, "values": [spec["start"], last],
                              "problem": f"{where} would run from {spec['start']:g} to {last:g} over {rows.get(e.name)} rows, "
                                         f"outside its limits {f.min}..{f.max}"})
            return None
    else:
        notes.append(f"{where}: distribution {kind!r} not supported; the field's default is used")
        return None
    for bound, side in (("min", f.min), ("max", f.max)):    # stay inside the schema's own limits
        if spec.get(bound) is None:
            spec.pop(bound, None)
        elif side is not None and isinstance(side, (int, float)):
            spec[bound] = max(spec[bound], float(side)) if bound == "min" else min(spec[bound], float(side))
    if f.type == "integer":
        spec = {k: (int(v) if isinstance(v, float) and v.is_integer() else v) for k, v in spec.items()}
    return spec


# ---- profile and rules ------------------------------------------------------------------------

def _profile(web: dict[str, Any], notes: list[str]) -> Profile:
    name = PROFILES.get(str(web.get("profile") or "custom"), "custom")
    base = {"profile_id": name, **BUILT_IN.get(name, BUILT_IN["custom"])}
    profile = Profile.from_dict(base, "web app")
    # The web app already turned its profile into rules (one per defect, each with its row count,
    # SF.applyProfile/autoAllocate), so the built-in profile must not add defects of its own:
    # the request's rules are the whole plan. Its mix is kept as the target the report compares to.
    profile.suggested_defects = []
    mix = web.get("quality_mix") or {}
    if mix:
        # the web app has no boundary share: its boundary rules carry their own counts
        profile.quality_mix = {"bad_pct": float(mix.get("invalid_pct") or 0), "anomaly_pct": float(mix.get("anomalous_pct") or 0),
                               "boundary_valid_pct": 0.0}
    return profile


def _rules(schema: CanonicalSchema, web_rules: list[dict[str, Any]], config: dict[str, Any],
           notes: list[str]) -> tuple[list[dict], list[dict]]:
    defects, boundary = [], []
    for n, r in enumerate(web_rules, start=1):
        if r.get("enabled") is False:
            continue
        rid = str(r.get("config_rule_id") or f"W{n:02d}")
        web_id = str(r.get("defect_id"))
        ours = DEFECTS.get(web_id)
        if ours is None:
            why = "needs pipeline mode (event streams)" if web_id in ("distribution_shift", "volume_spike", "late_arriving",
                  "out_of_order", "missing_batches", "timestamp_gaps", "schema_drift") else "has no generator equivalent yet"
            notes.append(f"rule {rid} ({r.get('defect_name') or web_id}) {why}; skipped")
            continue
        target = r.get("target") or {}
        entity = target.get("entity")
        if entity not in {e.name for e in schema.entities}:
            notes.append(f"rule {rid}: unknown entity {entity!r}; skipped")
            continue
        field_name = target.get("field") if target.get("field") not in (None, "", "*") else None
        if field_name and not _has(schema, entity, field_name):
            notes.append(f"rule {rid}: {entity} has no field {field_name!r}; skipped")
            continue
        item: dict[str, Any] = {"id": rid, "defect_id": ours, "target": {"entity": entity}, "params": {}}
        how = r.get("targeting") or {}
        value = float(how.get("value") or 0)
        if how.get("mode") == "percentage":
            item["percentage"] = value
        else:
            item["count"] = int(how.get("resolved_count") if how.get("resolved_count") is not None else value)
        if item.get("count") == 0 or item.get("percentage") == 0:
            continue
        p, params = r.get("params") or {}, item["params"]
        if ours in ("BROKEN_FOREIGN_KEY", "ORPHAN_RECORD"):
            rel = next((x for x in schema.relationships if x.child == entity
                        and (field_name is None or field_name in x.child_key)), None)
            if rel is None:
                notes.append(f"rule {rid}: {entity} has no parent relationship; skipped")
                continue
            item["target"]["relationship"] = rel.relationship_id
            if ours == "BROKEN_FOREIGN_KEY":
                item["target"]["field"] = rel.child_key[0]
        elif ours == "INCONSISTENT_FIELD_COMBINATION":
            rule = _schema_rule(schema, entity, field_name, RULE_KINDS[web_id])
            if rule is None:
                notes.append(f"rule {rid}: {entity} has no {'/'.join(RULE_KINDS[web_id])} rule to break; skipped")
                continue
            item["target"]["rule"] = rule
        elif field_name:
            item["target"]["field"] = field_name
        if web_id == "null_values" and p.get("nullStyle") == "empty":
            item["defect_id"], params["value"] = "BLANK_VALUE", ""
        if web_id == "blank_strings" and p.get("ws") == "tabs":
            params["value"] = "\t\n"
        if web_id == "invalid_enum" and p.get("token"):
            params["value"] = p["token"]
        if web_id == "out_of_range" and p.get("direction") in ("above", "below"):
            params["side"] = p["direction"]
        if web_id == "excessive_length" and p.get("overBy") not in (None, ""):
            params["extra"] = max(1, int(float(p["overBy"])))
        if web_id == "illegal_chars" and p.get("chars"):
            params["chars"] = str(p["chars"])
        if web_id == "boundary_values" and p.get("edge") in ("min", "max"):
            params["side"] = p["edge"]
        if ours == "VALUE_OUTLIER" and field_name:
            window = _outlier_window(schema.entity(entity).field(field_name), p,
                                     config["distributions"].get(f"{entity}.{field_name}"), rid, notes)
            if window is None:
                continue
            params.update(window)
        sel = (r.get("selection") or {}).get("strategy")
        if sel in ("first", "last") and "count" in item:
            notes.append(f"rule {rid}: selection '{sel}' is applied as random rows")
        elif sel == "conditional":
            notes.append(f"rule {rid}: conditional selection is not supported yet; random rows were used")
        (boundary if ours == "BOUNDARY_VALUE" else defects).append(item)
    return defects, boundary


SEVERITY = {"mild": 1, "strong": 2, "extreme": 4}       # how many generated ranges beyond the range


def _outlier_window(f: FieldSpec, p: dict[str, Any], spec: dict[str, Any] | None, rid: str,
                    notes: list[str]) -> dict[str, Any] | None:
    """VALUE_OUTLIER's {min, max}: a valid but unusual value, from the web rule's side and severity.

    The generator draws a field's values from a range (the field's limits narrowed by its
    distribution; 1000 wide when a side is open). On an open side an outlier goes well beyond
    that range (severity: 1, 2 or 4 range-widths out), which is still valid. On a closed side
    it can't leave the limits, so it sits in the outer tenth of the range, as the catalog
    default does. None (rule skipped, with a note) when the field has no room for one."""
    if f.type not in NUMERIC:
        notes.append(f"rule {rid}: value outliers need a number field; {f.name} is {f.type}; skipped")
        return None
    low, high = _number_limits(f, spec or {})
    width = (high - low) or 1
    want = p.get("side") if p.get("side") in ("high", "low") else "high"
    open_sides = [s for s in ("high", "low") if (f.max if s == "high" else f.min) is None
                  and (spec or {}).get("max" if s == "high" else "min") is None]
    side = want if want in open_sides or not open_sides else open_sides[0]
    if p.get("side") == "both":
        notes.append(f"rule {rid}: outliers on both tails are made on the {side} tail only")
    elif side != want:
        notes.append(f"rule {rid}: {f.name} has a declared {'maximum' if want == 'high' else 'minimum'}, "
                     f"so the outliers are on the {side} tail")
    if side in open_sides:
        reach = SEVERITY.get(str(p.get("severity")), 2) * width
        lo, hi = (high + reach, high + reach + width / 2) if side == "high" else (low - reach - width / 2, low - reach)
    else:
        lo, hi = (high - width / 10, high) if side == "high" else (low, low + width / 10)
    if f.type == "integer":
        lo, hi = math.ceil(lo), math.floor(hi)
        if lo > hi:
            notes.append(f"rule {rid}: {f.name}'s range {low}..{high} is too narrow for an outlier; skipped")
            return None
    return {"min": lo, "max": hi}


def _schema_rule(schema: CanonicalSchema, entity: str, field_name: str | None, kinds: tuple[str, ...]) -> str | None:
    for r in schema.rules:
        if r.entity == entity and r.type in kinds:
            p = r.params
            if field_name is None or field_name in (p.get("target"), p.get("field"), p.get("left"), p.get("end")):
                return r.rule_id
    return next((r.rule_id for r in schema.rules if r.entity == entity and r.type in kinds), None)
