"""PySide6 desktop application.

The GUI is a thin shell over the engine: it never implements its own package
logic. Every decision comes from PackageDatabase + Planner and every device
operation goes through Adb. That is why the GUI cannot accidentally bypass a
guardlist rule that the CLI also respects.

Phase 3 additions: a human-review dialog for unclassified packages and a saved
per-device profile that can be re-applied after an OTA update or factory reset.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from adbtidy.adb import Adb, AdbError, resolve_adb_path
from adbtidy.classifications import remove_classification, save_classification
from adbtidy.database import PackageDatabase, detect_oem
from adbtidy.executor import Executor
from adbtidy.models import ActionLog, ActionResult, Plan, Snapshot
from adbtidy.paths import work_root
from adbtidy.planner import Planner
from adbtidy.probe import Probe
from adbtidy.profiles import load_profile, returned_packages, save_profile
from adbtidy.ui.classify_dialog import ClassificationDialog
from adbtidy.ui.presentation import PackageRow, package_rows
from adbtidy.ui.workers import TaskWorker

ROOT = work_root()

STYLE = """
QWidget { font-family: 'Segoe UI', 'Helvetica Neue', sans-serif; font-size: 13px; }
QMainWindow { background: #11161d; }
QWidget#central { background: #11161d; }
QLabel { color: #d7e0ea; }
QLabel#title { font-size: 21px; font-weight: 600; color: #f2f7fb; }
QLabel#sub { color: #8fa3b8; font-size: 12px; }
QGroupBox { color: #9fd8d0; font-weight: 600; border: 1px solid #283542;
            border-radius: 8px; margin-top: 12px; padding: 12px; }
QLineEdit, QComboBox, QPlainTextEdit, QTextBrowser {
    background: #18212c; color: #d7e0ea; border: 1px solid #2c3b4b; border-radius: 5px;
    padding: 6px;
}
QTableWidget { background: #18212c; color: #d7e0ea; gridline-color: #263341;
               border: 1px solid #2c3b4b; border-radius: 5px; }
QHeaderView::section { background: #202c39; color: #9fb2c5; padding: 6px; border: 0; }
QPushButton { background: #263645; color: #e7f0f8; border: 1px solid #375067;
              border-radius: 5px; padding: 8px 14px; min-width: 90px; }
QPushButton:hover { background: #304759; }
QPushButton:disabled { background: #1c242d; color: #5d6c7b; border-color: #26303a; }
QPushButton#primary { background: #16877c; border-color: #21a496; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #1a9d90; }
QPushButton#danger { background: #5d2b32; border-color: #88404a; color: #ffd9dd; }
QCheckBox { color: #d7e0ea; }
QProgressBar { border: 1px solid #2c3b4b; border-radius: 4px; background: #18212c; }
QProgressBar::chunk { background: #21a496; }
"""


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("adbtidy — no-root Android debloater")
        self.resize(1120, 760)
        self.setStyleSheet(STYLE)

        self.db = PackageDatabase()
        self.snapshot: Snapshot | None = None
        self.rows: list[PackageRow] = []
        self.plan: Plan | None = None
        self.last_apply_log: Path | None = None
        self.worker: TaskWorker | None = None
        self.auto_capture_pending = False
        self.auto_capture_failures = 0

        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("adbtidy")
        title.setObjectName("title")
        sub = QLabel("No root · no flashing · no factory reset · every action logged and reversible")
        sub.setObjectName("sub")
        header.addWidget(title)
        header.addWidget(sub, 1)
        root.addLayout(header)

        self.step_label = QLabel("Step 1 of 4 — Connect")
        self.step_label.setObjectName("sub")
        root.addWidget(self.step_label)

        self.stack = QStackedWidget()
        root.addWidget(self.stack)
        self.stack.addWidget(self._setup_page())
        self.stack.addWidget(self._packages_page())
        self.stack.addWidget(self._review_page())
        self.stack.addWidget(self._run_page())

        # Zero-configuration start: detect an already-connected phone, then
        # keep retrying while the user enables USB debugging / accepts the
        # prompt. As soon as one authorized device appears we capture its full
        # app list and land on the selection page.
        self.auto_timer = QTimer(self)
        self.auto_timer.setInterval(3000)
        self.auto_timer.timeout.connect(self.auto_connect)
        QTimer.singleShot(0, self.auto_connect)

    # ------------------------------------------------------------------ pages
    def _setup_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        group = QGroupBox("1. Prepare the phone (works with any Android brand)")
        form = QFormLayout(group)
        instructions = QLabel(
            "Settings → About phone → tap Build number 7 times. "
            "Settings → Developer options → enable USB debugging. "
            "Connect by USB, choose File transfer, then accept “Allow USB debugging” "
            "on the phone and tick “Always allow this computer”. "
            "The app detects the phone automatically and loads every installed app; "
            "you decide afterwards which ones to remove."
        )
        instructions.setWordWrap(True)
        form.addRow(instructions)

        adb_row = QHBoxLayout()
        self.adb_edit = QLineEdit()
        self.adb_edit.setPlaceholderText("Path to adb.exe (or leave blank to auto-detect)")
        try:
            self.adb_edit.setText(resolve_adb_path())
        except AdbError:
            pass
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_adb)
        adb_row.addWidget(self.adb_edit, 1)
        adb_row.addWidget(browse)
        form.addRow("ADB:", adb_row)

        devices_row = QHBoxLayout()
        self.devices_combo = QComboBox()
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_devices)
        devices_row.addWidget(self.devices_combo, 1)
        devices_row.addWidget(refresh)
        form.addRow("Devices:", devices_row)

        wifi_row = QHBoxLayout()
        self.wifi_edit = QLineEdit()
        self.wifi_edit.setPlaceholderText("192.168.1.20:5555 (Wireless debugging → Pair/Connect)")
        wifi_connect = QPushButton("Connect Wi-Fi")
        wifi_connect.clicked.connect(self._wifi_connect)
        devices_row.setContentsMargins(0, 0, 0, 0)
        wifi_row.addWidget(self.wifi_edit, 1)
        wifi_row.addWidget(wifi_connect)
        form.addRow("Wi-Fi:", wifi_row)

        self.setup_status = QLabel("Checking ADB…")
        self.setup_status.setWordWrap(True)
        form.addRow("Status:", self.setup_status)
        layout.addWidget(group)

        capture = QPushButton("Capture read-only inventory →")
        capture.setObjectName("primary")
        capture.clicked.connect(self.capture)
        layout.addWidget(capture, 0, Qt.AlignRight)
        layout.addStretch(1)
        return page

    def _packages_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        controls = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search package, name or category…")
        self.search_edit.textChanged.connect(self._apply_filter)
        self.tier_filter = QComboBox()
        self.tier_filter.addItems(["All tiers", "safe", "caution", "critical", "unclassified"])
        self.tier_filter.currentTextChanged.connect(self._apply_filter)
        controls.addWidget(self.search_edit, 1)
        controls.addWidget(self.tier_filter)
        layout.addLayout(controls)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["Select", "Package", "Name", "Tier", "Category", "Ads", "Data", "Source"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._show_details)
        self.table.itemChanged.connect(self._on_item_changed)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(1, QHeaderView.Stretch)
        header_view.setSectionResizeMode(2, QHeaderView.Stretch)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        layout.addWidget(self.table, 1)

        self.details = QTextBrowser()
        self.details.setMaximumHeight(150)
        layout.addWidget(self.details)

        buttons = QHBoxLayout()
        back = QPushButton("← Back")
        back.clicked.connect(lambda: self._goto(0))
        review_app = QPushButton("Review app…")
        review_app.setToolTip("Manually classify an unclassified preinstalled app")
        review_app.clicked.connect(self.review_selected_app)
        forget = QPushButton("Forget review")
        forget.setToolTip("Remove your own classification for the selected app")
        forget.clicked.connect(self.forget_selected_review)
        review = QPushButton("Review selection →")
        review.setObjectName("primary")
        review.clicked.connect(self.build_plan)
        buttons.addWidget(back)
        buttons.addWidget(review_app)
        buttons.addWidget(forget)
        buttons.addStretch(1)
        buttons.addWidget(review)
        layout.addLayout(buttons)
        return page

    def _review_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Dry run — nothing has been executed. These are the exact commands."))

        self.plan_view = QPlainTextEdit()
        self.plan_view.setReadOnly(True)
        layout.addWidget(self.plan_view, 1)

        warning = QLabel(
            "⚠ An uninstall deletes this app’s data for user 0 and is reversible as an app, "
            "but NOT as old data. A factory reset or some OTA updates restore the app; "
            "this tool re-applies your saved profile after reconnect. Back up anything you need first."
        )
        warning.setWordWrap(True)
        warning.setStyleSheet("color: #f0c674;")
        layout.addWidget(warning)

        self.review_check = QCheckBox("I reviewed the exact commands above.")
        self.backup_check = QCheckBox("I understand app data is deleted and I made a backup if needed.")
        layout.addWidget(self.review_check)
        layout.addWidget(self.backup_check)

        buttons = QHBoxLayout()
        back = QPushButton("← Back")
        back.clicked.connect(lambda: self._goto(1))
        apply = QPushButton("Apply with --confirm equivalent")
        apply.setObjectName("danger")
        apply.clicked.connect(self.apply_plan)
        buttons.addWidget(back)
        buttons.addStretch(1)
        buttons.addWidget(apply)
        layout.addLayout(buttons)
        return page

    def _run_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Execution log (saved to logs/ as JSONL + JSON)"))
        self.run_log = QPlainTextEdit()
        self.run_log.setReadOnly(True)
        layout.addWidget(self.run_log, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.verify_label = QLabel("")
        self.verify_label.setWordWrap(True)
        layout.addWidget(self.verify_label)

        buttons = QHBoxLayout()
        back = QPushButton("← Packages")
        back.clicked.connect(lambda: self._goto(1))
        save = QPushButton("Save log as…")
        save.clicked.connect(self._save_log)
        restore = QPushButton("Restore all changes")
        restore.setObjectName("danger")
        restore.clicked.connect(self.restore)
        buttons.addWidget(back)
        buttons.addWidget(save)
        buttons.addStretch(1)
        buttons.addWidget(restore)
        layout.addLayout(buttons)
        return page

    # ------------------------------------------------------------------ helpers
    def _goto(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.step_label.setText(f"Step {index + 1} of 4 — " +
                                ["Connect", "Select packages", "Review dry run", "Execute"][index])

    def _adb(self) -> Adb:
        return Adb(self.adb_edit.text().strip() or None)

    def _serial(self) -> str | None:
        return self.devices_combo.currentData() or None

    def _browse_adb(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Locate adb.exe", "", "adb (adb.exe adb)")
        if path:
            self.adb_edit.setText(path)
            self.refresh_devices()

    def refresh_devices(self) -> None:
        """Manual Refresh uses the same auto-detection path as startup."""
        self.auto_connect()

    def auto_connect(self) -> None:
        """Find an authorized device and immediately load its full app list."""
        try:
            adb = self._adb()
        except AdbError as exc:
            self.setup_status.setText(str(exc))
            if not self.auto_timer.isActive():
                self.auto_timer.start()
            return
        if not self.adb_edit.text().strip():
            self.adb_edit.setText(adb.path)

        try:
            devices = adb.devices(timeout=5)
        except Exception as exc:  # noqa: BLE001
            self.setup_status.setText(f"ADB error: {exc}")
            if not self.auto_timer.isActive():
                self.auto_timer.start()
            return

        ready = [device.serial for device in devices if device.state == "device"]
        self.devices_combo.clear()
        for device in devices:
            marker = "✓" if device.state == "device" else "!"
            label = f"{marker} {device.serial}  {device.model or device.state}"
            self.devices_combo.addItem(label, device.serial if device.state == "device" else None)

        if not devices:
            self.setup_status.setText(
                "Waiting for a phone… Connect by USB and accept “Allow USB debugging”. "
                "Retrying automatically. adb: " + (self.adb_edit.text() or "auto")
            )
            if not self.auto_timer.isActive():
                self.auto_timer.start()
            return
        if not ready:
            self.setup_status.setText(
                "Phone found but not authorized yet — accept the USB debugging prompt. Retrying…"
            )
            if not self.auto_timer.isActive():
                self.auto_timer.start()
            return
        if len(ready) > 1:
            self.setup_status.setText(
                f"{len(ready)} phones ready — choose one above and click Capture read-only inventory."
            )
            return

        serial = ready[0]
        if self.snapshot is not None:
            self.setup_status.setText(
                f"Connected to {serial} · {len(self.snapshot.packages)} apps loaded — "
                "choose which ones to remove on the next page."
            )
            if self.auto_timer.isActive():
                self.auto_timer.stop()
            return
        self.setup_status.setText(f"Auto-connected to {serial} — reading all installed apps…")
        if not self.auto_capture_pending:
            self.auto_capture_pending = True
            self.capture(auto=True)

    def _wifi_connect(self) -> None:
        address = self.wifi_edit.text().strip()
        if not address:
            return
        try:
            ok, message = self._adb().connect(address)
            self.setup_status.setText(f"Wi-Fi {'connected' if ok else 'failed'}: {message}")
            self.refresh_devices()
        except Exception as exc:  # noqa: BLE001
            self.setup_status.setText(f"Wi-Fi error: {exc}")

    def _start(self, task, on_success, on_message=None, on_failure=None) -> None:
        self.worker = TaskWorker(task)
        self.worker.succeeded.connect(on_success)
        self.worker.failed.connect(on_failure or self._on_failed)
        if on_message:
            self.worker.message.connect(on_message)
        self.progress.show()
        self.worker.start()

    def _on_failed(self, message: str) -> None:
        self.progress.hide()
        QMessageBox.critical(self, "Error", message)
        self.run_log.append(f"ERROR: {message}")

    def _on_auto_capture_failed(self, message: str) -> None:
        """Auto-capture failures are status-only: no modal spam, bounded retries."""
        self.progress.hide()
        self.auto_capture_pending = False
        self.auto_capture_failures += 1
        if self.auto_capture_failures >= 3:
            self.setup_status.setText(
                f"Could not read the app list ({message}). Click Refresh to try again."
            )
            return
        self.setup_status.setText(
            f"Reading the app list failed ({message}). Retrying automatically…"
        )
        if not self.auto_timer.isActive():
            self.auto_timer.start()

    def capture(self, auto: bool = False) -> None:
        serial = self._serial()
        if not serial:
            if not auto:
                QMessageBox.warning(self, "No device", "Connect and authorize a device first.")
            return
        adb = self._adb()
        digest = self.db.digest
        if not auto:
            self.auto_capture_failures = 0
        self._start(
            lambda say: (say("Reading device properties…"),
                         Probe(adb).capture(serial, ruleset_digest=digest, adb_path=adb.path))[1],
            self._on_captured,
            lambda text: self.setup_status.setText(text),
            self._on_auto_capture_failed if auto else None,
        )

    def _on_captured(self, snapshot: Snapshot) -> None:
        self.progress.hide()
        self.auto_capture_pending = False
        self.auto_capture_failures = 0
        if self.auto_timer.isActive():
            self.auto_timer.stop()
        self.snapshot = snapshot
        self._reload_rows()
        self.setup_status.setText(
            f"Captured {len(snapshot.packages)} packages on {snapshot.device.brand} "
            f"{snapshot.device.model} (Android {snapshot.device.release}, SDK {snapshot.device.sdk}) "
            f"· OEM hint: {detect_oem(snapshot.device)}"
        )
        self._goto(1)
        self._check_profile(snapshot)

    def _reload_rows(self) -> None:
        """Rebuild the table after a classification changes the rule layers."""
        if self.snapshot is None:
            return
        self.rows = package_rows(self.snapshot, self.db)
        self.table.setRowCount(0)
        for row in self.rows:
            self._add_row(row)
        self._apply_filter()

    def _check_profile(self, snapshot: Snapshot) -> None:
        """Offer to re-apply a saved profile after OTA / factory reset."""
        profile = load_profile(snapshot.device.serial)
        if profile is None:
            return
        returned = returned_packages(profile, snapshot)
        if not returned:
            self.setup_status.setText(
                self.setup_status.text()
                + f" · saved profile for {snapshot.device.serial} is still intact"
            )
            return
        answer = QMessageBox.question(
            self,
            "Saved profile — apps returned",
            f"{len(returned)} app(s) from your saved profile are installed again. "
            "This usually means an OTA update or factory reset restored them.\n\n"
            "Re-apply from CURRENT rules (recommended)? You will see the dry run first.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer == QMessageBox.Yes:
            self._offer_auto_apply(snapshot, returned)

    def _offer_auto_apply(self, snapshot: Snapshot, returned: set[str]) -> None:
        capabilities = {"pm_install_existing": True}
        try:
            capabilities = self._adb().capabilities(snapshot.device.serial)
        except Exception:  # offline review is still allowed
            pass
        plan = Planner(self.db, capabilities).build(
            snapshot, selected=returned, include_caution=True
        )
        plan.ruleset_digest = self.db.digest
        plan.warnings.append(
            "Auto-apply rebuilt from saved profile; apps returned after OTA/reset."
        )
        if not capabilities.get("pm_install_existing", False):
            Planner.enforce_capabilities(plan, capabilities)
        self.plan = plan
        self.plan_view.setPlainText(plan.to_text())
        self._goto(2)

    def _selected_package(self) -> str | None:
        selected = self.table.selectedItems()
        if not selected:
            return None
        return self.table.item(selected[0].row(), 0).data(Qt.UserRole + 1)

    def review_selected_app(self) -> None:
        package = self._selected_package()
        if not package:
            QMessageBox.information(self, "Select a row", "Click an app row first.")
            return
        row = next((item for item in self.rows if item.package == package), None)
        if row is None:
            return
        guard = self.db.guard_reason(package)
        if guard:
            QMessageBox.warning(self, "Cannot review", f"{package} is guardlisted: {guard}")
            return
        if row.installed_by != "system":
            QMessageBox.warning(self, "Cannot review",
                                f"{package} was installed by you, so it is outside this tool's scope.")
            return
        dialog = ClassificationDialog(row, self)
        if dialog.exec() != QDialog.Accepted:
            return
        entry = dialog.values()
        entry["package"] = package
        save_classification(entry)
        # A reviewed rule changes the digest: reload everything from disk.
        self.db = PackageDatabase()
        self._reload_rows()
        self.setup_status.setText(
            f"Reviewed {package}: {entry['risk']}. The table was rebuilt; check your selection again."
        )

    def forget_selected_review(self) -> None:
        package = self._selected_package()
        if not package:
            QMessageBox.information(self, "Select a row", "Click an app row first.")
            return
        if remove_classification(package):
            self.db = PackageDatabase()
            self._reload_rows()
            self.setup_status.setText(f"Removed your review for {package}. The table was rebuilt.")
        else:
            QMessageBox.information(self, "No review", f"You had no saved review for {package}.")

    def _add_row(self, row: PackageRow) -> None:
        index = self.table.rowCount()
        self.table.insertRow(index)
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
        check.setCheckState(Qt.Checked if row.checked_by_default else Qt.Unchecked)
        check.setData(Qt.UserRole, False)  # becomes True when user edits it
        self.table.setItem(index, 0, check)
        values = [row.package, row.name, row.tier.upper(), row.category,
                  "yes" if row.ads else "", "yes" if row.owns_user_data else "", row.source]
        for column, value in enumerate(values, start=1):
            item = QTableWidgetItem(value)
            item.setData(Qt.UserRole, row.selectable)
            if not row.selectable:
                item.setForeground(Qt.darkGray)
            if column == 3:
                colors = {"SAFE": "#8ce0c9", "CAUTION": "#f0c674",
                          "CRITICAL": "#f28b94", "UNCLASSIFIED": "#8fa3b8"}
                item.setForeground(QColor(colors.get(row.tier.upper(), "#d7e0ea")))
                item.setToolTip(row.tier)
            self.table.setItem(index, column, item)
        self.table.item(index, 0).setFlags(
            Qt.ItemIsUserCheckable | (Qt.ItemIsEnabled if row.selectable else Qt.NoItemFlags)
        )
        self.table.item(index, 0).setData(Qt.UserRole + 1, row.package)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 0 and item.data(Qt.UserRole) is False:
            item.setData(Qt.UserRole, True)

    def _apply_filter(self) -> None:
        text = self.search_edit.text().strip().lower()
        tier = self.tier_filter.currentText()
        for index in range(self.table.rowCount()):
            package = self.table.item(index, 1).text()
            name = self.table.item(index, 2).text()
            category = self.table.item(index, 4).text()
            row_tier = self.table.item(index, 3).text().lower()
            visible = (not text or text in package.lower() or text in name.lower()
                       or text in category.lower()) and (tier == "All tiers" or row_tier == tier)
            self.table.setRowHidden(index, not visible)

    def _show_details(self) -> None:
        selected = self.table.selectedItems()
        if not selected:
            return
        package = self.table.item(selected[0].row(), 0).data(Qt.UserRole + 1)
        if not package:
            return
        row = next((r for r in self.rows if r.package == package), None)
        if row:
            self.details.setHtml(row.detail_html())

    def build_plan(self) -> None:
        if self.snapshot is None:
            return
        selected: set[str] = set()
        has_caution = False
        for index in range(self.table.rowCount()):
            check = self.table.item(index, 0)
            if check is not None and check.checkState() == Qt.Checked:
                selected.add(check.data(Qt.UserRole + 1))
                if self.table.item(index, 3).text().lower() == "caution":
                    has_caution = True
        if not selected:
            QMessageBox.information(self, "Nothing selected", "Tick at least one package first.")
            return

        capabilities = {"pm_install_existing": True}
        try:
            capabilities = self._adb().capabilities(self._serial() or self.snapshot.device.serial)
        except Exception:  # offline review is still allowed
            pass
        self.plan = Planner(self.db, capabilities).build(
            self.snapshot, selected=selected, include_caution=has_caution
        )
        self.plan.ruleset_digest = self.db.digest
        if not capabilities.get("pm_install_existing", False):
            Planner.enforce_capabilities(self.plan, capabilities)
        self.plan_view.setPlainText(self.plan.to_text())
        self._goto(2)

    def apply_plan(self) -> None:
        if self.plan is None:
            return
        if not (self.review_check.isChecked() and self.backup_check.isChecked()):
            QMessageBox.warning(self, "Review required",
                                "Tick both confirmations before applying.")
            return
        answer = QMessageBox.question(
            self, "Final confirmation",
            f"Uninstall {len(self.plan.actions)} preinstalled app(s) and their data for user 0? "
            "The phone may briefly be busy. Every action will be logged.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        self.run_log.clear()
        self.verify_label.setText("")
        adb = self._adb()
        serial = self._serial() or self.plan.serial
        plan = self.plan
        log_dir = ROOT / "logs"
        db = self.db

        def task(say) -> dict:
            say(f"Connected to {serial}. Re-checking capabilities…")
            capabilities = adb.capabilities(serial)
            Planner.enforce_capabilities(plan, capabilities)
            for warning in plan.warnings:
                say(f"WARNING: {warning}")
            executor = Executor(adb, log_dir)

            def report(result: ActionResult) -> None:
                mark = "OK  " if result.ok else "FAIL"
                extra = f" (fell back from {result.fallback_from})" if result.fallback_from else ""
                say(f"{mark} [{result.action.value}] {result.package}{extra}")

            apply_log = executor.apply(plan, progress_callback=report)
            say("Verifying device state…")
            verification = executor.verify(apply_log, set(db.guard))
            # Saved per-device so a reconnect after OTA/factory reset can offer
            # a fresh, safety-checked re-apply.
            profile = save_profile(plan)
            return {"log": apply_log, "verification": verification,
                    "log_path": executor.last_log_path, "profile": profile}

        self._start(task, self._on_applied)

    def _on_applied(self, payload: dict) -> None:
        self.progress.hide()
        log: ActionLog = payload["log"]
        verification = payload["verification"]
        self.last_apply_log = payload["log_path"]
        self.run_log.append(f"Finished: {len(log.successful)}/{len(log.results)} successful")
        self.run_log.append(f"Log: {self.last_apply_log}")
        self.run_log.append(f"Profile: {payload['profile']}")
        healthy = verification.healthy
        self.verify_label.setText(
            ("✓ Verification healthy" if healthy else "⚠ Verification found problems — restore now")
            + f" · device responsive: {verification.deviceResponsive}"
            + f" · guard violations: {len(verification.guard_violations)}"
            + f" · unexpected disabled: {len(verification.unexpected_disabled)}"
        )
        self._goto(3)
        if not healthy:
            QMessageBox.warning(self, "Verification problem",
                                "Check the log. Restore all changes if anything looks wrong.")

    def restore(self) -> None:
        if self.last_apply_log is None or not self.last_apply_log.exists():
            QMessageBox.information(self, "No log", "Apply something in this session first.")
            return
        answer = QMessageBox.question(
            self, "Restore", "Reinstall/re-enable every successfully changed package? "
            "Old app data is not restored.", QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        adb = self._adb()
        serial = self._serial() or ""
        log_path = self.last_apply_log

        def task(say) -> ActionLog:
            executor = Executor(adb, ROOT / "logs")

            def report(result: ActionResult) -> None:
                say(f"{'OK  ' if result.ok else 'FAIL'} [restore] {result.package}: {result.command}")

            return executor.restore(log_path, serial=serial or None, progress_callback=report)

        self._start(task, self._on_restored)

    def _on_restored(self, log: ActionLog) -> None:
        self.progress.hide()
        self.run_log.append(f"Restored {len(log.successful)}/{len(log.results)} package(s)")
        self.verify_label.setText("Restore finished — check the log above.")

    def _save_log(self) -> None:
        if self.last_apply_log is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save log", "", "JSON (*.json)")
        if path:
            Path(path).write_text(
                self.last_apply_log.read_text(encoding="utf-8"), encoding="utf-8"
            )


def main(argv: list[str] | None = None) -> int:
    app = QApplication(argv or sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
