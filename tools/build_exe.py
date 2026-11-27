"""Build a single-file Windows GUI executable with PyInstaller.

Usage:
    python tools/build_exe.py

Output:
    dist/adbtidy-gui.exe  (+ adb.exe beside it for zero-config auto-connect)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "adbtidy" / "ui" / "main.py"
DATA = ROOT / "data"
ADB_FILES = ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll")


def main() -> int:
    if not ENTRY.exists():
        print(f"Missing entry point: {ENTRY}", file=sys.stderr)
        return 1
    command = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name", "adbtidy-gui",
        "--paths", str(ROOT),
        "--add-data", f"{DATA}{os.pathsep}data",
        str(ENTRY),
    ]
    print("Running:", " ".join(command))
    code = subprocess.run(command, cwd=ROOT, check=False).returncode
    if code == 0:
        exe = ROOT / "dist" / "adbtidy-gui.exe"
        copied = 0
        for name in ADB_FILES:
            source = ROOT / name
            if source.exists():
                shutil.copy2(source, exe.parent / name)
                copied += 1
        if copied == len(ADB_FILES):
            print(f"Copied adb.exe + Windows USB DLLs next to {exe.name} "
                  "for automatic device detection")
        elif not (exe.parent / "adb.exe").exists():
            print("WARNING: adb.exe not found; put adb.exe and its DLLs next to "
                  "adbtidy-gui.exe or the GUI cannot detect your phone", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
