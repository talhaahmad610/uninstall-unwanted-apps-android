"""Data contracts shared by every layer of the tool.

Nothing in this module talks to a device. Keeping the contracts pure makes it
possible to run the whole engine against the in-memory simulator in tests.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Iterable

# Android application IDs: alphanumeric segments separated by dots.
# This whitelist is a security boundary: every package name is checked here
# before it is interpolated into an adb shell command.
PACKAGE_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$")


def validate_package(package: str) -> str:
    if not isinstance(package, str) or not PACKAGE_RE.fullmatch(package):
        raise ValueError(f"Invalid Android package name: {package!r}")
    return package


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RiskTier(str, Enum):
    SAFE = "safe"
    CAUTION = "caution"
    CRITICAL = "critical"


class ActionKind(str, Enum):
    UNINSTALL = "uninstall"
    DISABLE = "disable"
    NONE = "none"
    RESTORE = "restore"  # only used in restore logs; the real verb is in `command`


@dataclass(frozen=True)
class PackageRule:
    """One row of the curated database."""

    package: str
    name: str
    category: str
    risk: RiskTier
    action: ActionKind
    owns_user_data: bool
    description: str
    source: str
    source_removal: str = ""
    breaks: tuple[str, ...] = ()
    ads: bool = False
    oem: tuple[str, ...] = ()
    notes: str = ""
    min_sdk: int | None = None
    max_sdk: int | None = None

    def __post_init__(self) -> None:
        validate_package(self.package)
        # Invariant: a package that may hold user data can never be in the
        # pre-selected tier. The planner also enforces this independently.
        if self.risk is RiskTier.SAFE and self.owns_user_data:
            raise ValueError(
                f"{self.package}: SAFE tier requires owns_user_data=False"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "name": self.name,
            "category": self.category,
            "risk": self.risk.value,
            "action": self.action.value,
            "ownsUserData": self.owns_user_data,
            "description": self.description,
            "source": self.source,
            "sourceRemoval": self.source_removal,
            "breaks": list(self.breaks),
            "ads": self.ads,
            "oem": list(self.oem),
            "notes": self.notes,
            "minSdk": self.min_sdk,
            "maxSdk": self.max_sdk,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PackageRule":
        return cls(
            package=validate_package(data["package"]),
            name=str(data.get("name", data["package"])),
            category=str(data.get("category", "uncategorized")),
            risk=RiskTier(str(data.get("risk", "caution"))),
            action=ActionKind(str(data.get("action", "disable"))),
            owns_user_data=bool(data.get("ownsUserData", True)),
            description=str(data.get("description", "")),
            source=str(data.get("source", "unknown")),
            source_removal=str(data.get("sourceRemoval", "")),
            breaks=tuple(str(x) for x in data.get("breaks", [])),
            ads=bool(data.get("ads", False)),
            oem=tuple(str(x) for x in data.get("oem", [])),
            notes=str(data.get("notes", "")),
            min_sdk=data.get("minSdk"),
            max_sdk=data.get("maxSdk"),
        )


@dataclass
class DeviceInfo:
    serial: str
    brand: str = ""
    manufacturer: str = ""
    model: str = ""
    release: str = ""
    sdk: int = 0
    state: str = "device"
    properties: dict[str, str] = field(default_factory=dict)

    def oem_tokens(self) -> set[str]:
        """Lowercase tokens used for display-only OEM hints."""
        return {
            token.lower()
            for value in (self.brand, self.manufacturer, self.model, self.properties.get("ro.product.name", ""))
            for token in re.split(r"[^A-Za-z0-9]+", value)
            if token
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "serial": self.serial,
            "brand": self.brand,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "release": self.release,
            "sdk": self.sdk,
            "state": self.state,
            "properties": dict(self.properties),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DeviceInfo":
        return cls(
            serial=str(data.get("serial", "")),
            brand=str(data.get("brand", "")),
            manufacturer=str(data.get("manufacturer", "")),
            model=str(data.get("model", "")),
            release=str(data.get("release", "")),
            sdk=int(data.get("sdk", 0) or 0),
            state=str(data.get("state", "device")),
            properties={str(k): str(v) for k, v in data.get("properties", {}).items()},
        )


@dataclass
class InstalledPackage:
    package: str
    system: bool = False

    def __post_init__(self) -> None:
        validate_package(self.package)

    def to_dict(self) -> dict[str, Any]:
        return {"package": self.package, "system": self.system}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InstalledPackage":
        return cls(package=validate_package(data["package"]), system=bool(data.get("system", False)))

    @classmethod
    def from_fixture_list(cls, entries: Iterable[Any]) -> list["InstalledPackage"]:
        """Accept both real snapshot objects and simple string lists."""
        result: list["InstalledPackage"] = []
        for entry in entries:
            if isinstance(entry, dict):
                result.append(cls.from_dict(entry))
            else:
                result.append(cls(package=validate_package(str(entry)), system=True))
        return result


def installed_from_capture(data: dict[str, Any]) -> list[InstalledPackage]:
    """Normalise any captured inventory into InstalledPackage objects.

    Real `probe` output stores ``[{"package": ..., "system": ...}]``; the demo
    fixture uses plain strings plus an optional ``userPackages`` list. Both
    must work with the same planning code path.
    """
    packages = InstalledPackage.from_fixture_list(data.get("packages", []))
    user = {validate_package(str(p)) for p in data.get("userPackages", [])}
    for item in packages:
        if item.package in user:
            item.system = False
    known = {item.package for item in packages}
    packages += [InstalledPackage(p, False) for p in sorted(user - known)]
    return packages


@dataclass
class Snapshot:
    """Immutable inventory of one device at one point in time."""

    device: DeviceInfo
    packages: list[InstalledPackage]
    captured_at: str = field(default_factory=utc_now)
    ruleset_digest: str = ""
    adb_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "device": self.device.to_dict(),
            "packages": [p.to_dict() for p in self.packages],
            "capturedAt": self.captured_at,
            "rulesetDigest": self.ruleset_digest,
            "adbPath": self.adb_path,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Snapshot":
        return cls(
            device=DeviceInfo.from_dict(data["device"]),
            packages=[InstalledPackage.from_dict(p) for p in data.get("packages", [])],
            captured_at=str(data.get("capturedAt", utc_now())),
            ruleset_digest=str(data.get("rulesetDigest", "")),
            adb_path=str(data.get("adbPath", "")),
        )


@dataclass
class PlannedAction:
    package: str
    action: ActionKind
    command: str          # adb shell argument, e.g. "pm uninstall --user 0 ..."
    tier: RiskTier
    reason: str
    name: str = ""
    ads: bool = False
    owns_user_data: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "action": self.action.value,
            "command": self.command,
            "tier": self.tier.value,
            "reason": self.reason,
            "name": self.name,
            "ads": self.ads,
            "ownsUserData": self.owns_user_data,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlannedAction":
        return cls(
            package=validate_package(data["package"]),
            action=ActionKind(str(data["action"])),
            command=str(data["command"]),
            tier=RiskTier(str(data.get("tier", "caution"))),
            reason=str(data.get("reason", "")),
            name=str(data.get("name", "")),
            ads=bool(data.get("ads", False)),
            owns_user_data=bool(data.get("ownsUserData", False)),
        )


@dataclass
class SkippedPackage:
    package: str
    reason: str
    tier: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"package": self.package, "reason": self.reason, "tier": self.tier}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SkippedPackage":
        return cls(
            package=validate_package(data["package"]),
            reason=str(data.get("reason", "")),
            tier=str(data.get("tier", "")),
        )


@dataclass
class Plan:
    serial: str
    created_at: str
    ruleset_digest: str
    actions: list[PlannedAction]
    skipped: list[SkippedPackage]
    warnings: list[str]
    stats: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "serial": self.serial,
            "createdAt": self.created_at,
            "rulesetDigest": self.ruleset_digest,
            "actions": [a.to_dict() for a in self.actions],
            "skipped": [s.to_dict() for s in self.skipped],
            "warnings": list(self.warnings),
            "stats": dict(self.stats),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Plan":
        return cls(
            serial=str(data.get("serial", "")),
            created_at=str(data.get("createdAt", utc_now())),
            ruleset_digest=str(data.get("rulesetDigest", "")),
            actions=[PlannedAction.from_dict(a) for a in data.get("actions", [])],
            skipped=[SkippedPackage.from_dict(s) for s in data.get("skipped", [])],
            warnings=[str(w) for w in data.get("warnings", [])],
            stats={str(k): int(v) for k, v in data.get("stats", {}).items()},
        )

    def to_text(self) -> str:
        from .adb import display_command  # local import avoids a module cycle

        lines: list[str] = []
        lines.append("=" * 72)
        lines.append(f"DRY RUN - {len(self.actions)} action(s) on {self.serial or '<no serial>'}")
        lines.append(f"Created: {self.created_at}  Ruleset: {self.ruleset_digest[:12]}")
        if self.stats:
            lines.append("Stats: " + ", ".join(f"{k}={v}" for k, v in sorted(self.stats.items())))
        lines.append("=" * 72)
        for i, action in enumerate(self.actions, 1):
            lines.append(f"{i:>3}. [{action.tier.value:<8}] {action.package}")
            lines.append(f"     {display_command(self.serial, action.command)}")
            lines.append(f"     why: {action.reason}")
        if self.warnings:
            lines.append("-" * 72)
            lines.append("WARNINGS")
            for warning in self.warnings:
                lines.append(f"  ! {warning}")
        if self.skipped:
            lines.append("-" * 72)
            lines.append(f"SKIPPED ({len(self.skipped)}) - nothing here will be executed")
            grouped: dict[str, list[str]] = {}
            for item in self.skipped:
                grouped.setdefault(item.reason, []).append(item.package)
            for reason, packages in sorted(grouped.items()):
                lines.append(f"  [{reason}] {len(packages)}: {', '.join(sorted(packages)[:8])}"
                             + (" ..." if len(packages) > 8 else ""))
        lines.append("=" * 72)
        lines.append("Nothing has been executed. Review this plan before applying it.")
        return "\n".join(lines)


@dataclass
class ActionResult:
    package: str
    action: ActionKind
    command: str
    ok: bool
    stdout: str = ""
    stderr: str = ""
    error: str = ""
    fallback_from: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "action": self.action.value,
            "command": self.command,
            "ok": self.ok,
            "stdout": self.stdout.strip(),
            "stderr": self.stderr.strip(),
            "error": self.error,
            "fallbackFrom": self.fallback_from,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ActionResult":
        return cls(
            package=validate_package(data["package"]),
            action=ActionKind(str(data["action"])),
            command=str(data.get("command", "")),
            ok=bool(data.get("ok", False)),
            stdout=str(data.get("stdout", "")),
            stderr=str(data.get("stderr", "")),
            error=str(data.get("error", "")),
            fallback_from=str(data.get("fallbackFrom", "")),
        )


@dataclass
class ActionLog:
    mode: str                       # "apply" | "restore"
    serial: str
    started_at: str
    finished_at: str = ""
    ruleset_digest: str = ""
    results: list[ActionResult] = field(default_factory=list)
    # Disabled packages observed BEFORE we ran. Without this baseline, a
    # device's own pre-existing disabled state is wrongly reported as our bug.
    baseline_disabled: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "serial": self.serial,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "rulesetDigest": self.ruleset_digest,
            "baselineDisabled": list(self.baseline_disabled),
            "results": [r.to_dict() for r in self.results],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ActionLog":
        return cls(
            mode=str(data.get("mode", "apply")),
            serial=str(data.get("serial", "")),
            started_at=str(data.get("startedAt", utc_now())),
            finished_at=str(data.get("finishedAt", "")),
            ruleset_digest=str(data.get("rulesetDigest", "")),
            baseline_disabled=[str(p) for p in data.get("baselineDisabled", [])],
            results=[ActionResult.from_dict(r) for r in data.get("results", [])],
        )

    @property
    def successful(self) -> list[ActionResult]:
        return [r for r in self.results if r.ok]

    def to_text(self) -> str:
        lines = [
            f"{self.mode.upper()} log - {self.serial}",
            f"started: {self.started_at}  finished: {self.finished_at or '-'}",
            f"successful: {len(self.successful)}/{len(self.results)}",
        ]
        for result in self.results:
            mark = "OK  " if result.ok else "FAIL"
            extra = f" (fallback from {result.fallback_from})" if result.fallback_from else ""
            lines.append(f"  {mark} [{result.action.value}] {result.package}{extra}")
            if result.error:
                lines.append(f"        {result.error}")
        return "\n".join(lines)


@dataclass
class Verification:
    serial: str
    checked_at: str = field(default_factory=utc_now)
    device_responsive: bool = False
    guard_violations: list[str] = field(default_factory=list)
    unexpected_disabled: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def healthy(self) -> bool:
        return (
            self.device_responsive
            and not self.guard_violations
            and not self.unexpected_disabled
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "serial": self.serial,
            "checkedAt": self.checked_at,
            "deviceResponsive": self.device_responsive,
            "guardViolations": list(self.guard_violations),
            "unexpectedDisabled": list(self.unexpected_disabled),
            "notes": list(self.notes),
            "healthy": self.healthy,
        }
