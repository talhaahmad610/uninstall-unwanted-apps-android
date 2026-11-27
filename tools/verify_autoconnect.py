"""Verify the GUI auto-connect flow against a real connected device (offscreen).

Usage:
    python tools/verify_autoconnect.py

It starts the same MainWindow the user sees, lets auto_connect() detect the
phone, waits for the background capture worker, and asserts that the app table
shows every installed package. No device changes are made.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from adbtidy.ui.main import MainWindow  # noqa: E402

app = QApplication.instance() or QApplication([])


def no_question(*_args, **_kwargs):
    return QMessageBox.No


with patch.object(QMessageBox, "question", side_effect=no_question), \
     patch.object(QMessageBox, "critical", side_effect=lambda *a, **k: print("ERROR:", a[-1])):
    window = MainWindow()
    window.show()
    window.auto_connect()

    deadline = time.time() + 60
    while window.snapshot is None and time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.05)
    QCoreApplication.processEvents()

    if window.snapshot is None:
        print("FAILED: no snapshot captured. Status:", window.setup_status.text())
        sys.exit(1)

    out = ROOT / "demo_output"
    out.mkdir(exist_ok=True)
    window.grab().save(str(out / "gui_autoconnect.png"))
    print("Auto-connected:", window.setup_status.text())
    print("Apps in table:", window.table.rowCount())
    print("Current step:", window.step_label.text())
    print("Screenshot:", out / "gui_autoconnect.png")
    if window.table.rowCount() != len(window.snapshot.packages):
        print("FAILED: table row count does not match captured package count")
        sys.exit(1)
    if window.stack.currentIndex() != 1:
        print("FAILED: did not land on the package selection page")
        sys.exit(1)
