"""Phase 3 regression tests: reviewed classifications and saved profiles."""

from __future__ import annotations

import argparse
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "data" / "demo" / "sample_device.json"
REVIEWED = "com.example.unknownvendor.promo"
GUARDED = "com.android.systemui"


class ClassificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "classifications.json"
        self.db = PackageDatabaseAt(self.path)
        self.original_digest = self.db.digest

    def snapshot(self):
        from adbtidy.probe import snapshot_from_fixture

        return snapshot_from_fixture(FIXTURE, self.db.digest)

    def test_unclassified_package_becomes_selectable_after_review(self) -> None:
        from adbtidy.classifications import save_classification
        from adbtidy.ui.presentation import package_rows

        before = {row.package: row for row in package_rows(self.snapshot(), self.db)}
        self.assertFalse(before[REVIEWED].selectable)
        self.assertEqual(before[REVIEWED].tier, "unclassified")

        save_classification({
            "package": REVIEWED, "risk": "safe", "ownsUserData": False,
            "description": "demo vendor promo service", "notes": "no user data",
        }, self.path)
        reviewed_db = PackageDatabaseAt(self.path)
        self.assertNotEqual(reviewed_db.digest, self.original_digest)
        rule = reviewed_db.rule_for(REVIEWED)
        self.assertIsNotNone(rule)
        self.assertEqual(rule.risk.value, "safe")
        self.assertEqual(rule.source, "user")

        after = {row.package: row for row in package_rows(self.snapshot(), reviewed_db)}
        self.assertTrue(after[REVIEWED].selectable)
        self.assertTrue(after[REVIEWED].checked_by_default)

    def test_data_owner_is_automatically_downgraded_to_caution(self) -> None:
        from adbtidy.classifications import normalise, save_classification

        entry = normalise({"package": REVIEWED, "risk": "safe", "ownsUserData": True})
        self.assertEqual(entry["risk"], "caution")
        save_classification({"package": REVIEWED, "risk": "safe",
                             "ownsUserData": True}, self.path)
        self.assertEqual(PackageDatabaseAt(self.path).rule_for(REVIEWED).risk.value, "caution")

    def test_guardlist_still_wins_over_a_user_review(self) -> None:
        from adbtidy.classifications import save_classification
        from adbtidy.planner import Planner

        save_classification({"package": GUARDED, "risk": "safe",
                             "ownsUserData": False}, self.path)
        db = PackageDatabaseAt(self.path)
        plan = Planner(db, {"pm_install_existing": True}).build(
            self.snapshot(), selected={GUARDED}, include_caution=True
        )
        self.assertEqual(plan.actions, [])
        self.assertTrue(any(s.package == GUARDED and "critical" in s.reason
                            for s in plan.skipped))

    def test_planner_acts_on_reviewed_package_using_current_rules(self) -> None:
        from adbtidy.classifications import save_classification
        from adbtidy.planner import Planner

        save_classification({"package": REVIEWED, "risk": "safe",
                             "ownsUserData": False}, self.path)
        db = PackageDatabaseAt(self.path)
        plan = Planner(db, {"pm_install_existing": True}).build(
            self.snapshot(), selected={REVIEWED}
        )
        self.assertEqual([a.package for a in plan.actions], [REVIEWED])
        self.assertIn("pm uninstall", plan.actions[0].command)

    def test_remove_classification_relocks_the_package(self) -> None:
        from adbtidy.classifications import remove_classification, save_classification
        from adbtidy.ui.presentation import package_rows

        save_classification({"package": REVIEWED, "risk": "safe",
                             "ownsUserData": False}, self.path)
        self.assertTrue(remove_classification(REVIEWED, self.path))
        rows = {row.package: row for row in package_rows(
            self.snapshot(), PackageDatabaseAt(self.path))}
        self.assertFalse(rows[REVIEWED].selectable)


class ProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patcher = patch("adbtidy.profiles.profiles_root", return_value=Path(self.tmp.name))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.class_patcher = patch(
            "adbtidy.database.classifications_path",
            return_value=Path(self.tmp.name) / "none.json",
        )
        self.class_patcher.start()
        self.addCleanup(self.class_patcher.stop)

    def _plan(self, package: str = REVIEWED):
        from adbtidy.adb import cmd_uninstall
        from adbtidy.models import ActionKind, Plan, PlannedAction, RiskTier, utc_now

        return Plan(
            serial="SIMULATOR", created_at=utc_now(), ruleset_digest="abc",
            actions=[PlannedAction(package, ActionKind.UNINSTALL,
                                   cmd_uninstall(package), RiskTier.SAFE,
                                   "reviewed", "Reviewed")],
            skipped=[], warnings=[], stats={"actions": 1},
        )

    def test_profile_roundtrip_and_returned_packages(self) -> None:
        from adbtidy.probe import snapshot_from_fixture
        from adbtidy.profiles import load_profile, returned_packages, save_profile

        plan = self._plan()
        saved = save_profile(plan)
        self.assertTrue(saved.exists())
        loaded = load_profile("SIMULATOR")
        self.assertEqual([a.package for a in loaded.actions], [REVIEWED])

        snapshot = snapshot_from_fixture(FIXTURE, "abc")
        self.assertEqual(returned_packages(plan, snapshot), {REVIEWED})
        snapshot.packages = [p for p in snapshot.packages if p.package != REVIEWED]
        self.assertEqual(returned_packages(plan, snapshot), set())

    def test_cli_auto_apply_dry_run_rebuilds_from_current_rules(self) -> None:
        from adbtidy import cli
        from adbtidy.profiles import save_profile

        save_profile(self._plan())
        args = argparse.Namespace(
            inventory=str(FIXTURE), serial=None, adb=None,
            log_dir=str(Path(self.tmp.name) / "logs"), confirm=False,
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.cmd_auto_apply(args)
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN ONLY", text)
        self.assertIn(REVIEWED, text)
        self.assertIn("Auto-apply rebuild", text)


class DetectionTests(unittest.TestCase):
    def test_oem_hint_is_display_only_and_generic_by_default(self) -> None:
        from adbtidy.database import detect_oem
        from adbtidy.models import DeviceInfo

        self.assertEqual(detect_oem(DeviceInfo("X", brand="Infinix", model="X652A")), "infinix")
        self.assertEqual(detect_oem(DeviceInfo("X", brand="Acme", model="M1")), "generic")


def PackageDatabaseAt(path: Path):
    from adbtidy.database import PackageDatabase

    return PackageDatabase(classifications_path_arg=path)


if __name__ == "__main__":
    unittest.main()
