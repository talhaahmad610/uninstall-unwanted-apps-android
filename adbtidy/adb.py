"""ADB transport layer.

Design rules:
  * subprocess is always called with an argument LIST and shell=False. There is
    no shell interpretation on the host, so a malicious package name cannot
    execute host commands.
  * Every package name additionally passes models.validate_package() before it
    is interpolated into the *device-side* shell string.
  * The device-side string is a single argv element passed to `adb shell`,
    which is how adb expects it.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Protocol

from .models import DeviceInfo, utc_now, validate_package
from .paths import FROZEN, work_root


class AdbError(RuntimeError):
    """Raised when adb is missing, a device is unavailable, or a command fails."""


class AdbLike(Protocol):
    """Contract implemented by both the real ADB client and the simulator."""

    def devices(self) -> list[DeviceInfo]: ...
    def shell_raw(self, serial: str, command: str, timeout: int = 30) -> tuple[int, str, str]: ...
    def getprop(self, serial: str) -> dict[str, str]: ...
    def list_packages(self, serial: str, kind: str) -> list[str]: ...
    def capabilities(self, serial: str) -> dict[str, bool]: ...


# Pure command builders. Planner and Executor both use these, which guarantees
# that the dry-run text is byte-for-byte the command that actually executes.
def cmd_uninstall(package: str, user: int = 0) -> str:
    return f"pm uninstall --user {user} {validate_package(package)}"


def cmd_disable(package: str, user: int = 0) -> str:
    return f"pm disable-user --user {user} {validate_package(package)}"


def cmd_enable(package: str, user: int = 0) -> str:
    return f"pm enable --user {user} {validate_package(package)}"


def cmd_install_existing(package: str, user: int = 0) -> str:
    return f"pm install-existing --user {user} {validate_package(package)}"


def cmd_list_disabled() -> str:
    return "pm list packages -d"


def parse_install_existing_support(help_text: str, probe_text: str) -> bool:
    """Pure parser for the capability probe (unit-testable without adb)."""
    lowered_probe = (probe_text or "").lower()
    if "install-existing" in (help_text or "").lower():
        return True
    recognised = any(
        marker in lowered_probe
        for marker in ("package name not specified", "must specify", "usage:")
    )
    unknown = any(
        marker in lowered_probe
        for marker in ("unknown command", "not found", "unknown option", "invalid operation")
    )
    return recognised and not unknown


def display_command(serial: str, shell_command: str) -> str:
    """Human-readable full adb invocation used in dry-run output and logs."""
    parts = ["adb"]
    if serial:
        parts += ["-s", serial]
    parts += ["shell", shell_command]
    return shlex.join(parts)


def resolve_adb_path(explicit: str | None = None) -> str:
    """Find the adb binary without ever using the shell to search."""
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("ADB_PATH"):
        candidates.append(os.environ["ADB_PATH"])
    found = shutil.which("adb")
    if found:
        candidates.append(found)
    home = Path.home()
    local = os.environ.get("LOCALAPPDATA")
    candidates += [
        str(home / "Android" / "Sdk" / "platform-tools" / "adb.exe"),
        str(home / "Android" / "Sdk" / "platform-tools" / "adb"),
        "/usr/bin/adb",
        "/usr/local/bin/adb",
    ]
    if local:
        candidates.append(str(Path(local) / "Android" / "Sdk" / "platform-tools" / "adb.exe"))
    if os.environ.get("ANDROID_HOME"):
        candidates.append(str(Path(os.environ["ANDROID_HOME"]) / "platform-tools" / "adb.exe"))
        candidates.append(str(Path(os.environ["ANDROID_HOME"]) / "platform-tools" / "adb"))

    # The GUI ships adb.exe beside the executable (or beside the source tree).
    # Checking these FIRST makes a fresh install work with zero configuration.
    bundled: list[str] = []
    if FROZEN:
        exe_dir = Path(sys.executable).resolve().parent
        bundled = [
            str(exe_dir / "adb.exe"), str(exe_dir / "adb"),
            str(Path(getattr(sys, "_MEIPASS", exe_dir)) / "adb.exe"),
            str(Path(getattr(sys, "_MEIPASS", exe_dir)) / "adb"),
        ]
    else:
        root = work_root()
        bundled = [
            str(root / "adb.exe"), str(root / "adb"),
            str(root / "platform-tools" / "adb.exe"),
            str(root / "platform-tools" / "adb"),
        ]
    candidates = bundled + candidates

    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())
    raise AdbError(
        "adb not found. Copy adb.exe next to adbtidy-gui.exe, install Android "
        "platform-tools, or set ADB_PATH to adb.exe. "
        "Searched: " + ", ".join(dict.fromkeys(c for c in candidates if c))
    )


class Adb:
    def __init__(self, adb_path: str | None = None, timeout: int = 30) -> None:
        self.path = resolve_adb_path(adb_path)
        self.timeout = timeout

    def run(self, args: list[str], timeout: int | None = None) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(
                args,
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout or self.timeout,
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb executable disappeared: {self.path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb command timed out: {' '.join(args)}") from exc
        return proc.returncode, proc.stdout, proc.stderr

    def devices(self, timeout: int | None = None) -> list[DeviceInfo]:
        """List devices; callers that poll on a UI thread can bound the wait."""
        code, out, err = self.run([self.path, "devices"], timeout=timeout)
        if code != 0:
            raise AdbError(f"adb devices failed: {err.strip() or out.strip()}")
        devices: list[DeviceInfo] = []
        for line in out.splitlines():
            line = line.strip()
            if not line or line.startswith("List of devices") or line.startswith("*"):
                continue
            parts = re.split(r"\s+", line, maxsplit=1)
            if len(parts) != 2:
                continue
            serial, state = parts
            devices.append(DeviceInfo(serial=serial, state=state, properties={}))
        return devices

    def require_device(self, serial: str | None = None) -> str:
        devices = self.devices()
        ready = [d.serial for d in devices if d.state == "device"]
        if serial:
            if serial in ready:
                return serial
            states = {d.serial: d.state for d in devices}
            raise AdbError(
                f"Device {serial!r} is not ready (state={states.get(serial, 'not listed')}). "
                "Unlock the phone and accept the USB debugging prompt."
            )
        if not ready:
            raise AdbError("No authorized device connected. States: " + str({d.serial: d.state for d in devices}))
        if len(ready) > 1:
            raise AdbError("Multiple devices connected; pass --serial to choose one: " + ", ".join(ready))
        return ready[0]

    def shell_raw(self, serial: str, command: str, timeout: int = 30) -> tuple[int, str, str]:
        return self.run([self.path, "-s", serial, "shell", command], timeout=timeout)

    def shell(self, serial: str, command: str, timeout: int = 30) -> str:
        code, out, err = self.shell_raw(serial, command, timeout=timeout)
        if code != 0:
            raise AdbError(f"`{command}` failed (code={code}): {err.strip() or out.strip()}")
        return out

    def getprop(self, serial: str) -> dict[str, str]:
        """Parse all properties in one round trip instead of 10+ getprop calls."""
        out = self.shell(serial, "getprop")
        props: dict[str, str] = {}
        for line in out.splitlines():
            match = re.match(r"^\[([^\]]+)\]:\s*\[(.*)\]$", line.strip())
            if match:
                props[match.group(1)] = match.group(2).strip()
        if not props:
            raise AdbError("Could not parse `getprop` output from the device")
        return props

    def list_packages(self, serial: str, kind: str) -> list[str]:
        if kind not in {"-s", "-3"}:
            raise ValueError("kind must be '-s' (system) or '-3' (user installed)")
        out = self.shell(serial, f"pm list packages {kind}")
        packages: list[str] = []
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("package:"):
                package = line.split(":", 1)[1].strip()
                if package:
                    packages.append(validate_package(package))
        return sorted(set(packages))

    def capabilities(self, serial: str) -> dict[str, bool]:
        """Probe instead of assuming: Android versions differ in `pm` verbs.

        Android 9 has `pm install-existing` but does not list it in `pm help`.
        So we invoke the verb with no arguments: a recognised verb replies
        "package name not specified"; an absent verb replies "unknown command".
        """
        code, out, err = self.shell_raw(serial, "pm help")
        help_text = out + "\n" + err
        _probe_code, probe_out, probe_err = self.shell_raw(serial, "pm install-existing")
        return {
            "pm_install_existing": parse_install_existing_support(
                help_text, probe_out + probe_err
            ),
            "pm_disable_user": True,
            "shell_ok": code == 0 or bool(help_text.strip()),
        }

    def connect(self, address: str, timeout: int = 10) -> tuple[bool, str]:
        """Connect to wireless debugging (adb connect host:port)."""
        if not re.fullmatch(r"[A-Za-z0-9._:-]+", address):
            raise ValueError(f"Invalid adb address: {address!r}")
        code, out, err = self.run([self.path, "connect", address], timeout=timeout)
        message = (out + err).strip()
        lowered = message.lower()
        ok = code == 0 and ("connected to" in lowered or "already connected" in lowered)
        return ok, message

    def disconnect(self, address: str, timeout: int = 10) -> str:
        code, out, err = self.run([self.path, "disconnect", address], timeout=timeout)
        return (out + err).strip() or f"exit={code}"


def command_succeeded(code: int, stdout: str, stderr: str) -> tuple[bool, str]:
    """Interpret `pm` output.

    `pm uninstall` often exits 0 even when it prints "Failure [...]", so the
    return code alone is not enough. This function is shared by the real
    executor and the simulator.
    """
    combined = (stdout + "\n" + stderr).strip()
    if code != 0:
        return False, combined or f"exit code {code}"
    lowered = combined.lower()
    if "failure [" in lowered or "failed to" in lowered or "not found" in lowered:
        return False, combined
    return True, combined or "ok"


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")
