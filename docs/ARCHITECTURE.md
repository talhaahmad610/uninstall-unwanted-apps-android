# Architecture

## Layer map

```
┌─────────────────────────────────────────────────────────────────┐
│ Entry points                                                    │
│   adbtidy/cli.py      Phase 1 CLI                               │
│   adbtidy/ui/*        Phase 2 PySide6 GUI (calls the same core)  │
│   tools/build_exe.py  PyInstaller one-file Windows build         │
└───────────────────────────────┬─────────────────────────────────┘
                                │
┌───────────────────────────────▼─────────────────────────────────┐
│ Orchestration                                                   │
│   probe.py     device -> immutable Snapshot                     │
│   planner.py   Snapshot + Database -> Plan (the safety gate)    │
│   executor.py  Plan -> action log -> restore -> Verification     │
└───────┬──────────────────┬──────────────────┬───────────────────┘
        │                  │                  │
┌───────▼───────┐  ┌───────▼────────┐  ┌──────▼──────────────────┐
│ database.py   │  │ adb.py         │  │ reports.py              │
│ 4-layer rules │  │ ADB transport  │  │ atomic JSON / JSONL I/O │
│ SHA-256 digest│  │ command builder│  └─────────────────────────┘
└───────┬───────┘  └───────┬────────┘
        │                  │
┌───────▼──────────┐  ┌────▼─────────────────────────────────────┐
│ data/            │  │ models.py  (pure dataclass contracts)    │
│  upstream/       │  │ simulator.py (implements AdbLike)        │
│  overrides.json  │  └──────────────────────────────────────────┘
│  guardlist.json  │
│  demo/           │
│ user_data/       │  (machine-local reviews, never shipped)
│ profiles/        │  (per-serial saved plans)
└──────────────────┘
```

## Module responsibilities

| Module | Important job |
|---|---|
| `models.py` | All data contracts (`DeviceInfo`, `Snapshot`, `PackageRule`, `Plan`, `ActionLog`, `Verification`). Defines `validate_package()` — the security boundary for package names. Pure: no I/O. |
| `adb.py` | Finds `adb.exe`; runs it with `shell=False`; parses `adb devices`, `getprop`, `pm list packages`; probes capabilities; builds the exact shell command strings used by both planner and executor. Defines the `AdbLike` protocol. |
| `database.py` | Compiles four data layers into an O(1) lookup dict: upstream UAD → overrides → user reviews → guardlist. Maps UAD `removal` values to our tiers; computes the SHA-256 ruleset digest from all present source files. |
| `classifications.py` | Loads/normalises/saves human reviews in `user_data/classifications.json`. Enforces that a data-owning package can never be SAFE and that CRITICAL is not user-assignable. |
| `profiles.py` | Saves per-serial reviewed plans and computes which profiled packages are installed again after an OTA/reset. |
| `probe.py` | Read-only capture. Produces an immutable `Snapshot`. |
| `planner.py` | Fail-closed single-pass classifier. Emits an action **or** a documented skip for every installed package. Enforces "system apps only", tiers, data-owner flag, SDK bounds and capability downgrade. |
| `executor.py` | Runs commands, interprets `pm` output (return code alone is not enough), falls back to disable, writes append-only JSONL, restores in reverse order, verifies post-state. |
| `reports.py` | Atomic writes via temp-file + `os.replace`, so a crash cannot corrupt the restore inventory. |
| `simulator.py` | In-memory implementation of `AdbLike`. The tests and `demo` command exercise the *production* planner/executor code paths with a fake transport. |
| `paths.py` | Resolves bundled read-only data and writable log/profile directories both from source and from a PyInstaller one-file build. |
| `ui/main.py` | Four-step PySide6 window. Contains no classification logic; delegates to `Planner`/`Executor`. |
| `ui/presentation.py` | Pure row model used by the table. Makes selectable-state decisions testable without Qt. |
| `ui/workers.py` | `QThread` wrapper that streams ADB progress into the UI without blocking the event loop. |
| `ui/classify_dialog.py` | Collects a human review (tier, data-owner flag, reason). Defaults to CAUTION + owns-data so an unreviewed app is never promoted by accident. |

## Data flow

```
phone ──adb──> Snapshot ──> Planner ──> Plan ──"review"──> Executor ──adb──> phone
                  │            │            │                   │
                  │            │            └── plan.json       ├── apply-*.jsonl
                  │            └── ruleset_digest              │   (append-only)
                  └── inventory.json                           └── restore-*.json
                                                                      │
                                                        Verification ◄┘

reconnect after OTA/reset:
profiles/<serial>.json + fresh Snapshot ──> returned_packages()
    ──> Planner(CURRENT database) ──> dry-run Plan ──> user confirms ──> Executor
```

## Dependency direction

Entry points → orchestration → (database, adb, classifications, profiles, reports) → models.
`models` depends on nothing inside the project. `adb` and `simulator` both satisfy `AdbLike`. `database` imports `classifications` (not the other way round), so a user review can refine a rule but can never reach the device directly. This is what makes the engine testable without hardware and keeps the GUI a thin shell over the same logic.
