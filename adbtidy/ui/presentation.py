"""Pure, Qt-free view models shared by the GUI and its tests.

Keeping row construction here means the safety-related display decisions
(which rows can be selected) can be tested without starting Qt.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..database import PackageDatabase
from ..models import RiskTier, Snapshot


@dataclass(frozen=True)
class PackageRow:
    package: str
    name: str
    tier: str
    category: str
    ads: bool
    owns_user_data: bool
    source: str
    reason: str
    breaks: tuple[str, ...]
    notes: str
    installed_by: str
    selectable: bool
    checked_by_default: bool

    def detail_html(self) -> str:
        parts = [
            f"<b>{escape(self.name or self.package)}</b>",
            f"<code>{escape(self.package)}</code>",
            f"<br><br><b>Why:</b> {escape(self.reason or 'no description')}",
            f"<br><b>Tier:</b> {escape(self.tier)} &nbsp; <b>Category:</b> {escape(self.category)}",
            f"<br><b>Installed by:</b> {escape(self.installed_by)} &nbsp; "
            f"<b>Ads/telemetry:</b> {'yes' if self.ads else 'no'} &nbsp; "
            f"<b>Owns user data:</b> {'yes' if self.owns_user_data else 'no'}",
            f"<br><b>Source:</b> {escape(self.source)}",
        ]
        if self.breaks:
            parts.append("<br><b>May break / needed by:</b> " + escape(", ".join(self.breaks)))
        if self.notes:
            parts.append("<br><b>Notes:</b> " + escape(self.notes))
        if not self.selectable:
            parts.append(
                "<br><br><i>This package cannot be selected. Critical, unclassified "
                "and user-installed apps are never automatic targets.</i>"
            )
        return "".join(parts)


def escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def package_rows(snapshot: Snapshot, database: PackageDatabase) -> list[PackageRow]:
    """Build one display row per installed package, sorted by tier then name."""
    rows: list[PackageRow] = []
    for installed in snapshot.packages:
        package = installed.package
        guard = database.guard_reason(package)
        rule = database.rule_for(package)

        if guard:
            tier, reason = RiskTier.CRITICAL.value, f"guardlist: {guard}"
            selectable, checked = False, False
        elif rule is None:
            tier, reason = "unclassified", "Not in the catalog — decide manually"
            selectable, checked = False, False
        else:
            tier = rule.risk.value
            reason = rule.notes or (rule.description.splitlines()[0] if rule.description else "")
            # Caution is opt-in; only SAFE gets a pre-ticked box.
            selectable = tier in {RiskTier.SAFE.value, RiskTier.CAUTION.value}
            checked = tier == RiskTier.SAFE.value

        if not installed.system:
            selectable, checked = False, False

        rows.append(
            PackageRow(
                package=package,
                name=rule.name if rule else package,
                tier=tier,
                category=rule.category if rule else "-",
                ads=bool(rule and rule.ads),
                owns_user_data=bool(rule and rule.owns_user_data),
                source=rule.source if rule else "-",
                reason=reason,
                breaks=rule.breaks if rule else (),
                notes=rule.notes if rule else "",
                installed_by="system" if installed.system else "user",
                selectable=selectable,
                checked_by_default=checked,
            )
        )

    order = {RiskTier.SAFE.value: 0, RiskTier.CAUTION.value: 1,
             RiskTier.CRITICAL.value: 2, "unclassified": 3}
    return sorted(rows, key=lambda row: (order.get(row.tier, 9), row.package))
