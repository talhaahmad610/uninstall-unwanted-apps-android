"""Location helpers that work both from source and from a PyInstaller bundle."""

from __future__ import annotations

import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))


def data_root() -> Path:
    """Read-only curated data shipped with the app."""
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS")) / "data"
    return Path(__file__).resolve().parent.parent / "data"


def work_root() -> Path:
    """Writable directory for logs, profiles and captures."""
    if FROZEN:
        return Path(sys.executable).resolve().parent / "adbtidy-data"
    return Path(__file__).resolve().parent.parent


def classifications_path() -> Path:
    """User-reviewed classifications (never shipped, never auto-generated)."""
    return work_root() / "user_data" / "classifications.json"


def profiles_root() -> Path:
    """Per-device saved profiles used for OTA / factory-reset re-apply."""
    return work_root() / "profiles"
