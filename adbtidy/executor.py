"""Execution, automatic fallback, restore and post-action verification.

Every action is appended to a JSONL file *before and after* execution. The
summary JSON next to it is the restore inventory. If the process is killed
mid-run, the JSONL still tells us exactly what happened up to that point.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import adb as commands
from .adb import AdbLike, AdbError, command_succeeded
from .models import (
    ActionKind,
    ActionLog,
    ActionResult,
    Plan,
    Verification,
    utc_now,
)
from .reports import append_jsonl, ensure_dir, read_jsonl, write_json


class Executor:
    def __init__(self, adb: AdbLike, log_dir: str | Path = "logs") -> None:
        self.adb = adb
        self.log_dir = Path(log_dir)
        self.last_log_path: Path | None = None

    def _log_path(self, mode: str, serial: str) -> Path:
        return self.log_dir / f"{mode}-{serial or 'device'}-{commands.stamp()}.jsonl"

    def _disabled_packages(self, serial: str) -> set[str]:
        code, out, err = self.adb.shell_raw(serial, commands.cmd_list_disabled())
        ok, _ = command_succeeded(code, out, err)
        if not ok:
            return set()
        return {
            line.strip().split(":", 1)[1]
            for line in out.splitlines()
            if line.strip().startswith("package:")
        }

    def apply(
        self,
        plan: Plan,
        stop_on_error: bool = False,
        allow_fallback: bool = True,
        progress_callback: Callable[[ActionResult], None] | None = None,
    ) -> ActionLog:
        log = ActionLog(
            mode="apply",
            serial=plan.serial,
            started_at=utc_now(),
            ruleset_digest=plan.ruleset_digest,
        )
        # Record the device's own disabled state BEFORE the first action.
        log.baseline_disabled = sorted(self._disabled_packages(plan.serial))
        jsonl = self._log_path("apply", plan.serial)
        append_jsonl(
            jsonl,
            {"event": "start", "mode": "apply", "serial": plan.serial,
             "startedAt": log.started_at, "rulesetDigest": log.ruleset_digest,
             "planned": len(plan.actions)},
        )

        for action in plan.actions:
            try:
                code, out, err = self.adb.shell_raw(plan.serial, action.command)
                ok, detail = command_succeeded(code, out, err)
                result = ActionResult(
                    package=action.package,
                    action=action.action,
                    command=action.command,
                    ok=ok,
                    stdout=out,
                    stderr=err,
                    error="" if ok else detail,
                )

                # Some OEMs reject `pm uninstall` for particular system apps.
                # Falling back to disable still achieves the user's goal for
                # that launch, and remains reversible.
                if not ok and allow_fallback and action.action is ActionKind.UNINSTALL:
                    fallback_cmd = commands.cmd_disable(action.package)
                    fcode, fout, ferr = self.adb.shell_raw(plan.serial, fallback_cmd)
                    fok, fdetail = command_succeeded(fcode, fout, ferr)
                    result.fallback_from = "uninstall"
                    result.ok = fok
                    result.action = ActionKind.DISABLE
                    result.command = fallback_cmd
                    result.stdout += "\n--- fallback ---\n" + fout
                    result.stderr += "\n--- fallback ---\n" + ferr
                    result.error = "" if fok else f"uninstall failed: {detail}; disable failed: {fdetail}"
            except AdbError as exc:
                result = ActionResult(
                    package=action.package,
                    action=action.action,
                    command=action.command,
                    ok=False,
                    error=str(exc),
                )

            log.results.append(result)
            append_jsonl(jsonl, {"event": "action", "result": result.to_dict()})
            if progress_callback is not None:
                progress_callback(result)
            if stop_on_error and not result.ok:
                break

        log.finished_at = utc_now()
        append_jsonl(jsonl, {"event": "finish", "finishedAt": log.finished_at})
        write_json(jsonl.with_suffix(".json"), log.to_dict())
        self.last_log_path = jsonl.with_suffix(".json")
        return log

    def restore(
        self,
        log_source: str | Path,
        serial: str | None = None,
        progress_callback: Callable[[ActionResult], None] | None = None,
        user: int = 0,
    ) -> ActionLog:
        """Undo a previous apply, in reverse order.

        Uninstalled system apps are restored with `pm install-existing`; disabled
        apps with `pm enable`. App data is intentionally NOT restored: for the
        bloatware we remove, that data is exactly what the user wants gone.
        """
        path = Path(log_source)
        if path.suffix == ".jsonl":
            events = read_jsonl(path)
            original = ActionLog.from_dict({
                "mode": "apply",
                "serial": serial or next(
                    (e.get("serial", "") for e in events if e.get("event") == "start"), ""
                ),
                "startedAt": next(
                    (e.get("startedAt", utc_now()) for e in events if e.get("event") == "start"), utc_now()
                ),
                "rulesetDigest": next(
                    (e.get("rulesetDigest", "") for e in events if e.get("event") == "start"), ""
                ),
                "results": [e["result"] for e in events if e.get("event") == "action"],
            })
        else:
            from .reports import read_json

            original = ActionLog.from_dict(read_json(path))

        target_serial = serial or original.serial
        log = ActionLog(
            mode="restore",
            serial=target_serial,
            started_at=utc_now(),
            ruleset_digest=original.ruleset_digest,
        )
        jsonl = self._log_path("restore", target_serial)
        append_jsonl(jsonl, {"event": "start", "mode": "restore", "serial": target_serial,
                             "startedAt": log.started_at})

        for result in reversed(original.successful):
            if result.action is ActionKind.UNINSTALL:
                command = commands.cmd_install_existing(result.package, user)
            elif result.action is ActionKind.DISABLE:
                command = commands.cmd_enable(result.package, user)
            else:
                continue
            try:
                code, out, err = self.adb.shell_raw(target_serial, command)
                ok, detail = command_succeeded(code, out, err)
                restore_result = ActionResult(
                    package=result.package,
                    action=ActionKind.RESTORE,
                    command=command,
                    ok=ok,
                    stdout=out,
                    stderr=err,
                    error="" if ok else detail,
                )
            except AdbError as exc:
                restore_result = ActionResult(
                    package=result.package,
                    action=ActionKind.RESTORE,
                    command=command,
                    ok=False,
                    error=str(exc),
                )
            log.results.append(restore_result)
            append_jsonl(jsonl, {"event": "action", "result": restore_result.to_dict()})
            if progress_callback is not None:
                progress_callback(restore_result)

        log.finished_at = utc_now()
        append_jsonl(jsonl, {"event": "finish", "finishedAt": log.finished_at})
        write_json(jsonl.with_suffix(".json"), log.to_dict())
        return log

    def verify(self, log: ActionLog, guard_packages: set[str]) -> Verification:
        verification = Verification(serial=log.serial)
        try:
            self.adb.getprop(log.serial)
            verification.device_responsive = True
        except Exception as exc:  # device may have rebooted; report, don't crash
            verification.notes.append(f"device did not answer getprop: {exc}")

        try:
            code, out, err = self.adb.shell_raw(log.serial, commands.cmd_list_disabled())
            ok, _ = command_succeeded(code, out, err)
            disabled: set[str] = set()
            if ok:
                for line in out.splitlines():
                    if line.strip().startswith("package:"):
                        disabled.add(line.strip().split(":", 1)[1])
        except Exception as exc:
            disabled = set()
            verification.notes.append(f"could not list disabled packages: {exc}")

        baseline = set(log.baseline_disabled)
        verification.guard_violations = sorted((guard_packages & disabled) - baseline)
        expected_disabled = {r.package for r in log.results if r.ok and r.action is ActionKind.DISABLE}
        acted = {r.package for r in log.results if r.ok}
        verification.unexpected_disabled = sorted((acted & disabled) - expected_disabled - baseline)
        if baseline:
            verification.notes.append(
                f"Excluded {len(baseline)} package(s) that were already disabled before this run"
            )
        return verification
