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

    waivers = []
    if args.waivers:
        from . import waiver as waiver_mod

        waivers = waiver_mod.load_waivers(args.waivers)

    result = run_domain(records, config, known_keys=scope, waivers=waivers)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    from . import delta as delta_mod

    snapshot = delta_mod.snapshot_run(result)
    snapshot_path = delta_mod.write_snapshot(
        snapshot, out / f"{config.domain}_snapshot_{snapshot.taken.isoformat()}.json"
    )

    workbook = build_workbook(result, str(out / f"{config.domain}_readiness.xlsx"))
    load_path = write_csv(out / f"{config.domain}_load_ready.csv", result.load_file())
    held_path = write_csv(out / f"{config.domain}_held.csv", result.held_file())

    gate = result.gate
    print(f"Domain            : {config.domain}")
    print(f"Records in scope  : {gate.total_records}")
    print(f"Load ready        : {gate.load_ready}  ({gate.pass_rate * 100:.1f}%)")
    print(f"Held at gate      : {gate.held}")
    print(f"Defects           : {len(gate.defects)} ({len(gate.blocking_defects)} blocking)")
    if result.waivers is not None:
        print(f"Defects waived    : {result.waivers.waived_count}")
        if result.waivers.expired:
            print(f"  ! waivers expired : {len(result.waivers.expired)} "
                  f"({', '.join(w.waiver_id for w in result.waivers.expired)})")
        if result.waivers.unused:
            print(f"  ! waivers unused  : {len(result.waivers.unused)} "
                  f"({', '.join(w.waiver_id for w in result.waivers.unused)}) "
                  "— the defect may be fixed, or the rule renamed")
        if result.waivers.redundant:
            print(f"    waivers redundant: {len(result.waivers.redundant)} "
                  f"({', '.join(w.waiver_id for w in result.waivers.redundant)}) "
                  "— the rule is only advisory, so nothing was blocked")
    print(f"Unmapped values   : {len(result.unmapped)}")
    if result.skipped_references:
        print(f"  ! not checked     : references to "
              f"{', '.join(result.skipped_references)} — no scope file given, "
              "so those dependencies were not verified")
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
    print(f"Snapshot   : {snapshot_path}")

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


def cmd_spec(args: argparse.Namespace) -> int:
    from . import spec as spec_mod

    config = DomainConfig.load(args.config)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    md = spec_mod.write_markdown(config, out / f"{config.domain}_data_requirements.md")
    xlsx = spec_mod.write_workbook_spec(config, str(out / f"{config.domain}_data_requirements.xlsx"))

    inventory = spec_mod.field_inventory(config)
    print(f"Domain            : {config.domain}")
    print(f"Fields governed   : {len(inventory)}")
    print(f"Rules             : {len(config.rules)}")
    print(f"Value-mapped      : {len(config.value_maps)}")
    print(f"Dependencies      : {len(config.references)}")
    print(f"\nMarkdown : {md}")
    print(f"Workbook : {xlsx}")
    return 0


def cmd_mapping_export(args: argparse.Namespace) -> int:
    from . import mapping as mapping_mod

    config = DomainConfig.load(args.config)
    records: list[dict[str, str]] = []
    for source in args.source:
        records.extend(read_csv(source))

    result = run_domain(records, config, known_keys=_load_scope(args.scope or []))
    path = mapping_mod.export_request(result.unmapped, config.value_maps, args.out)

    blocked = sum(u.record_count for u in result.unmapped)
    print(f"Unmapped values   : {len(result.unmapped)}")
    if result.skipped_references:
        print(f"  ! not checked     : references to "
              f"{', '.join(result.skipped_references)} — no scope file given, "
              "so those dependencies were not verified")
    print(f"Records blocked   : {blocked}")
    print(f"Workbook          : {path}")
    if not result.unmapped:
        print("\nNothing to ask the business about — every value already maps.")
    return 0


def cmd_mapping_import(args: argparse.Namespace) -> int:
    from . import mapping as mapping_mod

    allowed: dict[str, set[str]] = {}
    if args.config:
        config = DomainConfig.load(args.config)
        if args.strict_targets:
            allowed = {
                name: set(fm.mapping.values())
                for name, fm in config.value_maps.items()
                if not fm.pass_through
            }

    result = mapping_mod.import_response(args.workbook, allowed_targets=allowed)

    for measure, value in result.summary().items():
        print(f"{measure:<38}: {value}")

    if result.problems:
        print(f"\nValidation problems ({len(result.problems)}) — nothing written:")
        for problem in result.problems:
            print(f"  {problem}")
        return 1

    if result.outstanding:
        print(f"\nStill undecided ({len(result.outstanding)}):")
        for row in result.outstanding[:10]:
            state = row.decision.value if row.decision else "no decision"
            print(f"  {row.field_name:<22} {row.source_value!r:<18} {row.records:>5} rec  [{state}]")

    path = mapping_mod.write_yaml(result.mappings, args.out)
    print(f"\nWrote {result.mapped_count} agreed mappings to {path}")
    print("Reference it from the domain config with:  include_value_maps: [<path>]")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    from . import plan as plan_mod

    configs = [DomainConfig.load(c) for c in args.config]
    load_plan = plan_mod.build_plan(configs)

    for measure, value in load_plan.summary().items():
        print(f"{measure:<24}: {value}")

    if not load_plan.is_loadable:
        print("\nCycles blocking the sequence:")
        for cycle in load_plan.cycles:
            print(f"  {' -> '.join(cycle)}")
        print("\nA cycle means a two-pass load: shells first, then the")
        print("cross-references. Which object gets the shell pass is a")
        print("migration decision, so it is not chosen automatically.")
        return 1

    print("\nLoad sequence:")
    for step in load_plan.steps:
        print(f"  Wave {step.wave}: {', '.join(step.domains)}")
        print(f"          {step.reason}")

    if load_plan.external:
        print("\nMust already exist in the target before wave 1:")
        for domain, target in sorted(set(load_plan.external)):
            print(f"  {target:<20} referenced by {domain}")

    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(plan_mod.render_markdown(load_plan), encoding="utf-8")
        print(f"\nPlan : {path}")

    return 0


