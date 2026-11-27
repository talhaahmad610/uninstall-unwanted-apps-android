"""Per-device profiles for OTA / factory-reset recovery (Phase 3).

A profile is simply the reviewed plan that was successfully applied on one
serial. If the same device reconnects with some of those packages present
again, we rebuild a fresh plan from the *current* rules and re-apply only the
returned packages. We never blindly replay an old command string.
"""

from __future__ import annotations

from pathlib import Path

from .classifications import safe_filename
from .models import Plan, Snapshot
from .paths import profiles_root
from .reports import write_json


def profile_path(serial: str) -> Path:
    return profiles_root() / f"{safe_filename(serial)}.json"


def save_profile(plan: Plan) -> Path:
    target = profile_path(plan.serial)
    write_json(target, plan.to_dict())
    return target


def load_profile(serial: str) -> Plan | None:
    path = profile_path(serial)
    if not path.exists():
        return None
    from .reports import read_json

    return Plan.from_dict(read_json(path))


def returned_packages(plan: Plan, snapshot: Snapshot) -> set[str]:
    """Packages from a saved profile that are installed again right now.

    Only UNINSTALL actions are considered: a disable action's state cannot be
    inferred from `pm list packages`, so it is left to manual review.
    """
    from .models import ActionKind

    installed = {item.package for item in snapshot.packages}
    return {
        action.package
        for action in plan.actions
        if action.action is ActionKind.UNINSTALL and action.package in installed
    }
