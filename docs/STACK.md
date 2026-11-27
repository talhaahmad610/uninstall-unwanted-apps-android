# Stack and why it was chosen

## Phase 1 (this phase)

| Choice | Reason |
|---|---|
| **Python 3.10+** | Fastest path from idea to a verifiable engine; the logic is mostly string parsing, JSON and subprocess calls, so no compiled language is needed. Works on Windows (the development machine), macOS and Linux. |
| **Python standard library only** | `argparse`, `dataclasses`, `enum`, `subprocess`, `hashlib`, `json`, `tempfile`, `re`, `pathlib`, `unittest` cover everything in Phase 1. Zero runtime dependencies means no supply-chain surface and a simple PyInstaller build later. |
| **`adb` from Android platform-tools** | The only supported way to talk to a non-rooted Android device from a PC. We locate it deterministically without invoking a shell. |
| **`subprocess.run(..., shell=False, argv list)`** | The host-side command is a list, so no host shell interprets anything. Device-side commands are built from validated package names only. |
| **JSON for state, JSONL for logs** | JSON is human-readable and diffable in git. JSONL is append-only and survives a crash mid-run; it doubles as the restore inventory. |
| **`unittest` (stdlib)** | Test suite runs anywhere with plain `python -m unittest discover -s tests -v`. |
| **GPL-3.0-or-later** | Required for compatibility with the vendored UAD dataset, which is GPL-3.0. |

## Phase 2 (delivered)

| Choice | Reason |
|---|---|
| **PySide6 (Qt for Python)** | Native-looking cross-platform desktop GUI, direct Python bindings to the existing `adbtidy/` modules (no IPC layer), and a straightforward PyInstaller single-file build. |
| **PyInstaller** | Produces one Windows `.exe` bundling Python and the GUI; `adb.exe` is shipped beside it or resolved from `ADB_PATH`. |

## Phase 3 (delivered)

| Choice | Reason |
|---|---|
| **Local user classification file** | Reviews are user-owned metadata, not upstream data. Keeping them in `user_data/` means a tool update cannot overwrite them and they never leak into a public release. |
| **Review layer before guardlist** | A human can refine an unknown package, but a human can never override a critical/guardlisted package. The compiler order encodes that rule. |
| **Profile = reviewed plan** | A stored plan is serialised current rules plus exact commands. Re-apply rebuilds from the profile's *package set* against today's database, so a stale command can never be executed after a ruleset change. |
| **Dry-run-first auto-apply** | Automatic silent changes after a factory reset would be surprising. The tool detects and offers; the same two GUI confirmations (or `--confirm` in CLI) still apply. |

## Explicitly not used

- **Root / Magisk / custom recovery / fastboot flashing** — outside the product constraints.
- **Accessibility-service auto-clicking** — fragile, version-specific, and would require an Android app with invasive permissions.
- **WebUSB ADB** — experimental; a real `adb` binary is more reliable across Android versions.
- **Third-party parsing libraries** — avoided in the engine so the safety logic is auditable in one place.

## Repository layout

See [ARCHITECTURE.md](ARCHITECTURE.md).
