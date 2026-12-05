"""The anomaly ledger: one line per deliberate change, in the organisers' columns
(How_To_Use_Data.md Part D), and the check that it matches what the validator finds.

    ledger_id, pack_id, config_rule_id, case_class, defect_id, entity, record_ref, record_position,
    field, original_value, injected_value, expected_check, notes
"""
from __future__ import annotations

import csv
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

COLUMNS = ("ledger_id", "pack_id", "config_rule_id", "case_class", "defect_id", "entity", "record_ref",
           "record_position", "field", "original_value", "injected_value", "expected_check", "notes")
MISSING = object()                       # marks a key removed from the row (MISSING_FIELD): "<absent>"


@dataclass
class LedgerEntry:
    config_rule_id: str
    case_class: str
    defect_id: str
    entity: str
    record_ref: str
    field: str = ""
    original_value: str = ""
    injected_value: str = ""
    expected_check: str = ""
    notes: str = ""
    row_id: int | None = None            # id() of the row object, to find its final position
    record_position: int | None = None   # filled in once every change is made
    ledger_id: str = ""


@dataclass
class Reconciliation:
    """The ledger's bad entries against the validator's findings (entity, position, check)."""
    expected: set[tuple[str, int, str]] = field(default_factory=set)
    found: set[tuple[str, int, str]] = field(default_factory=set)

    @property
    def missing(self) -> set:
        return self.expected - self.found

    @property
    def unexpected(self) -> set:
        return self.found - self.expected

    @property
    def ok(self) -> bool:
        return not self.missing and not self.unexpected

    def summary(self) -> str:
        if self.ok:
            return f"every bad ledger entry found by the validator ({len(self.expected)} of {len(self.expected)}), nothing else"
        return (f"{len(self.expected - self.missing)} of {len(self.expected)} ledger entries found; "
                f"missing {sorted(self.missing)[:5]}, unexpected {sorted(self.unexpected)[:5]}")


def text(value: Any, scale: int | None = None) -> str:
    """A value as the ledger shows it."""
    if value is MISSING:
        return "<absent>"
    if value is None:
        return "<null>"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal) and scale is not None and -value.as_tuple().exponent <= scale:
        return str(value.quantize(Decimal(1).scaleb(-scale)))
    if isinstance(value, (list, dict)):
        return json.dumps(value, default=str)
    return str(value)


def write_ledger(entries: list[LedgerEntry], path: str | Path, pack_id: str,
                 position_text: Callable[[LedgerEntry], str] | None = None) -> Path:
    """position_text: how record_position is written (api mode writes the case id, as the organisers do)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(COLUMNS)
        for e in entries:
            writer.writerow([e.ledger_id, pack_id, e.config_rule_id, e.case_class, e.defect_id, e.entity, e.record_ref,
                             (position_text(e) if position_text and e.record_position else e.record_position or ""), e.field, e.original_value, e.injected_value, e.expected_check, e.notes])
    return path


def reconcile(entries: list[LedgerEntry], findings) -> Reconciliation:
    expected = {(e.entity, e.record_position, e.expected_check) for e in entries
                if e.case_class == "bad" and e.expected_check not in ("none", "") and e.record_position}
    found = {(f.entity, f.position, f.check) for f in findings if f.position}
    return Reconciliation(expected, found)