def cmd_delta(args: argparse.Namespace) -> int:
    from . import delta as delta_mod
    from .report import write_workbook

    if args.trend:
        snapshots = delta_mod.load_snapshots(args.trend)
        if len(snapshots) < 2:
            print("a trend needs at least two snapshots", file=sys.stderr)
            return 1
        rows = delta_mod.trend(snapshots)
        headers = list(rows[0].keys())
        print("  ".join(f"{h:<12}" for h in headers))
        for row in rows:
            print("  ".join(f"{str(row[h]):<12}" for h in headers))
        if args.out:
            print(f"\nWorkbook : {write_workbook(args.out, {'Trend': rows})}")
        return 0

    movement = delta_mod.compare(
        delta_mod.read_snapshot(args.before), delta_mod.read_snapshot(args.after)
    )

    for measure, value in movement.summary().items():
        print(f"{measure:<22}: {value}")

    rules = movement.by_rule()
    if rules:
        print("\nMovement by rule (worst regression first):")
        print(f"  {'Rule':<14}{'New':>5}{'Fixed':>7}{'Persisting':>12}{'Net':>6}")
        for row in rules:
            print(f"  {row['Rule']:<14}{row['New']:>5}{row['Fixed']:>7}"
                  f"{row['Persisting']:>12}{row['Net change']:>6}")

    stale = movement.stale_rules()
    if stale:
        print(f"\nUntouched since the last run: {', '.join(stale)}")

    changes = movement.unmapped_change()
    if changes:
        print("\nUnmapped value changes:")
        for row in changes:
            print(f"  {row['Source value']:<20} {row['Records before']:>5} -> "
                  f"{row['Records after']:<5} {row['Status']}")

    if args.out:
        print(f"\nWorkbook : {write_workbook(args.out, movement.rows())}")

    return 1 if movement.is_regression else 0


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
    p_run.add_argument("--waivers", help="waiver register (YAML) of accepted defects")
    p_run.add_argument("--out", default="out")
    p_run.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero when any record is held, for use in a pipeline gate",
    )
    p_run.set_defaults(func=cmd_run)

    p_spec = sub.add_parser(
        "spec", help="generate the data requirements specification from the config"
    )
    p_spec.add_argument("--config", required=True)
    p_spec.add_argument("--out", default="docs")
    p_spec.set_defaults(func=cmd_spec)

    p_map = sub.add_parser("mapping", help="the value-mapping round trip with the business")
    map_sub = p_map.add_subparsers(dest="mapping_command", required=True)

    p_map_out = map_sub.add_parser("export", help="write the workbook the business fills in")
    p_map_out.add_argument("--config", required=True)
    p_map_out.add_argument("--source", nargs="+", required=True)
    p_map_out.add_argument("--scope", nargs="*")
    p_map_out.add_argument("--out", default="out/value_mapping_request.xlsx")
    p_map_out.set_defaults(func=cmd_mapping_export)

    p_map_in = map_sub.add_parser("import", help="read a returned workbook into value-map YAML")
    p_map_in.add_argument("--workbook", required=True)
    p_map_in.add_argument("--config", help="domain config, for validating target values")
    p_map_in.add_argument(
        "--strict-targets",
        action="store_true",
        help="reject targets outside the field's already agreed target set",
    )
    p_map_in.add_argument("--out", default="config/value_maps.generated.yaml")
    p_map_in.set_defaults(func=cmd_mapping_import)

    p_plan = sub.add_parser(
        "plan", help="derive the load sequence from the domains' dependencies"
    )
    p_plan.add_argument("--config", nargs="+", required=True)
    p_plan.add_argument("--out", help="write the plan to this Markdown file")
    p_plan.set_defaults(func=cmd_plan)

    p_delta = sub.add_parser("delta", help="compare this run against an earlier one")
    p_delta.add_argument("--before", help="earlier snapshot JSON")
    p_delta.add_argument("--after", help="later snapshot JSON")
    p_delta.add_argument("--trend", nargs="*", help="several snapshots, for a trend table")
    p_delta.add_argument("--out", help="write the delta report to this workbook")
    p_delta.set_defaults(func=cmd_delta)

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
