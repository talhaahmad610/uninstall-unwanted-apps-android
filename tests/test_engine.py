"""Regression tests for the safety invariants of Phase 1.

Run without installing anything:
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from adbtidy.adb import (
    command_succeeded,
    cmd_uninstall,
    display_command,
    parse_install_existing_support,
)
from adbtidy.database import PackageDatabase
from adbtidy.executor import Executor
from adbtidy.models import ActionKind, RiskTier, Snapshot, validate_package
from adbtidy.planner import Planner
from adbtidy.probe import Probe, snapshot_from_fixture
from adbtidy.reports import write_json
from adbtidy.simulator import SimulatorAdb

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "data" / "demo" / "sample_device.json"


class FailingUninstallSimulator(SimulatorAdb):
    """Simulates an OEM that rejects `pm uninstall` for system apps."""

    def shell_raw(self, serial: str, command: str, timeout: int = 30):
        if command.startswith("pm uninstall"):
            return 0, "Failure [DELETE_FAILED_INTERNAL_ERROR]", ""
        return super().shell_raw(serial, command, timeout=timeout)


class ValidationTests(unittest.TestCase):
    def test_package_whitelist_blocks_shell_injection(self) -> None:
        for bad in ["a.b; rm -rf /", "com.x $(id)", "com.x`id`", "com.x y", "", "com.x|sh"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_package(bad)
        self.assertEqual(validate_package("com.transsion.phonemaster"), "com.transsion.phonemaster")
        self.assertEqual(validate_package("android"), "android")

    def test_pm_output_parser_does_not_trust_exit_code(self) -> None:
        ok, detail = command_succeeded(0, "Success", "")
        self.assertTrue(ok, detail)
        ok, detail = command_succeeded(0, "Failure [DELETE_FAILED_INTERNAL_ERROR]", "")
        self.assertFalse(ok)
        ok, _ = command_succeeded(1, "", "permission denied")
        self.assertFalse(ok)

    def test_android9_capability_probe_is_not_fooled_by_missing_help_entry(self) -> None:
        # Real Infinix X652A / Android 9: `pm help` omits install-existing,
        # but invoking the verb proves it exists.
        self.assertTrue(
            parse_install_existing_support(
                "pm help text without the verb", "Error: package name not specified"
            )
        )
        self.assertFalse(
            parse_install_existing_support(
                "", "Error: unknown command 'install-existing'"
            )
        )

    def test_dry_run_command_is_the_real_command(self) -> None:
        command = cmd_uninstall("com.transsion.phonemaster", 0)
        self.assertEqual(command, "pm uninstall --user 0 com.transsion.phonemaster")
        self.assertIn("pm uninstall --user 0 com.transsion.phonemaster", display_command("SERIAL", command))


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = PackageDatabase()

    def test_upstream_dataset_is_loaded_and_digest_is_stable(self) -> None:
        self.assertGreater(len(self.db.rules), 2000)
        self.assertEqual(len(self.db.digest), 64)
        self.assertEqual(self.db.digest, PackageDatabase().digest)

    def test_guardlist_overrides_upstream_recommended(self) -> None:
        # AOSP marks WebView as "Recommended" in some lists; our guard wins.
        rule = self.db.rule_for("com.google.android.webview")
        self.assertIsNotNone(rule)
        self.assertIs(rule.risk, RiskTier.CRITICAL)
        self.assertIs(rule.action, ActionKind.NONE)
        self.assertIn("GUARD", rule.notes)

    def test_real_device_ota_updater_is_guardlisted(self) -> None:
        # Found on the captured Infinix X652A; it is unclassified upstream,
        # so the guardlist is the only thing preventing accidental removal.
        self.assertIsNotNone(self.db.guard_reason("com.transsion.systemupdate"))
        rule = self.db.rule_for("com.transsion.systemupdate")
        self.assertIs(rule.risk, RiskTier.CRITICAL)
        self.assertIs(rule.action, ActionKind.NONE)

    def test_transsion_override_adds_ads_flag(self) -> None:
        rule = self.db.rule_for("com.transsion.magazineservice.hios")
        self.assertTrue(rule.ads)
        self.assertIn("infinix", rule.oem)

    def test_no_safe_rule_holds_user_data(self) -> None:
        for rule in self.db.rules.values():
            if rule.risk is RiskTier.SAFE:
                self.assertFalse(rule.owns_user_data, rule.package)


class PlannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = PackageDatabase()
        self.sim = SimulatorAdb.from_fixture(FIXTURE)
        self.snapshot: Snapshot = Probe(self.sim).capture(ruleset_digest=self.db.digest)
        self.planner = Planner(self.db, self.sim.capabilities(self.snapshot.device.serial))

    def test_user_installed_app_is_never_a_target(self) -> None:
        plan = self.planner.build(self.snapshot, selected=Planner.safe_packages(self.snapshot, self.db))
        packages = {a.package for a in plan.actions}
        self.assertNotIn("com.whatsapp", packages)
        reasons = {s.package: s.reason for s in plan.skipped}
        self.assertIn("user-installed", reasons["com.whatsapp"])

    def test_guardlisted_and_unclassified_packages_are_skipped(self) -> None:
        plan = self.planner.build(self.snapshot, selected=Planner.safe_packages(self.snapshot, self.db))
        reasons = {s.package: s.reason for s in plan.skipped}
        self.assertTrue(reasons["com.android.systemui"].startswith("critical"))
        self.assertEqual(reasons["com.example.unknownvendor.promo"], "unclassified")

    def test_only_safe_tier_is_preselected(self) -> None:
        plan = self.planner.build(self.snapshot)
        self.assertTrue(plan.actions)
        self.assertTrue(all(a.tier is RiskTier.SAFE for a in plan.actions))
        self.assertTrue(all(a.action is ActionKind.UNINSTALL for a in plan.actions))

    def test_caution_requires_explicit_opt_in(self) -> None:
        package = "com.transsion.dirac"  # audio tuning: caution, but no user data
        without = self.planner.build(self.snapshot, selected={package})
        self.assertFalse(any(a.package == package for a in without.actions))
        with_optin = self.planner.build(self.snapshot, selected={package}, include_caution=True)
        self.assertTrue(any(a.package == package for a in with_optin.actions))

    def test_reviewed_plan_is_downgraded_when_live_device_cannot_restore(self) -> None:
        plan = self.planner.build(
            self.snapshot, selected=Planner.safe_packages(self.snapshot, self.db)
        )
        self.assertTrue(all(a.action is ActionKind.UNINSTALL for a in plan.actions))
        Planner.enforce_capabilities(plan, {"pm_install_existing": False})
        self.assertTrue(all(a.action is ActionKind.DISABLE for a in plan.actions))
        self.assertTrue(all(a.command.startswith("pm disable-user --user 0 ") for a in plan.actions))
        self.assertTrue(any("downgraded" in warning for warning in plan.warnings))

    def test_cannot_restore_means_downgrade_to_disable(self) -> None:
        planner = Planner(self.db, {"pm_install_existing": False})
        plan = planner.build(self.snapshot, selected=Planner.safe_packages(self.snapshot, self.db))
        self.assertTrue(plan.actions)
        self.assertTrue(all(a.action is ActionKind.DISABLE for a in plan.actions))
        self.assertTrue(plan.warnings)


class CaptureFormatTests(unittest.TestCase):
    def test_real_probe_json_objects_are_supported(self) -> None:
        """`probe` writes objects; the demo fixture uses plain strings."""
        from adbtidy.models import installed_from_capture

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capture.json"
            write_json(path, {
                "device": {"serial": "ANYBRAND", "brand": "acme", "sdk": 33},
                "packages": [
                    {"package": "com.acme.bloat", "system": True},
                    {"package": "com.whatsapp", "system": False},
                ],
            })
            snapshot = snapshot_from_fixture(path)
            self.assertEqual(len(snapshot.packages), 2)
            flags = {p.package: p.system for p in snapshot.packages}
            self.assertEqual(flags, {"com.acme.bloat": True, "com.whatsapp": False})
            self.assertEqual(len(installed_from_capture({"packages": ["com.acme.bloat"]})), 1)

    def test_explicit_current_digest_overrides_stale_capture_digest(self) -> None:
        from adbtidy.probe import snapshot_from_fixture

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capture.json"
            write_json(path, {"device": {"serial": "X"}, "rulesetDigest": "old", "packages": []})
            self.assertEqual(snapshot_from_fixture(path, "current").ruleset_digest, "current")


class ExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = PackageDatabase()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def _plan(self, sim):
        snapshot = Probe(sim).capture(ruleset_digest=self.db.digest)
        selected = Planner.safe_packages(snapshot, self.db)
        return Planner(self.db, sim.capabilities(snapshot.device.serial)).build(snapshot, selected=selected)

    def test_apply_verify_restore_roundtrip(self) -> None:
        sim = SimulatorAdb.from_fixture(FIXTURE)
        plan = self._plan(sim)
        executor = Executor(sim, Path(self.temp.name) / "logs")
        log = executor.apply(plan)
        self.assertEqual(len(log.successful), len(plan.actions))

        verification = executor.verify(log, set(self.db.guard))
        self.assertTrue(verification.healthy, verification.to_dict())

        apply_json = sorted((Path(self.temp.name) / "logs").glob("apply-*.json"))[-1]
        restored = executor.restore(apply_json)
        self.assertEqual(len(restored.successful), len(plan.actions))
        for package in {a.package for a in plan.actions}:
            self.assertIn(package, sim.list_packages(sim.require_device(), "-s"))

    def test_preexisting_disabled_guard_is_not_blamed_on_this_run(self) -> None:
        sim = SimulatorAdb.from_fixture(FIXTURE)
        serial = sim.require_device()
        sim.states[serial].disabled.add("com.google.android.webview")
        executor = Executor(sim, Path(self.temp.name) / "logs")
        log = executor.apply(self._plan(sim))
        self.assertIn("com.google.android.webview", log.baseline_disabled)
        verification = executor.verify(log, set(self.db.guard))
        self.assertTrue(verification.healthy, verification.to_dict())
        self.assertTrue(any("already disabled" in n for n in verification.notes))

    def test_uninstall_failure_falls_back_to_disable(self) -> None:
        sim = FailingUninstallSimulator.from_fixture(FIXTURE)
        plan = self._plan(sim)
        executor = Executor(sim, Path(self.temp.name) / "logs")
        log = executor.apply(plan)
        self.assertTrue(log.results)
        self.assertTrue(all(r.ok for r in log.results))
        self.assertTrue(all(r.action is ActionKind.DISABLE for r in log.results))
        self.assertTrue(all(r.fallback_from == "uninstall" for r in log.results))

    def test_logs_are_valid_json_and_durable(self) -> None:
        sim = SimulatorAdb.from_fixture(FIXTURE)
        executor = Executor(sim, Path(self.temp.name) / "logs")
        executor.apply(self._plan(sim))
        jsonl = sorted((Path(self.temp.name) / "logs").glob("apply-*.jsonl"))[-1]
        summary = jsonl.with_suffix(".json")
        self.assertTrue(jsonl.exists())
        self.assertTrue(summary.exists())
        self.assertIn('"event": "start"', jsonl.read_text(encoding="utf-8"))
        self.assertIn("results", summary.read_text(encoding="utf-8"))


class CliTests(unittest.TestCase):
    def test_demo_command_succeeds_offline(self) -> None:
        from adbtidy.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["demo", "--out", tmp]), 0)
            self.assertTrue((Path(tmp) / "plan.json").exists())
            self.assertTrue((Path(tmp) / "verification.json").exists())


if __name__ == "__main__":
    unittest.main()
