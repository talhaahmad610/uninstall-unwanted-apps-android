"""Device fingerprinting and package inventory capture."""

from __future__ import annotations

from typing import Iterable

from .adb import AdbLike
from .models import DeviceInfo, InstalledPackage, Snapshot, installed_from_capture


class Probe:
    """Turns one device into an immutable Snapshot.

    Two `pm list packages` calls (-s system, -3 user installed) are enough to
    build the inventory; device identity comes from one `getprop` call. No data
    is read from app-private directories, so nothing can leak personal content.
    """

    def __init__(self, adb: AdbLike) -> None:
        self.adb = adb

    def capture(
        self,
        serial: str | None = None,
        ruleset_digest: str = "",
        adb_path: str = "",
    ) -> Snapshot:
        require = getattr(self.adb, "require_device", None)
        resolved = require(serial) if callable(require) else serial
        if not resolved:
            raise ValueError("A device serial is required")

        props = self.adb.getprop(resolved)
        device = DeviceInfo(
            serial=resolved,
            brand=props.get("ro.product.brand", ""),
            manufacturer=props.get("ro.product.manufacturer", ""),
            model=props.get("ro.product.model", ""),
            release=props.get("ro.build.version.release", ""),
            sdk=int(props.get("ro.build.version.sdk", "0") or 0),
            state="device",
            properties=props,
        )

        system = set(self.adb.list_packages(resolved, "-s"))
        user = set(self.adb.list_packages(resolved, "-3"))
        packages = [InstalledPackage(p, True) for p in sorted(system)]
        packages += [InstalledPackage(p, False) for p in sorted(user - system)]

        return Snapshot(
            device=device,
            packages=packages,
            ruleset_digest=ruleset_digest,
            adb_path=adb_path,
        )


def snapshot_from_fixture(path: str, ruleset_digest: str = "") -> Snapshot:
    """Load a captured inventory JSON file (offline planning)."""
    from .reports import read_json

    data = read_json(path)
    device = DeviceInfo.from_dict(data["device"])
    packages = installed_from_capture(data)
    return Snapshot(
        device=device,
        packages=packages,
        ruleset_digest=ruleset_digest or str(data.get("rulesetDigest", "")),
    )
