"""Command line entry points.

    harmonia profile   --source data/material_legacy_eu.csv
    harmonia run       --config config/material.yaml --source ... --scope ...
    harmonia reconcile --sent out/load.csv --loaded out/target.csv --key ...

`run` is the one that matters: it executes the readiness pipeline for one
domain and writes the Excel workbook, the load-ready file and the held file.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .pipeline import (
    DomainConfig,
    build_workbook,
    read_csv,
    run_domain,
    write_csv,
)
from .profile import candidate_keys, profile_extract, profile_table, value_set_fields
from .reconcile import reconcile


def _load_scope(paths: list[str]) -> dict[str, set[str]]:
    """Load scope files into key sets, one per target domain.

    The domain name is taken from the file's first column, so
    `scope_plant.csv` with a `plant` header registers as the `plant` domain
    and a reference to `target_domain: plant` resolves against it.
    """
    scope: dict[str, set[str]] = {}
    for raw in paths:
        rows = read_csv(raw)
        if not rows:
            continue
        key_column = list(rows[0].keys())[0]
        scope[key_column] = {str(r[key_column]).strip().upper() for r in rows if r[key_column]}
    return scope


def cmd_profile(args: argparse.Namespace) -> int:
    rows: list[dict[str, str]] = []
    for source in args.source:
        rows.extend(read_csv(source))

    if not rows:
        print("no records found in the given sources", file=sys.stderr)
        return 1

    import pandas as pd

    frame = pd.DataFrame(rows)
    profiles = profile_extract(frame)

    print(f"Profiled {len(rows)} records across {len(frame.columns)} fields\n")
    for row in profile_table(profiles):
        print(
            f"  {row['Field']:<24} {row['Completeness %']:>6}% complete  "
            f"{row['Distinct values']:>5} distinct"
            f"{'  [candidate key]' if row['Candidate key'] else ''}"
        )

    keys = candidate_keys(profiles)
    code_lists = value_set_fields(profiles)
    print(f"\n  Candidate keys : {', '.join(keys) or 'none'}")
    print(f"  Needs a value map : {', '.join(code_lists) or 'none'}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    config = DomainConfig.load(args.config)

    records: list[dict[str, str]] = []
    for source in args.source:
        records.extend(read_csv(source))

    if not records:
        print("no records found in the given sources", file=sys.stderr)
        return 1

    scope = _load_scope(args.scope or [])
    result = run_domain(records, config, known_keys=scope)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    workbook = build_workbook(result, str(out / f"{config.domain}_readiness.xlsx"))
    load_path = write_csv(out / f"{config.domain}_load_ready.csv", result.load_file())
    held_path = write_csv(out / f"{config.domain}_held.csv", result.held_file())

    gate = result.gate
    print(f"Domain            : {config.domain}")
    print(f"Records in scope  : {gate.total_records}")
    print(f"Load ready        : {gate.load_ready}  ({gate.pass_rate * 100:.1f}%)")
    print(f"Held at gate      : {gate.held}")
    print(f"Defects           : {len(gate.defects)} ({len(gate.blocking_defects)} blocking)")
    print(f"Unmapped values   : {len(result.unmapped)}")
    if result.groups:
        print(f"Duplicate groups  : {len(result.duplicate_groups)}")
        print(f"Business Partners : {len(result.business_partner_groups)} customer+vendor merges")

    print("\nDefects by dimension:")
    for dimension, count in gate.scorecard().items():
        print(f"  {dimension:<14} {count}")

    if result.unmapped:
        print("\nUnmapped source values (these block the load):")
        for item in result.unmapped[:10]:
            print(f"  {item.field_name:<22} {item.value!r:<18} {item.record_count} record(s)")

    print(f"\nWorkbook   : {workbook}")
    print(f"Load ready : {load_path}")
    print(f"Held       : {held_path}")

    if args.strict and gate.held:
        return 1
    return 0


def cmd_reconcile(args: argparse.Namespace) -> int:
    sent = read_csv(args.sent)
    loaded = read_csv(args.loaded)

    result = reconcile(
        sent,
        loaded,
        domain=args.domain,
        key_field=args.key,
        compare_fields=args.compare or [],
        total_fields=args.total or [],
    )

    for measure, value in result.summary().items():
        print(f"{measure:<22}: {value}")

    for total in result.control_totals:
        flag = "ok" if total.passed else "FAILED"
        print(
            f"  control total {total.field_name:<18} "
            f"sent {total.sent} / target {total.loaded}  [{flag}]"
        )

    if result.missing_keys:
        print(f"\nMissing in target ({len(result.missing_keys)}):")
        for key in result.missing_keys[:10]:
            print(f"  {key}")

    if result.mismatches:
        print(f"\nField mismatches ({len(result.mismatches)}):")
        for mismatch in result.mismatches[:10]:
            print(
                f"  {mismatch.record_key} {mismatch.field_name}: "
                f"{mismatch.sent!r} -> {mismatch.loaded!r}"
            )

    return 0 if result.passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="harmonia",
        description="Master data migration readiness for an ERP carve-out.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_profile = sub.add_parser("profile", help="profile one or more legacy extracts")
    p_profile.add_argument("--source", nargs="+", required=True)
    p_profile.set_defaults(func=cmd_profile)

    p_run = sub.add_parser("run", help="run the readiness pipeline for one domain")
    p_run.add_argument("--config", required=True)
    p_run.add_argument("--source", nargs="+", required=True)
    p_run.add_argument("--scope", nargs="*", help="scope files for referential checks")
    p_run.add_argument("--out", default="out")
    p_run.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero when any record is held, for use in a pipeline gate",
    )
    p_run.set_defaults(func=cmd_run)

    p_rec = sub.add_parser("reconcile", help="reconcile a load against what was sent")
    p_rec.add_argument("--sent", required=True)
    p_rec.add_argument("--loaded", required=True)
    p_rec.add_argument("--key", required=True)
    p_rec.add_argument("--domain", default="domain")
    p_rec.add_argument("--compare", nargs="*", help="fields to compare value by value")
    p_rec.add_argument("--total", nargs="*", help="numeric fields to control-total")
    p_rec.set_defaults(func=cmd_reconcile)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
