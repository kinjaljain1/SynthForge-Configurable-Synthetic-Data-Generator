"""Command line for stage 1.

    python -m synthforge formats
    python -m synthforge convert retail_orders.sql -o retail_orders.canonical.json
    python -m synthforge convert shipment_event.v1.schema.json --entity-name shipment_events
    python -m synthforge compare ours.canonical.json reference.canonical.json
    python -m synthforge samples --out build/canonical

convert writes the canonical JSON to the output file (or prints it) and lists its
notes on stderr. samples converts every organiser sample and scores it against the
organisers' own canonical file.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .canonical import CanonicalSchema
from .compare import compare_schemas
from .converters import (
    ConversionError,
    Hints,
    all_converters,
    convert_file,
    convert_text,
)
from .samples import SAMPLE_CASES, SAMPLE_ZIP, SampleFiles


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.run(args)
    except (ConversionError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m synthforge",
                                     description="SynthForge stage 1: convert schemas to the common (canonical) format.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    formats = commands.add_parser("formats", help="list the input formats we can read")
    formats.set_defaults(run=_formats)

    convert = commands.add_parser("convert", help="convert one schema file to canonical JSON")
    convert.add_argument("input", help="schema file (.sql, .schema.json, .openapi.yaml, .csv, .canonical.json)")
    convert.add_argument("-o", "--output", help="where to write the canonical JSON (default: print it)")
    convert.add_argument("-f", "--format", dest="format_id", choices=[c.format_id for c in all_converters()],
                         help="input format (default: worked out from the file)")
    convert.add_argument("--schema-id", help="schema_id to use (default: from the file name)")
    convert.add_argument("--schema-version", help="schema_version to use (default: from the file, else 1.0.0)")
    convert.add_argument("--title", help="title to use")
    convert.add_argument("--entity-name", help="entity name, for formats that hold one record type")
    convert.add_argument("--compare", metavar="REFERENCE", help="also score the result against this canonical file")
    convert.add_argument("-q", "--quiet", action="store_true", help="don't list the notes")
    convert.set_defaults(run=_convert)

    compare = commands.add_parser("compare", help="compare two canonical JSON files")
    compare.add_argument("ours")
    compare.add_argument("reference")
    compare.add_argument("--soft", action="store_true", help="also list description and title differences")
    compare.set_defaults(run=_compare)

    samples = commands.add_parser("samples", help="convert the organisers' samples and score them against their canonical files")
    samples.add_argument("--samples", help=f"sample zip or unzipped folder (default: {SAMPLE_ZIP} in this or a parent folder)")
    samples.add_argument("--out", help="folder to write the converted canonical files to")
    samples.set_defaults(run=_samples)
    return parser


def _formats(args: argparse.Namespace) -> int:
    for converter in all_converters():
        extensions = ", ".join(converter.extensions) or "-"
        print(f"{converter.format_id:<16} {converter.label:<46} {extensions}")
    return 0


def _convert(args: argparse.Namespace) -> int:
    hints = Hints(schema_id=args.schema_id, schema_version=args.schema_version, title=args.title,
                  entity_name=args.entity_name)
    result = convert_file(args.input, args.format_id, hints)
    if args.output:
        Path(args.output).write_text(result.schema.to_json(), encoding="utf-8")
    else:
        sys.stdout.write(result.schema.to_json())
    if not args.quiet:
        print(f"{Path(args.input).name} read as {result.format_id}: {result.summary()}", file=sys.stderr)
        for note in result.notes:
            print(f"  {note}", file=sys.stderr)
    if args.compare:
        reference = CanonicalSchema.from_json(Path(args.compare).read_text(encoding="utf-8"))
        report = compare_schemas(result.schema, reference)
        print(report.as_text(), file=sys.stderr)
        return 1 if report.conflicts else 0
    return 0


def _compare(args: argparse.Namespace) -> int:
    ours = json.loads(Path(args.ours).read_text(encoding="utf-8"))
    reference = json.loads(Path(args.reference).read_text(encoding="utf-8"))
    report = compare_schemas(ours, reference)
    print(report.as_text(show_soft=args.soft))
    return 1 if report.conflicts else 0


def _samples(args: argparse.Namespace) -> int:
    files = SampleFiles(Path(args.samples)) if args.samples else SampleFiles.locate()
    if files is None:
        print(f"error: sample data not found; run from the repo or pass --samples (looked for {SAMPLE_ZIP})",
              file=sys.stderr)
        return 1
    out = Path(args.out) if args.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)

    print(f"Organisers' samples from {files}\n")
    print(f"{'native schema':<42} {'format':<15} {'match':>7} {'conflicts':>10} {'extra':>6}  known gaps")
    failures = 0
    gap_lines = []
    for case in SAMPLE_CASES:
        result = convert_text(files.read_text(case.source), case.format_id, case.hints, filename=case.name)
        report = compare_schemas(result.schema, CanonicalSchema.from_json(files.read_text(case.reference)))
        unexpected = report.unexpected(case.known_gaps)
        failures += bool(unexpected)
        print(f"{case.name:<42} {case.format_id:<15} {report.score:>6}% {len(report.conflicts):>10} "
              f"{len(report.extra):>6}  {len(case.known_gaps)}")
        gap_lines += [f"  {case.name}: {path} ({why})" for path, why in case.known_gaps.items()]
        gap_lines += [f"  {case.name}: UNEXPECTED {d}" for d in unexpected]
        if out:
            (out / f"{Path(case.reference).name}").write_text(result.schema.to_json(), encoding="utf-8")
    if gap_lines:
        print("\nWhat the native formats cannot say (so no converter can recover it):")
        print("\n".join(gap_lines))
    if out:
        print(f"\nConverted files written to {out}/")
    return 1 if failures else 0
