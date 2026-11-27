# adbtidy — no-root Android debloater

Remove preinstalled ("bloatware") Android apps **and their app data** without root, without flashing, without unlocking the bootloader, and without resetting the phone.

> **Status: Phase 3 / M3 complete** — headless engine, PySide6 desktop GUI, human-reviewed classifications and per-device profiles. Validated against a simulated device and a real Infinix X652A (Android 9).

## What it does

- Connects to an Android phone over ordinary ADB (USB; Wi-Fi connection helper included).
- The GUI auto-detects an attached, authorized phone on launch, reads its full app list and shows every app for your decision — no Refresh/Capture clicks required.
- Captures a read-only inventory: device identity + system/user package lists.
- Matches installed **system** packages against a curated dataset of 2,400+ documented packages (UAD catalog) plus Transsion/Infinix-specific annotations and a hard never-touch guardlist.
- Produces a **mandatory dry-run plan** with the exact `adb shell` commands.
- Executes `pm uninstall --user 0 <package>` (removes app + that app's data for your user), with automatic downgrade to `pm disable-user --user 0` on devices that reject uninstall.
- Writes a durable JSONL action log; `restore` re-enables/reinstalls every successfully changed package in reverse order.
- Verifies device responsiveness, guardlist integrity and unexpected disabled packages after every apply.
- Lets you **manually review an unclassified app** (any brand) and save that decision locally; the guardlist still wins over your review.
- Saves a **per-device profile** on every apply and offers a fresh, safety-checked re-apply if an OTA update or factory reset brings apps back.

## What it deliberately does NOT do

- No root, no Magisk, no flashing, no bootloader unlock, no factory reset, no `/system` writes.
- No DNS/VPN ad-blocking yet (Phase 4). No modification of third-party apps.
- Never touches user-installed apps, user files, photos, messages, contacts, or accounts.
- Cannot make a removal survive a factory reset — see [HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md#3-why-a-factory-reset-brings-apps-back). A saved profile re-applies automatically once the tool is reconnected.

## Desktop GUI

```powershell
python -m pip install -e ".[gui]"     # or: pip install PySide6
python -m adbtidy.ui                  # or: adbtidy-gui
```

The GUI walks through four steps: **Connect → Select packages → Review dry run → Execute**. Plug in the phone and accept the USB debugging prompt: the app auto-connects, loads all installed apps and opens the package table itself. Manual ADB path/Wi-Fi/Refresh controls stay available if auto-detection cannot find the phone. SAFE rows are pre-ticked, CAUTION rows are opt-in, CRITICAL/unclassified/user-installed rows cannot be ticked. Applying requires two confirmations; restoring is one click from the result screen. Auto-connect is read-only — nothing is removed until you choose packages and confirm the dry run.

Phase 3 adds **Review app…** and **Forget review** buttons in the package table: select an unclassified preinstalled app, record why it is removable, and it becomes selectable after the table reloads. Guardlisted and user-installed apps can never be reviewed into a target. On reconnect, a saved profile that has apps back offers a dry run built from **current** rules.

## Quick start (CLI)

```powershell
# 0. Install platform-tools and put adb.exe on PATH, or set $env:ADB_PATH
python --version                       # 3.10+ required

# 1. See your device (enable Developer Options -> USB Debugging first)
python -m adbtidy devices

# 2. Capture an inventory (read-only)
python -m adbtidy probe --out snapshots/infinix.json

# 3. Review any captured phone as a CSV (no device needed, any brand)
python tools/classify_capture.py snapshots\infinix.json capture_review.csv

# 4. Dry run — prints every exact command; executes nothing
python -m adbtidy plan --inventory snapshots/infinix.json --out plan.json

# 5. Apply (requires explicit --confirm)
python -m adbtidy apply --plan plan.json --confirm

# 6. Undo everything
python -m adbtidy restore --log logs\apply-<serial>-<timestamp>.json --confirm

# 7. Human-review an unclassified preinstalled app (any brand)
python -m adbtidy classify com.example.vendor.promo --risk caution --description "Lock ads" --no-user-data
python -m adbtidy unclassify com.example.vendor.promo     # remove your review

# 8. Per-device profiles / OTA recovery
python -m adbtidy profiles
python -m adbtidy auto-apply --inventory snapshots\infinix.json          # dry run
python -m adbtidy auto-apply --inventory snapshots\infinix.json --confirm

# Offline demonstration with the simulated device — no phone required
python -m adbtidy demo --out demo_output
```

Automated checks:

```powershell
python -m unittest discover -s tests -v
```

## Documentation

| Document | Contents |
|---|---|
| [docs/STACK.md](docs/STACK.md) | Technology choices and why |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Module map, data flow, layer responsibilities |
| [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md) | ADB primitives, algorithms, safety invariants, persistence limits |
| [docs/DATASET.md](docs/DATASET.md) | The three-layer dataset and how to add/override entries |
| [docs/GUI.md](docs/GUI.md) | The four GUI steps, threading model and safety gates |
| [docs/PHASE3_REPORT.md](docs/PHASE3_REPORT.md) | Phase 3 implementation report: algorithms, responsibilities, decisions |
| [docs/PHASES.md](docs/PHASES.md) | Roadmap and acceptance criteria |

## Safety model in one sentence

Only preinstalled packages that are (a) in the curated SAFE tier **or** explicitly human-reviewed, (b) not on the guardlist, (c) not data-owners, and (d) explicitly present in a reviewed plan are ever acted on — and every action is logged and reversible.

## Licence

GPL-3.0-or-later. The upstream UAD dataset is vendored under `data/upstream/` with attribution in `data/upstream/SOURCE.md`. See [LICENSE](LICENSE).
