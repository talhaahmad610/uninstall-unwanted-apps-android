"""In-memory ADB simulator.

Used by the test suite and the `demo` command so the entire engine (capture ->
plan -> apply -> verify -> restore) can be exercised without a phone. It
implements the same AdbLike contract as the real Adb class, which means the
production code paths are identical; only the transport is swapped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .models import DeviceInfo, installed_from_capture, validate_package
from .reports import read_json

UNINSTALL_RE = re.compile(r"^pm uninstall --user (\d+) ([A-Za-z0-9_.]+)$")
DISABLE_RE = re.compile(r"^pm disable-user --user (\d+) ([A-Za-z0-9_.]+)$")
ENABLE_RE = re.compile(r"^pm enable --user (\d+) ([A-Za-z0-9_.]+)$")
INSTALL_EXISTING_RE = re.compile(r"^pm install-existing --user (\d+) ([A-Za-z0-9_.]+)$")
LIST_RE = re.compile(r"^pm list packages (-s|-3|-d)$")


@dataclass
class SimState:
    serial: str
    props: dict[str, str]
    base: set[str]
    user: set[str] = field(default_factory=set)
    hidden: set[str] = field(default_factory=set)     # uninstalled for user 0
    disabled: set[str] = field(default_factory=set)

    def visible(self) -> set[str]:
        return self.base - self.hidden


class SimulatorAdb:
    def __init__(self, states: dict[str, SimState]) -> None:
        self.states = states
        self.commands: list[str] = []

    @classmethod
    def from_fixture(cls, path: str | Path) -> "SimulatorAdb":
        data = read_json(path)
        device = DeviceInfo.from_dict(data["device"])
        props = dict(device.properties) or {
            "ro.product.brand": device.brand,
            "ro.product.manufacturer": device.manufacturer,
            "ro.product.model": device.model,
            "ro.build.version.release": device.release,
            "ro.build.version.sdk": str(device.sdk),
        }
        entries = installed_from_capture(data)
        system = {p.package for p in entries if p.system}
        user = {p.package for p in entries if not p.system}
        state = SimState(
            serial=device.serial or "SIMULATOR",
            props=props,
            base=system | user,
            user=user,
        )
        return cls({state.serial: state})

    def _state(self, serial: str) -> SimState:
        if serial not in self.states:
            raise KeyError(f"unknown simulated device {serial!r}")
        return self.states[serial]

    def devices(self) -> list[DeviceInfo]:
        return [
            DeviceInfo(serial=s, state="device", properties=dict(st.props))
            for s, st in self.states.items()
        ]

    def require_device(self, serial: str | None = None) -> str:
        if serial and serial in self.states:
            return serial
        if len(self.states) == 1:
            return next(iter(self.states))
        raise ValueError("multiple simulated devices; specify serial")

    def capabilities(self, serial: str) -> dict[str, bool]:
        return {
            "pm_install_existing": True,
            "pm_disable_user": True,
            "shell_ok": True,
        }

    def getprop(self, serial: str) -> dict[str, str]:
        self.commands.append("getprop")
        return dict(self._state(serial).props)

    def list_packages(self, serial: str, kind: str) -> list[str]:
        code, out, _ = self.shell_raw(serial, f"pm list packages {kind}")
        if code != 0:
            return []
        return [line.split(":", 1)[1] for line in out.splitlines() if line.startswith("package:")]

    def shell_raw(self, serial: str, command: str, timeout: int = 30) -> tuple[int, str, str]:
        self.commands.append(command)
        state = self._state(serial)

        if command == "getprop":
            return 0, "\n".join(f"[{k}]: [{v}]" for k, v in state.props.items()), ""
        if command == "pm help":
            return 0, "pm install-existing [--user USER_ID] PACKAGE\npm disable-user ...\n", ""

        match = LIST_RE.fullmatch(command)
        if match:
            kind = match.group(1)
            if kind == "-d":
                packages = sorted(state.disabled)
            elif kind == "-s":
                packages = sorted(state.visible() - state.user)
            else:
                packages = sorted(state.visible() & state.user)
            return 0, "".join(f"package:{p}\n" for p in packages), ""

        match = UNINSTALL_RE.fullmatch(command)
        if match:
            package = validate_package(match.group(2))
            if package not in state.visible():
                return 0, f"Failure [DELETE_FAILED_INTERNAL_ERROR: {package} not visible]", ""
            state.hidden.add(package)
            state.disabled.discard(package)
            return 0, "Success", ""

        match = DISABLE_RE.fullmatch(command)
        if match:
            package = validate_package(match.group(2))
            if package not in state.visible():
                return 1, "", f"Failure [package {package} not found]"
            state.disabled.add(package)
            return 0, "Success", ""

        match = ENABLE_RE.fullmatch(command)
        if match:
            package = validate_package(match.group(2))
            state.disabled.discard(package)
            return 0, "Success", ""

        match = INSTALL_EXISTING_RE.fullmatch(command)
        if match:
            package = validate_package(match.group(2))
            if package not in state.base:
                return 1, "", f"Failure [package {package} is not a system app]"
            state.hidden.discard(package)
            return 0, "Success", ""

        return 1, "", f"simulator: unsupported command {command!r}"
