"""User-reviewed classification store (Phase 3).

This is deliberately separate from the vendored upstream catalog and from
`overrides.json`: it is user-owned, machine-local data. A package becomes
selectable only after a human has reviewed it and written a record here. The
guardlist is still applied afterwards, so a classification can never re-enable
a critical package.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .models import utc_now, validate_package
from .paths import classifications_path
from .reports import read_json, write_json

ALLOWED_RISK = {"safe", "caution"}
FIELDS = ("package", "name", "category", "risk", "action", "ownsUserData",
          "ads", "description", "notes", "reviewedAt", "source")


def load_classifications(path: Path | str | None = None) -> list[dict[str, Any]]:
    target = Path(path or classifications_path())
    if not target.exists():
        return []
    payload = read_json(target)
    entries = payload.get("classifications", []) if isinstance(payload, dict) else payload
    return [entry for entry in entries if isinstance(entry, dict)]


def save_classification(
    entry: dict[str, Any], path: Path | str | None = None
) -> Path:
    """Insert or replace one reviewed classification, keyed by package."""
    package = validate_package(str(entry["package"]))
    records = []
    for item in load_classifications(path):
        try:
            if validate_package(str(item.get("package", ""))) != package:
                records.append(item)
        except ValueError:
            continue
    clean = normalise({**entry, "package": package, "reviewedAt": utc_now(), "source": "user"})
    records.append(clean)
    target = Path(path or classifications_path())
    write_json(target, {"schemaVersion": 1, "classifications": records})
    return target


def remove_classification(package: str, path: Path | str | None = None) -> bool:
    package = validate_package(package)
    records = load_classifications(path)
    kept = []
    for item in records:
        try:
            if validate_package(str(item.get("package", ""))) != package:
                kept.append(item)
        except ValueError:
            continue
    if len(kept) == len(records):
        return False
    target = Path(path or classifications_path())
    write_json(target, {"schemaVersion": 1, "classifications": kept})
    return True


def normalise(entry: dict[str, Any]) -> dict[str, Any]:
    """Enforce invariants before a user record can affect planning."""
    result = {key: value for key, value in entry.items() if key in FIELDS}
    package = validate_package(str(result["package"]))
    risk = str(result.get("risk", "caution")).lower()
    if risk not in ALLOWED_RISK:
        # Critical is never user-assignable; the guardlist owns that decision.
        risk = "caution"
    owns_data = bool(result.get("ownsUserData", True))
    notes = str(result.get("notes", ""))
    if risk == "safe" and owns_data:
        risk = "caution"
        notes = (notes + " | " if notes else "") + "Downgraded: package owns user data"
    result.update({
        "package": package,
        "risk": risk,
        "action": "uninstall",
        "ownsUserData": owns_data,
        "notes": notes,
        "source": "user",
    })
    return result


def safe_filename(serial: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", serial) or "unknown"
