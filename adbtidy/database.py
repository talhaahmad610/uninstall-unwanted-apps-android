"""Three-layer curated dataset.

Layer 1 (immutable): UAD's 2,400-entry catalog -> risk tiers.
Layer 2 (local): our overrides (Transsion ads/telemetry flags, naming, OEM tags).
Layer 3 (guard): the never-touch list. It always wins.

The whole thing is compiled once into an in-memory dict for O(1) lookups, and
a SHA-256 digest of the source files is stored in every snapshot, plan and log
so you can reproduce exactly which rules were in force.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable

from .classifications import load_classifications
from .models import ActionKind, PackageRule, RiskTier, validate_package
from .paths import classifications_path, data_root

ROOT = data_root()
UPSTREAM = ROOT / "upstream" / "uad_lists.json"
OVERRIDES = ROOT / "overrides.json"
GUARDLIST = ROOT / "guardlist.json"

REMOVAL_TO_TIER = {
    "Recommended": RiskTier.SAFE,
    "Advanced": RiskTier.CAUTION,
    "Expert": RiskTier.CAUTION,
    "Unsafe": RiskTier.CRITICAL,
}

# Packages whose *own* data is user content. Even when upstream marks them
# "Recommended", they must not land in the pre-selected tier.
DATA_OWNER_HINTS = (
    "gallery", "camera", "mms", "messag", "contact", "note", "browser",
    "calendar", "filemanager", "dialer", "launcher", "download", "photo",
    "mail", "cloud", "backup", "sync", "whatsapp", "telegram", "signal",
    "instagram", "snapchat", "facebook", "wechat", "viber",
)

OEM_PREFIXES = {
    "com.transsion.": "transsion",
    "com.tecno.": "tecno",
    "com.infinix.": "infinix",
    "com.itel.": "itel",
    "com.samsung.": "samsung",
    "com.sec.": "samsung",
    "com.huawei.": "huawei",
    "com.hihonor.": "honor",
    "com.miui.": "xiaomi",
    "com.xiaomi.": "xiaomi",
    "com.oppo.": "oppo",
    "com.coloros.": "oppo",
    "com.realme.": "realme",
    "com.vivo.": "vivo",
    "com.bbkmobile.": "vivo",
    "com.oneplus.": "oneplus",
    "com.sonyericsson.": "sony",
    "com.lge.": "lg",
    "com.motorola.": "motorola",
    "com.google.": "google",
    "com.android.": "aosp",
    "net.bat.": "transsion",
}

ADS_RE = re.compile(r"\bads?\b|advertis|promotion|promo\b", re.IGNORECASE)


class DatabaseError(RuntimeError):
    pass


def detect_oem(device: Any) -> str:
    """Display-only OEM hint from getprop tokens; never gates any decision."""
    tokens = device.oem_tokens()
    known = ("infinix", "tecno", "itel", "transsion", "samsung", "xiaomi",
             "redmi", "oppo", "realme", "vivo", "huawei", "honor", "oneplus",
             "motorola", "lg", "sony", "google", "nokia")
    for token in known:
        if token in tokens:
            return token
    return "generic"


def _load(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def oem_hint_for(package: str) -> tuple[str, ...]:
    """Longest-prefix match: 'com.transsion.' beats 'com.'."""
    matches = [value for prefix, value in OEM_PREFIXES.items() if package.startswith(prefix)]
    return tuple(sorted(set(matches)))


def owns_user_data_heuristic(package: str) -> bool:
    lowered = package.lower()
    return any(hint in lowered for hint in DATA_OWNER_HINTS)


@dataclass
class GuardInfo:
    reason: str
    pattern: bool = False


class PackageDatabase:
    def __init__(
        self,
        upstream_path: Path | str = UPSTREAM,
        overrides_path: Path | str = OVERRIDES,
        guardlist_path: Path | str = GUARDLIST,
        classifications_path_arg: Path | str | None = None,
    ) -> None:
        self.upstream_path = Path(upstream_path)
        self.overrides_path = Path(overrides_path)
        self.guardlist_path = Path(guardlist_path)
        self.classifications_path = Path(classifications_path_arg or classifications_path())
        self.rules: dict[str, PackageRule] = {}
        self.guard: dict[str, GuardInfo] = {}
        self._guard_patterns: list[re.Pattern[str]] = []
        self._compile()

    def _compile(self) -> None:
        for entry in _load(self.upstream_path):
            rule = self._rule_from_uad(entry)
            self.rules[rule.package] = rule

        overrides = _load(self.overrides_path).get("overrides", [])
        for patch in overrides:
            package = validate_package(patch["package"])
            current = self.rules.get(package)
            if current is None:
                # A brand-new local entry defaults to the cautious tier.
                current = PackageRule(
                    package=package,
                    name=str(patch.get("name", package)),
                    category=str(patch.get("category", "uncategorized")),
                    risk=RiskTier.CAUTION,
                    action=ActionKind.UNINSTALL,
                    owns_user_data=False,
                    description=str(patch.get("description", "")),
                    source="override",
                )
            data = current.to_dict()
            for key, value in patch.items():
                if key == "package":
                    continue
                data[key] = value
            data["source"] = "override"
            self.rules[package] = PackageRule.from_dict(data)

        # Layer 2b: human-reviewed classifications. Applied after overrides so
        # they can refine an existing rule, but before the guardlist so they
        # can never re-enable a critical package.
        for patch in load_classifications(self.classifications_path):
            try:
                package = validate_package(patch["package"])
                current = self.rules.get(package)
                if current is None:
                    current = PackageRule(
                        package=package,
                        name=str(patch.get("name", package)),
                        category=str(patch.get("category", "reviewed")),
                        risk=RiskTier.CAUTION,
                        action=ActionKind.UNINSTALL,
                        owns_user_data=bool(patch.get("ownsUserData", True)),
                        description=str(patch.get("description", "")),
                        source="user",
                    )
                data = current.to_dict()
                for key in ("name", "category", "risk", "action", "ownsUserData",
                            "description", "notes", "ads"):
                    if key in patch:
                        data[key] = patch[key]
                data["source"] = "user"
                reviewed = PackageRule.from_dict(data)
                if reviewed.risk is RiskTier.SAFE and reviewed.owns_user_data:
                    # Belt and braces: normalise() already enforces this, but a
                    # hand-edited JSON file must not bypass the invariant.
                    reviewed = replace(
                        reviewed,
                        risk=RiskTier.CAUTION,
                        notes=(reviewed.notes + " | " if reviewed.notes else "")
                        + "Downgraded: owns user data",
                    )
                self.rules[package] = reviewed
            except (KeyError, ValueError, TypeError):
                # A corrupt user record must not break the whole database.
                continue

        guard_doc = _load(self.guardlist_path)
        for entry in guard_doc.get("packages", []):
            package = validate_package(entry["package"])
            self.guard[package] = GuardInfo(reason=str(entry.get("reason", "guardlisted")))
        for entry in guard_doc.get("patterns", []):
            raw = str(entry["pattern"])
            self._guard_patterns.append(re.compile(re.escape(raw), re.IGNORECASE))

        # Guardlist wins over every rule, including upstream "Recommended".
        for package, info in self.guard.items():
            rule = self.rules.get(package)
            if rule is None:
                rule = PackageRule(
                    package=package,
                    name=package,
                    category="guardlist",
                    risk=RiskTier.CRITICAL,
                    action=ActionKind.NONE,
                    owns_user_data=True,
                    description=info.reason,
                    source="guardlist",
                )
            else:
                rule = replace(
                    rule,
                    risk=RiskTier.CRITICAL,
                    action=ActionKind.NONE,
                    notes=(rule.notes + " | " if rule.notes else "") + f"GUARD: {info.reason}",
                    source=rule.source + "+guardlist",
                )
            self.rules[package] = rule

        self._validate()

    def _rule_from_uad(self, entry: dict[str, Any]) -> PackageRule:
        package = validate_package(entry["id"])
        removal = str(entry.get("removal", "Advanced"))
        tier = REMOVAL_TO_TIER.get(removal, RiskTier.CAUTION)
        description = str(entry.get("description", "")).strip()
        first_line = next((line.strip() for line in description.splitlines() if line.strip()), package)
        data_owner = owns_user_data_heuristic(package)
        if data_owner and tier is RiskTier.SAFE:
            tier = RiskTier.CAUTION
        action = ActionKind.NONE if tier is RiskTier.CRITICAL else ActionKind.UNINSTALL
        dependencies = [str(x) for x in entry.get("dependencies", []) if x]
        needed_by = [str(x) for x in entry.get("neededBy", []) if x]
        breaks = tuple(dependencies + needed_by)
        return PackageRule(
            package=package,
            name=first_line[:120] or package,
            category=str(entry.get("list", "Misc")).lower(),
            risk=tier,
            action=action,
            owns_user_data=data_owner,
            description=description,
            source="uad",
            source_removal=removal,
            breaks=breaks,
            ads=bool(ADS_RE.search(description)),
            oem=oem_hint_for(package),
        )

    def _validate(self) -> None:
        if not self.rules:
            raise DatabaseError("Empty package database")
        for package, rule in self.rules.items():
            if package != rule.package:
                raise DatabaseError(f"Key/package mismatch: {package} != {rule.package}")
            if rule.risk is RiskTier.SAFE and rule.owns_user_data:
                raise DatabaseError(f"SAFE rule holds user data: {package}")

    @property
    def digest(self) -> str:
        hasher = hashlib.sha256()
        sources = [self.upstream_path, self.overrides_path, self.guardlist_path]
        if self.classifications_path.exists():
            sources.append(self.classifications_path)
        for path in sorted(sources):
            hasher.update(path.name.encode("utf-8"))
            hasher.update(path.read_bytes())
        return hasher.hexdigest()

    def guard_reason(self, package: str) -> str | None:
        exact = self.guard.get(package)
        if exact:
            return exact.reason
        for pattern in self._guard_patterns:
            if pattern.search(package):
                return f"matches guard pattern {pattern.pattern!r}"
        return None

    def rule_for(self, package: str) -> PackageRule | None:
        return self.rules.get(validate_package(package))

    def stats(self) -> dict[str, int]:
        result: dict[str, int] = {"total": len(self.rules)}
        for tier in RiskTier:
            result[tier.value] = sum(1 for r in self.rules.values() if r.risk is tier)
        result["ads"] = sum(1 for r in self.rules.values() if r.ads)
        result["guardlist"] = len(self.guard)
        return result
