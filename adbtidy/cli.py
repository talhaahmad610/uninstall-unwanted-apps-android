"""Command-line interface for the headless engine.

The GUI calls the same planner/executor functions; this CLI is both a usable
tool today and a deterministic test harness for the engine.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .adb import Adb, AdbError
from .classifications import normalise, remove_classification, save_classification
from .database import PackageDatabase, detect_oem
from .executor import Executor
from .models import ActionLog, Plan, Snapshot
from .paths import profiles_root
from .planner import Planner
from .probe import Probe, snapshot_from_fixture
from .profiles import load_profile, returned_packages
from .reports import read_json, write_json
from .simulator import SimulatorAdb

ROOT = Path(__file__).resolve().parent.parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="adbtidy",
        description="No-root Android debloater engine (dry-run first, reversible, fully logged)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("devices", help="list connected ADB devices and authorization states")

    p_probe = sub.add_parser("probe", help="capture a device inventory snapshot")
    p_probe.add_argument("--serial", help="device serial; auto-detected if unique")
    p_probe.add_argument("--adb", help="path to adb.exe")
    p_probe.add_argument("--out", help="output JSON path (default: snapshots/<serial>-<time>.json)")

    p_plan = sub.add_parser("plan", help="build a dry-run plan from a captured inventory")
    p_plan.add_argument("--inventory", required=True, help="snapshot JSON from `probe`")
    p_plan.add_argument("--out", help="write the plan JSON here")
    p_plan.add_argument("--select", nargs="*", help="only these packages (explicit opt-in)")
    p_plan.add_argument("--all-safe", action="store_true", help="explicitly include every SAFE rule")
    p_plan.add_argument("--include-caution", action="store_true", help="allow CAUTION tier packages")
    p_plan.add_argument("--user", type=int, default=0, help="Android user id (default: 0)")

    p_apply = sub.add_parser("apply", help="execute a reviewed plan")
    p_apply.add_argument("--plan", required=True)
    p_apply.add_argument("--serial", help="override the device serial stored in the plan")
    p_apply.add_argument("--adb", help="path to adb.exe")
    p_apply.add_argument("--log-dir", default="logs")
    p_apply.add_argument("--confirm", action="store_true", help="required to actually execute")
    p_apply.add_argument("--stop-on-error", action="store_true")

    p_restore = sub.add_parser("restore", help="undo every successful action in an apply log")
    p_restore.add_argument("--log", required=True, help="apply log .json or .jsonl")
    p_restore.add_argument("--serial")
    p_restore.add_argument("--adb")
    p_restore.add_argument("--log-dir", default="logs")
    p_restore.add_argument("--confirm", action="store_true")
    p_restore.add_argument("--user", type=int, default=0, help="Android user id (default: 0)")

    p_verify = sub.add_parser("verify", help="check device health and guardlist integrity")
    p_verify.add_argument("--log", required=True)
    p_verify.add_argument("--serial")
    p_verify.add_argument("--adb")
    p_verify.add_argument("--out")

    p_classify = sub.add_parser(
        "classify", help="record a human-reviewed classification for an unclassified package"
    )
    p_classify.add_argument("package")
    p_classify.add_argument("--risk", choices=["safe", "caution"], default="caution")
    p_classify.add_argument("--name", default="")
    p_classify.add_argument("--category", default="reviewed")
    p_classify.add_argument("--description", default="")
    p_classify.add_argument("--notes", default="")
    p_classify.add_argument("--ads", action="store_true")
    p_classify.add_argument("--owns-user-data", dest="owns_user_data", action="store_true")
    p_classify.add_argument("--no-user-data", dest="owns_user_data", action="store_false")
    p_classify.set_defaults(owns_user_data=True)

    p_unclassify = sub.add_parser("unclassify", help="remove a user classification")
    p_unclassify.add_argument("package")

    sub.add_parser("profiles", help="list saved per-device profiles")

    p_auto = sub.add_parser(
        "auto-apply", help="re-apply a saved profile to packages that returned after OTA/reset"
    )
    p_auto.add_argument("--inventory", required=True, help="fresh snapshot JSON from `probe`")
    p_auto.add_argument("--serial", help="override serial from the snapshot")
    p_auto.add_argument("--adb")
    p_auto.add_argument("--log-dir", default="logs")
    p_auto.add_argument("--confirm", action="store_true")

    p_demo = sub.add_parser("demo", help="run the whole cycle on the simulated device (no phone needed)")
    p_demo.add_argument("--out", default="demo_output")

    return parser


def cmd_devices(_args: argparse.Namespace) -> int:
    adb = Adb()
    devices = adb.devices()
    if not devices:
        print("No devices listed. Enable Developer Options -> USB Debugging and authorize this PC.")
        return 1
    for device in devices:
        print(f"{device.serial:<28} {device.state}")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    db = PackageDatabase()
    adb = Adb(args.adb)
    snapshot = Probe(adb).capture(args.serial, ruleset_digest=db.digest, adb_path=adb.path)
    out = Path(args.out or f"snapshots/{snapshot.device.serial}-snapshot.json")
    write_json(out, snapshot.to_dict())
    print(f"Captured {len(snapshot.packages)} packages on {snapshot.device.serial} "
          f"({snapshot.device.brand} {snapshot.device.model}, Android {snapshot.device.release} / SDK {snapshot.device.sdk})")
    print(f"Detected OEM hint (display only): {detect_oem(snapshot.device)}")
    print(f"Snapshot: {out}")
    print(f"Ruleset digest: {db.digest[:16]}")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    db = PackageDatabase()
    snapshot = snapshot_from_fixture(args.inventory, ruleset_digest=db.digest)
    selected = set(args.select) if args.select else None
    if selected and not args.include_caution:
        # Explicit selection is an explicit opt-in, including for CAUTION tier.
        args.include_caution = True
    capabilities = {"pm_install_existing": True}
    plan = Planner(db, capabilities, user=args.user).build(
        snapshot,
        selected=selected,
        include_caution=args.include_caution,
    )
    # Always stamp the CURRENT rules, not the digest frozen in an old capture.
    plan.ruleset_digest = db.digest
    plan.warnings.append(
        "Offline plan: device capabilities were not probed. `apply` re-checks "
        "the live phone and downgrades uninstall to disable if restoration "
        "is unavailable."
    )
    print(plan.to_text())
    if args.out:
        write_json(args.out, plan.to_dict())
        print(f"Plan written to {args.out}")
    return 0


def _adb_for(args: argparse.Namespace) -> Adb:
    return Adb(getattr(args, "adb", None))


def cmd_apply(args: argparse.Namespace) -> int:
    plan = Plan.from_dict(read_json(args.plan))
    if not args.confirm:
        print(plan.to_text())
        print("\nDRY RUN ONLY. Nothing was executed. Re-run with --confirm to apply.")
        return 0

    adb = _adb_for(args)
    serial = args.serial or adb.require_device(plan.serial or None)
    plan.serial = serial
    db = PackageDatabase()
    if plan.ruleset_digest and plan.ruleset_digest != db.digest:
        print("WARNING: the curated rules changed since this plan was made. "
              "Review the plan again before applying it.")

    # The plan may be days old or came from another machine. Always re-check
    # the connected device and downgrade BEFORE the first command is executed.
    capabilities = adb.capabilities(serial)
    plan = Planner.enforce_capabilities(plan, capabilities, user=getattr(args, "user", 0))
    for warning in plan.warnings:
        print(f"WARNING: {warning}")

    executor = Executor(adb, args.log_dir)
    log = executor.apply(plan, stop_on_error=args.stop_on_error)
    print(log.to_text())

    verification = executor.verify(log, set(db.guard))
    print("\nPOST-ACTION VERIFICATION")
    print(json.dumps(verification.to_dict(), indent=2))
    if not verification.healthy:
        print("\nWARNING: verification found problems. Restore immediately with:")
        log_path = executor.last_log_path or "(see logs/)"
        print(f"  python -m adbtidy restore --log {log_path} --confirm")
        return 2
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    if not args.confirm:
        print("Restore is destructive to the current state. Re-run with --confirm.")
        return 0
    adb = _adb_for(args)
    serial = args.serial or adb.require_device()
    executor = Executor(adb, args.log_dir)
    log = executor.restore(args.log, serial=serial, user=args.user)
    print(log.to_text())
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    adb = _adb_for(args)
    source = read_json(args.log)
    log = ActionLog.from_dict(source)
    serial = args.serial or log.serial or adb.require_device()
    log.serial = serial
    db = PackageDatabase()
    verification = Executor(adb).verify(log, set(db.guard))
    text = json.dumps(verification.to_dict(), indent=2)
    print(text)
    if args.out:
        write_json(args.out, verification.to_dict())
    return 0 if verification.healthy else 2


def cmd_classify(args: argparse.Namespace) -> int:
    db = PackageDatabase()
    package = args.package
    if db.guard_reason(package):
        print(f"ERROR: {package} is guardlisted ({db.guard_reason(package)}). "
              "A human classification cannot override the guardlist.", file=sys.stderr)
        return 1
    entry = normalise({
        "package": package,
        "name": args.name or package,
        "category": args.category,
        "risk": args.risk,
        "ownsUserData": args.owns_user_data,
        "ads": args.ads,
        "description": args.description,
        "notes": args.notes,
    })
    rule = db.rule_for(package)
    if rule and rule.source in {"upstream", "override"}:
        print(f"NOTE: {package} already has a {rule.risk.value} rule from {rule.source}; "
              "your reviewed record now takes precedence.")
    target = save_classification(entry)
    print(f"Reviewed classification saved for {package} "
          f"(risk={entry['risk']}, ownsUserData={entry['ownsUserData']}).")
    print(f"Stored in {target} — re-capture/re-plan to make it selectable.")
    print("Guardlist, SDK bounds, selection and capability checks still apply.")
    return 0


def cmd_unclassify(args: argparse.Namespace) -> int:
    if remove_classification(args.package):
        print(f"Removed the user classification for {args.package}.")
        return 0
    print(f"No user classification existed for {args.package}.")
    return 0


def cmd_profiles(_args: argparse.Namespace) -> int:
    root = profiles_root()
    if not root.exists():
        print(f"No saved profiles yet ({root} does not exist).")
        return 0
    files = sorted(root.glob("*.json"))
    if not files:
        print(f"No saved profiles yet in {root}.")
        return 0
    for path in files:
        try:
            plan = Plan.from_dict(read_json(path))
            print(f"{path.stem:<28} {len(plan.actions):>3} action(s)  "
                  f"created {plan.created_at}  rules {plan.ruleset_digest[:12]}")
        except (ValueError, KeyError) as exc:
            print(f"{path.stem:<28} INVALID: {exc}")
    return 0


def cmd_auto_apply(args: argparse.Namespace) -> int:
    db = PackageDatabase()
    snapshot = snapshot_from_fixture(args.inventory, ruleset_digest=db.digest)
    serial = args.serial or snapshot.device.serial
    profile = load_profile(serial)
    if profile is None:
        print(f"No saved profile for {serial}. Apply a reviewed plan first.")
        return 1
    returned = returned_packages(profile, snapshot)
    if not returned:
        print(f"Nothing to re-apply on {serial}: all {len(profile.actions)} "
              "profiled packages are still absent.")
        return 0

    # Rebuild from CURRENT rules. Never replay a stale stored command string:
    # the catalog, guardlist, user reviews or Android version may have changed.
    plan = Planner(db, {"pm_install_existing": True}, user=0).build(
        snapshot, selected=returned, include_caution=True
    )
    plan.serial = serial
    plan.ruleset_digest = db.digest
    plan.warnings.append(
        "Auto-apply rebuild from saved profile; packages were installed again "
        "(OTA update or factory reset)."
    )
    print(plan.to_text())
    if not args.confirm:
        print("\nDRY RUN ONLY. Re-run with --confirm to re-apply.")
        return 0

    adb = Adb(args.adb)
    live_serial = adb.require_device(serial)
    plan = Planner.enforce_capabilities(plan, adb.capabilities(live_serial))
    executor = Executor(adb, args.log_dir)
    log = executor.apply(plan)
    print("\n" + log.to_text())
    verification = executor.verify(log, set(db.guard))
    print("\nPOST-ACTION VERIFICATION")
    print(json.dumps(verification.to_dict(), indent=2))
    return 0 if verification.healthy else 2


def cmd_demo(args: argparse.Namespace) -> int:
    out = Path(args.out)
    db = PackageDatabase()
    simulator = SimulatorAdb.from_fixture(ROOT / "data" / "demo" / "sample_device.json")

    snapshot = Probe(simulator).capture(ruleset_digest=db.digest, adb_path="simulator")
    write_json(out / "inventory.json", snapshot.to_dict())

    safe = Planner.safe_packages(snapshot, db)
    plan = Planner(db, simulator.capabilities(snapshot.device.serial)).build(snapshot, selected=safe)
    print(plan.to_text())
    write_json(out / "plan.json", plan.to_dict())

    executor = Executor(simulator, out / "logs")
    log = executor.apply(plan)
    print("\n" + log.to_text())

    verification = executor.verify(log, set(db.guard))
    write_json(out / "verification.json", verification.to_dict())
    print("\nVERIFICATION: " + json.dumps(verification.to_dict(), indent=2))

    apply_json = sorted((out / "logs").glob("apply-*.json"))[-1]
    restore_log = executor.restore(apply_json)
    print("\n" + restore_log.to_text())
    write_json(out / "restore.json", restore_log.to_dict())

    remaining = set(simulator.list_packages(snapshot.device.serial, "-s"))
    recovered = safe & remaining
    print(f"\nDEMO RESULT: {len(plan.actions)} actions, "
          f"{len(log.successful)} successes, "
          f"{len(recovered)}/{len(safe)} packages restored by restore-all")
    return 0 if verification.healthy and len(recovered) == len(safe) else 2


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "devices": cmd_devices,
        "probe": cmd_probe,
        "plan": cmd_plan,
        "apply": cmd_apply,
        "restore": cmd_restore,
        "verify": cmd_verify,
        "classify": cmd_classify,
        "unclassify": cmd_unclassify,
        "profiles": cmd_profiles,
        "auto-apply": cmd_auto_apply,
        "demo": cmd_demo,
    }
    try:
        return handlers[args.command](args)
    except (AdbError, ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
