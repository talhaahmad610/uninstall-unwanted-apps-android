"""Dialog for a human-reviewed package classification.

The dialog never writes to the curated dataset. It only collects a signed-off
judgement that is stored in user_data/classifications.json, which the database
loads as its last rule layer (before the guardlist, which still wins).
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from .presentation import PackageRow


class ClassificationDialog(QDialog):
    def __init__(self, row: PackageRow, parent: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Review {row.package}")
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        note = QLabel(
            "You are confirming that this preinstalled app is safe to remove. "
            "An uninstall deletes its data for this user. If it stores photos, "
            "messages, notes or credentials, leave “owns user data” ticked — "
            "the tool will downgrade it to CAUTION automatically."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        form = QFormLayout()
        self.name = QLineEdit(row.name if row.name != row.package else "")
        self.name.setPlaceholderText("Friendly name")
        form.addRow("Name:", self.name)

        self.category = QLineEdit(row.category if row.category != "-" else "reviewed")
        form.addRow("Category:", self.category)

        self.risk = QComboBox()
        self.risk.addItem("CAUTION — you must tick it manually", "caution")
        self.risk.addItem("SAFE — pre-ticked, only if no user data", "safe")
        form.addRow("Risk tier:", self.risk)

        self.owns_data = QCheckBox("This app stores user data (photos, chats, notes, accounts)")
        # Fail safe: an unreviewed package is assumed to own data until a human
        # explicitly unticks this box.
        self.owns_data.setChecked(not row.source == "user" or row.owns_user_data)
        form.addRow(self.owns_data)

        self.ads = QCheckBox("This app shows ads / telemetry")
        self.ads.setChecked(row.ads)
        form.addRow(self.ads)

        self.description = QPlainTextEdit(row.reason or "")
        self.description.setFixedHeight(70)
        form.addRow("Why remove it:", self.description)

        self.notes = QPlainTextEdit(row.notes or "")
        self.notes.setFixedHeight(70)
        form.addRow("Notes / what may break:", self.notes)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save review")
        save.setObjectName("primary")
        save.clicked.connect(self.accept)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def values(self) -> dict[str, Any]:
        return {
            "package": "",  # filled in by the caller from the selected row
            "name": self.name.text().strip(),
            "category": self.category.text().strip() or "reviewed",
            "risk": self.risk.currentData() or "caution",
            "ownsUserData": self.owns_data.isChecked(),
            "ads": self.ads.isChecked(),
            "description": self.description.toPlainText().strip(),
            "notes": self.notes.toPlainText().strip(),
        }
