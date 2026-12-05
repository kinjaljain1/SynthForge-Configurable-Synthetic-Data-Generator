"""Record shape helpers: field order, flattened columns for tables, parent-first entity order."""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ...canonical import CanonicalSchema, Entity, FieldSpec


def ordered(record: dict[str, Any], fields: list[FieldSpec]) -> dict[str, Any]:
    """The record in schema field order. A missing field stays missing; fields the schema
    doesn't know (schema drift) come last. Nested objects are ordered the same way."""
    out = {f.name: record[f.name] for f in fields if f.name in record}
    out.update({k: v for k, v in record.items() if k not in out})
    for f in fields:
        if f.type == "object" and f.fields and isinstance(out.get(f.name), dict):
            out[f.name] = ordered(out[f.name], f.fields)
    return out


def flat_columns(fields: list[FieldSpec], prefix: str = "") -> Iterator[tuple[str, list[str], FieldSpec]]:
    """(column name, path into the record, field) for table formats. Nested objects become
    dotted columns: location -> location.city, location.country_code, ..."""
    for f in fields:
        if f.type == "object" and f.fields:
            for name, path, leaf in flat_columns(f.fields, f"{prefix}{f.name}."):
                yield name, [f.name, *path], leaf
        else:
            yield f"{prefix}{f.name}", [f.name], f


def dig(record: dict[str, Any], path: list[str]) -> Any:
    """record['location']['city'] for path ['location', 'city']; None if any step is missing."""
    value: Any = record
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def has_unknown_fields(record: dict[str, Any], fields: list[FieldSpec]) -> bool:
    known = {f.name for f in fields}
    return any(key not in known for key in record)


def parent_first(schema: CanonicalSchema, entities: list[Entity]) -> list[Entity]:
    """Entities ordered so every parent comes before its children (otherwise schema order),
    so SQL INSERT files load with foreign keys switched on."""
    remaining = list(entities)
    names = {e.name for e in entities}
    done: list[Entity] = []
    while remaining:
        for entity in remaining:
            parents = {r.parent for r in schema.relationships
                       if r.child == entity.name and r.parent != entity.name and r.parent in names}
            if parents <= {d.name for d in done}:
                done.append(entity)
                remaining.remove(entity)
                break
        else:
            raise ValueError("the relationships form a cycle, so there is no parent-first order")
    return done
