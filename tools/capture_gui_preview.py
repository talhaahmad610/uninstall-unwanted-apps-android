"""Render GUI screenshots without a display (review artifact)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from adbtidy.probe import snapshot_from_fixture  # noqa: E402
from adbtidy.ui.main import MainWindow  # noqa: E402
from adbtidy.ui.presentation import package_rows  # noqa: E402

app = QApplication.instance() or QApplication([])
window = MainWindow()
window.resize(1120, 760)
window.show()
out = ROOT / "demo_output"
out.mkdir(exist_ok=True)
window.grab().save(str(out / "gui_setup.png"))

source = ROOT / "snapshots" / "infinix.json"
if source.exists():
    window.snapshot = snapshot_from_fixture(source, window.db.digest)
else:
    window.snapshot = snapshot_from_fixture(
        ROOT / "data" / "demo" / "sample_device.json", window.db.digest
    )
window.rows = package_rows(window.snapshot, window.db)
for row in window.rows:
    window._add_row(row)
window._apply_filter()
window._goto(1)
window.grab().save(str(out / "gui_packages.png"))
print("Wrote", out / "gui_setup.png", "and", out / "gui_packages.png")
