# Desktop GUI (Phase 2)

## Run it

```powershell
python -m pip install PySide6
python -m adbtidy.ui
```

`adbtidy-gui` is also registered as a console entry point in `pyproject.toml`.

### Windows executable

```powershell
python -m pip install PyInstaller
python tools/build_exe.py
dist\adbtidy-gui.exe
```

The build produces a single ~45 MB `.exe` with the curated `data/` embedded, plus `adb.exe` and its two Windows USB DLLs copied next to it. Logs and per-device profiles are written to `adbtidy-data/` next to the executable, not into the temporary extraction directory. With those files present, a fresh install needs no configuration: the GUI detects the phone itself. If you use a different ADB installation, set `ADB_PATH` or use the Browse button.

## The four steps

### 1. Connect (automatic)

- On launch, and every 3 seconds until success, the GUI locates `adb.exe` (bundled beside the executable first, then the same resolver as the CLI) and lists attached devices. No button press is needed.
- As soon as **one authorized device** is found, it is selected automatically and a read-only inventory (`getprop` + `pm list packages -s/-3`) starts in a background thread. When it finishes, the GUI moves straight to **Step 2 – Select packages** with every installed app in the table.
- If the phone is attached but not authorized, the status explains that you must accept the USB debugging prompt and keeps retrying. If no phone is attached, it waits quietly and retries — no modal popups and no device changes.
- If several phones are authorized, it lists them and asks you to choose one; auto-capture stays off to avoid reading the wrong device.
- **Refresh** repeats the same detection path, and **Capture read-only inventory** remains available as a manual fallback. Optional Wi-Fi pairing via `adb connect host:port` is unchanged.
- Auto-connect only *reads* the device. It never selects packages or executes an uninstall; deletion always requires your choice and the later dry-run/execute confirmations.

### 2. Select packages

A sortable/filterable table with columns: select, package, friendly name, tier, category, ads flag, data-owner flag and source.

| Row type | Checkbox | Why |
|---|---|---|
| SAFE | pre-ticked | Curated bloat/telemetry; no user data |
| CAUTION | available, unticked | Explicit user opt-in required |
| CRITICAL / guardlisted | disabled | Never a target, on any brand |
| unclassified | disabled | Not in the catalog — never auto-selected |
| user-installed | disabled | Outside the product scope |

Selecting a row shows description, source, `breaks` metadata, ads/telemetry and data-owner flags. The row model lives in `ui/presentation.py` — pure Python, so these decisions are unit-tested without Qt.

### Reviewing an unclassified app

**Review app…** opens a form where you record name, category, tier, ads flag, reason and notes. Defaults are deliberately conservative: CAUTION and "owns user data" ticked. Saving writes `user_data/classifications.json`, rebuilds `PackageDatabase` and reloads the table; the reviewed app becomes selectable. **Forget review** removes your record and relocks the app. Guardlisted and user-installed apps are refused before the dialog opens.

The guardlist is compiled *after* user reviews, so no dialog input can make a critical package removable. A review that claims SAFE on a data-owning package is downgraded to CAUTION automatically.

### Reconnect after OTA / factory reset

After a capture, the GUI loads `profiles/<serial>.json`. If any profiled app is installed again, it asks whether to re-apply. Answering yes opens the **Review dry run** step with a plan rebuilt from current rules — not a replay of old commands. Declining leaves the device untouched.

### 3. Review dry run

`Planner` produces the plan and `Plan.to_text()` renders the exact `adb shell` commands. Two checkboxes are mandatory:

1. "I reviewed the exact commands above."
2. "I understand app data is deleted and I made a backup if needed."

A prominent warning explains that a factory reset or some OTA updates restore the app and that a per-device profile is saved for re-apply.

### 4. Execute

- A final modal confirmation states the number of packages.
- `apply` re-checks live device capabilities and downgrades uninstall → disable **before** the first command if restoration is impossible.
- Each action is streamed into the log panel as it happens (`Executor.progress_callback`).
- Post-action verification is summarised: device responsive, guard violations, unexpected disabled packages.
- **Restore all changes** replays the apply log in reverse order.
- **Save log as…** exports the JSON action log.

## Threading model

ADB calls are slow enough to freeze a UI. `ui/workers.py` defines `TaskWorker(QThread)`; the task callable receives a `say(str)` callback wired to a Qt signal. Results come back via `succeeded`, failures via `failed`. Inventory capture, apply, restore and verification all run in a worker. The only device call on the main thread is the 3-second auto-connect `adb devices` poll, bounded to 5 seconds so a stuck ADB server cannot hang the window; failures become status text and bounded retries instead of modal dialogs.

## Why the GUI cannot bypass safety

The GUI contains **no package classification logic of its own**. `package_rows()` only renders decisions already made by `PackageDatabase` and the guardlist, and `build_plan()` calls the same `Planner` used by the CLI. Tier gating, data-owner checks, SDK bounds and capability downgrades therefore behave identically in both interfaces.

## Tests

```powershell
$env:QT_QPA_PLATFORM='offscreen'
python -m unittest discover -s tests -v
```

GUI tests cover pure row decisions, table population/filtering, the four-step stack widget, auto-connect/auto-capture, retry when ADB is missing, review/forget behaviour, the profile prompt and offscreen rendering. `tools/capture_gui_preview.py` writes `demo_output/gui_setup.png` and `demo_output/gui_packages.png` for visual review without a display. `python tools/verify_autoconnect.py` performs a real read-only auto-connect check with an attached phone. The full suite is 43 tests.
