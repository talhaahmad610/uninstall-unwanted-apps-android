"""Plan generation: the safety gate between 'what exists' and 'what we do'.

Algorithm (single pass, O(n)):
  for each installed package:
    1. exact guardlist / guard-pattern match -> CRITICAL, never acted on
    2. no database rule -> unclassified, never acted on
    3. rule CRITICAL -> skipped
    4. rule CAUTION -> skipped unless explicitly included
    5. not in the user selection -> skipped
    6. SDK outside the rule's supported range -> skipped
    7. uninstall requested but device cannot restore it (`pm install-existing`
       missing) -> downgrade to disable + warning
    8. emit a PlannedAction with the exact shell command

The important property is fail-closed: every branch either emits an explicit
action or an explicit skip with a human-readable reason. Nothing is implicit.
"""

from __future__ import annotations

from collections import Counter

from . import adb as commands
from .database import PackageDatabase
from .models import (
    ActionKind,
    Plan,
    PlannedAction,
    RiskTier,
    SkippedPackage,
    Snapshot,
    utc_now,
)


class Planner:
    def __init__(
        self,
        database: PackageDatabase,
        capabilities: dict[str, bool] | None = None,
        user: int = 0,
    ) -> None:
        self.db = database
        self.capabilities = capabilities or {}
        self.user = user

    def build(
        self,
        snapshot: Snapshot,
        selected: set[str] | None = None,
        include_caution: bool = False,
    ) -> Plan:
        actions: list[PlannedAction] = []
        skipped: list[SkippedPackage] = []
        warnings: list[str] = []
        sdk = snapshot.device.sdk
        can_restore = self.capabilities.get("pm_install_existing", True)

        for installed in sorted(snapshot.packages, key=lambda p: p.package):
            package = installed.package

            # Hard invariant: v1 only targets PREINSTALLED system apps. Anything
            # the user installed themselves is out of scope even if an upstream
            # list happens to recommend removing it (e.g. com.whatsapp).
            if not installed.system:
                skipped.append(SkippedPackage(package, "user-installed app (out of scope)", ""))
                continue

            guard = self.db.guard_reason(package)
            if guard:
                skipped.append(SkippedPackage(package, f"critical: {guard}", RiskTier.CRITICAL.value))
                continue

            rule = self.db.rule_for(package)
            if rule is None:
                skipped.append(SkippedPackage(package, "unclassified", ""))
                continue
            if rule.risk is RiskTier.CRITICAL:
                skipped.append(SkippedPackage(package, "critical database rule", RiskTier.CRITICAL.value))
                continue
            if rule.risk is RiskTier.CAUTION and not include_caution:
                skipped.append(SkippedPackage(package, "caution tier (not included)", RiskTier.CAUTION.value))
                continue
            if selected is not None and package not in selected:
                skipped.append(SkippedPackage(package, "not selected", rule.risk.value))
                continue
            if rule.min_sdk is not None and sdk and sdk < rule.min_sdk:
                skipped.append(SkippedPackage(package, f"requires SDK >= {rule.min_sdk}", rule.risk.value))
                continue
            if rule.max_sdk is not None and sdk and sdk > rule.max_sdk:
                skipped.append(SkippedPackage(package, f"requires SDK <= {rule.max_sdk}", rule.risk.value))
                continue
            if rule.owns_user_data:
                skipped.append(SkippedPackage(package, "owns user data", rule.risk.value))
                continue

            action = rule.action
            first_line = next(
                (line.strip() for line in rule.description.splitlines() if line.strip()), ""
            )
            reason = rule.notes or first_line or "curated safe removal"
            if action is ActionKind.UNINSTALL and not can_restore:
                action = ActionKind.DISABLE
                warnings.append(
                    f"{package}: this Android version cannot restore an uninstalled system app; "
                    "downgraded to disable"
                )

            if action is ActionKind.UNINSTALL:
                command = commands.cmd_uninstall(package, self.user)
            elif action is ActionKind.DISABLE:
                command = commands.cmd_disable(package, self.user)
            else:
                skipped.append(SkippedPackage(package, "no actionable command", rule.risk.value))
                continue

            actions.append(
                PlannedAction(
                    package=package,
                    action=action,
                    command=command,
                    tier=rule.risk,
                    reason=reason[:220],
                    name=rule.name,
                    ads=rule.ads,
                    owns_user_data=rule.owns_user_data,
                )
            )

        counts = Counter(a.action.value for a in actions)
        stats = {
            "actions": len(actions),
            "uninstall": counts.get(ActionKind.UNINSTALL.value, 0),
            "disable": counts.get(ActionKind.DISABLE.value, 0),
            "skipped": len(skipped),
            "installed": len(snapshot.packages),
        }
        return Plan(
            serial=snapshot.device.serial,
            created_at=utc_now(),
            ruleset_digest=snapshot.ruleset_digest,
            actions=actions,
            skipped=skipped,
            warnings=warnings,
            stats=stats,
        )

    @staticmethod
    def enforce_capabilities(plan: Plan, capabilities: dict[str, bool], user: int = 0) -> Plan:
        """Re-check a reviewed plan against the *live* device before execution.

        A plan can be built days earlier on another machine. If the connected
        phone cannot `pm install-existing`, an uninstall would be irreversible,
        so every uninstall is downgraded to disable here — still before any
        command is executed.
        """
        if capabilities.get("pm_install_existing", True):
            return plan
        changed = 0
        for action in plan.actions:
            if action.action is ActionKind.UNINSTALL:
                action.action = ActionKind.DISABLE
                action.command = commands.cmd_disable(action.package, user)
                changed += 1
        if changed:
            plan.warnings.append(
                f"Live device cannot restore uninstalled system apps; "
                f"{changed} uninstall action(s) downgraded to disable before execution"
            )
            plan.stats["disable"] = plan.stats.get("disable", 0) + changed
            plan.stats["uninstall"] = max(0, plan.stats.get("uninstall", 0) - changed)
        return plan

    @staticmethod
    def safe_packages(snapshot: Snapshot, database: PackageDatabase) -> set[str]:
        """Convenience for `--all-safe`: every installed SAFE rule not guarded."""
        result: set[str] = set()
        for installed in snapshot.packages:
            package = installed.package
            if database.guard_reason(package):
                continue
            rule = database.rule_for(package)
            if rule and rule.risk is RiskTier.SAFE and not rule.owns_user_data:
                result.add(package)
        return result
