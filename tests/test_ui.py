"""Headless GUI smoke tests (Qt offscreen platform).

Run with: python -m unittest discover -s tests -v
PySide6 is optional; these tests skip cleanly when it is not installed.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "data" / "demo" / "sample_device.json"

try:
    import PySide6  # noqa: F401

    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False


class PresentationTests(unittest.TestCase):
    def setUp(self) -> None:
        from adbtidy.database import PackageDatabase
        from adbtidy.models import Snapshot
        from adbtidy.probe import snapshot_from_fixture
        from adbtidy.ui.presentation import package_rows

        self.db = PackageDatabase()
        snapshot = snapshot_from_fixture(FIXTURE, self.db.digest)
        self.rows = package_rows(snapshot, self.db)
        self.by_package = {row.package: row for row in self.rows}

    def test_safe_rows_are_selected_by_default(self) -> None:
        safe = [row for row in self.rows if row.tier == "safe"]
        self.assertTrue(safe)
        self.assertTrue(all(row.selectable and row.checked_by_default for row in safe))

    def test_caution_rows_are_available_but_not_preselected(self) -> None:
        caution = [row for row in self.rows
                   if row.tier == "caution" and row.installed_by == "system"]
        self.assertTrue(caution)
        self.assertTrue(all(row.selectable and not row.checked_by_default for row in caution))

    def test_critical_unclassified_and_user_apps_are_not_selectable(self) -> None:
        for package in ["com.android.systemui", "com.example.unknownvendor.promo", "com.whatsapp"]:
            row = self.by_package[package]
            self.assertFalse(row.selectable, package)
            self.assertFalse(row.checked_by_default, package)

    def test_details_escape_html(self) -> None:
        html = self.by_package["com.transsion.batterylab"].detail_html()
        self.assertIn("<b>", html)
        self.assertNotIn("<script>", html)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_window_builds_all_four_steps(self) -> None:
        from adbtidy.ui.main import MainWindow

        window = MainWindow()
        self.assertEqual(window.stack.count(), 4)
        self.assertIn("Step 1", window.step_label.text())
        window._goto(2)
        self.assertIn("Step 3", window.step_label.text())

    def test_table_populates_from_capture_and_filters(self) -> None:
        from adbtidy.ui.main import MainWindow
        from adbtidy.probe import snapshot_from_fixture
        from adbtidy.ui.presentation import package_rows

        window = MainWindow()
        window.snapshot = snapshot_from_fixture(FIXTURE, window.db.digest)
        window.rows = package_rows(window.snapshot, window.db)
        for row in window.rows:
            window._add_row(row)
        self.assertEqual(window.table.rowCount(), len(window.rows))

        window.tier_filter.setCurrentText("safe")
        window._apply_filter()
        visible = [i for i in range(window.table.rowCount()) if not window.table.isRowHidden(i)]
        self.assertTrue(visible)
        self.assertTrue(all(window.table.item(i, 3).text() == "SAFE" for i in visible))

    def test_screenshot_can_be_rendered_offscreen(self) -> None:
        from adbtidy.ui.main import MainWindow

        window = MainWindow()
        window.show()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "window.png"
            self.assertTrue(window.grab().save(str(path)))
            self.assertGreater(path.stat().st_size, 1000)

    def test_classification_dialog_defaults_to_caution_and_owns_data(self) -> None:
        from adbtidy.database import PackageDatabase
        from adbtidy.probe import snapshot_from_fixture
        from adbtidy.ui.classify_dialog import ClassificationDialog
        from adbtidy.ui.presentation import package_rows

        db = PackageDatabase()
        rows = package_rows(snapshot_from_fixture(FIXTURE, db.digest), db)
        row = next(item for item in rows if item.tier == "unclassified")
        dialog = ClassificationDialog(row)
        values = dialog.values()
        self.assertEqual(values["risk"], "caution")
        self.assertTrue(values["ownsUserData"])

    def test_review_and_forget_unlock_then_relock_a_package(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QDialog

        from adbtidy.models import Plan, utc_now
        from adbtidy.probe import snapshot_from_fixture
        from adbtidy.ui.main import MainWindow

        package = "com.example.unknownvendor.promo"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "classifications.json"

            class AcceptedDialog:
                def __init__(self, row, parent=None):
                    self.row = row

                def exec(self):
                    return QDialog.Accepted

                def values(self):
                    return {
                        "package": self.row.package, "risk": "safe",
                        "ownsUserData": False, "name": "Demo promo",
                        "category": "ads", "description": "demo only", "notes": "",
                        "ads": True,
                    }

            with patch("adbtidy.database.classifications_path", return_value=target), \
                 patch("adbtidy.classifications.classifications_path", return_value=target), \
                 patch("adbtidy.ui.main.ClassificationDialog", AcceptedDialog):
                window = MainWindow()
                window.snapshot = snapshot_from_fixture(FIXTURE, window.db.digest)
                window._reload_rows()
                row_index = next(i for i in range(window.table.rowCount())
                                 if window.table.item(i, 1).text() == package)
                window.table.selectRow(row_index)
                window.review_selected_app()
                reviewed = next(r for r in window.rows if r.package == package)
                self.assertTrue(reviewed.selectable)
                self.assertTrue(reviewed.checked_by_default)
                # Re-sorting moves the row after reclassification.
                row_index = next(i for i in range(window.table.rowCount())
                                 if window.table.item(i, 1).text() == package)
                window.table.selectRow(row_index)
                window.forget_selected_review()
                locked = next(r for r in window.rows if r.package == package)
                self.assertFalse(locked.selectable)

    def test_auto_connect_captures_a_single_authorized_device(self) -> None:
        from unittest.mock import patch

        from adbtidy.adb import AdbError
        from adbtidy.models import DeviceInfo
        from adbtidy.ui.main import MainWindow

        class FakeAdb:
            path = "fake-adb"

            def devices(self, timeout=None):
                return [DeviceInfo("SERIAL123", state="device", model="X652A")]

        with patch.object(MainWindow, "_adb", return_value=FakeAdb()), \
             patch.object(MainWindow, "capture") as capture:
            window = MainWindow()
            window.auto_connect()
            capture.assert_called_once_with(auto=True)
            self.assertIn("Auto-connected", window.setup_status.text())
            self.assertEqual(window.devices_combo.currentData(), "SERIAL123")

    def test_auto_capture_failure_retries_without_modal_spam(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QMessageBox

        from adbtidy.ui.main import MainWindow

        with patch.object(QMessageBox, "critical") as critical:
            window = MainWindow()
            window._on_auto_capture_failed("probe failed")
            self.assertFalse(window.auto_capture_pending)
            self.assertTrue(window.auto_timer.isActive())
            self.assertIn("Retrying", window.setup_status.text())
            critical.assert_not_called()

            window._on_auto_capture_failed("probe failed")
            window._on_auto_capture_failed("probe failed")
            self.assertIn("Click Refresh", window.setup_status.text())
            critical.assert_not_called()

    def test_auto_connect_without_adb_waits_and_retries(self) -> None:
        from unittest.mock import patch

        from adbtidy.adb import AdbError
        from adbtidy.ui.main import MainWindow

        with patch.object(MainWindow, "_adb", side_effect=AdbError("adb missing")), \
             patch.object(MainWindow, "capture") as capture:
            window = MainWindow()
            window.auto_connect()
            capture.assert_not_called()
            self.assertIn("adb missing", window.setup_status.text())
            self.assertTrue(window.auto_timer.isActive())

    def test_saved_profile_prompt_offers_a_fresh_dry_run(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QMessageBox

        from adbtidy.adb import cmd_uninstall
        from adbtidy.models import ActionKind, Plan, PlannedAction, RiskTier, utc_now
        from adbtidy.probe import snapshot_from_fixture
        from adbtidy.ui.main import MainWindow

        package = "com.transsion.phonemaster"
        plan = Plan(
            serial=FIXTURE.parent.parent.name or "SIMULATOR",
            created_at=utc_now(), ruleset_digest="abc",
            actions=[PlannedAction(package, ActionKind.UNINSTALL,
                                   cmd_uninstall(package), RiskTier.SAFE, "demo")],
            skipped=[], warnings=[], stats={"actions": 1},
        )
        with patch("adbtidy.ui.main.load_profile", return_value=plan), \
             patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            window = MainWindow()
            snapshot = snapshot_from_fixture(FIXTURE, window.db.digest)
            window._on_captured(snapshot)
            self.assertEqual(window.stack.currentIndex(), 2)
            self.assertEqual([a.package for a in window.plan.actions], [package])
            self.assertIn("Auto-apply rebuilt", window.plan.to_text())


if __name__ == "__main__":
    unittest.main()
