# Phase 3 implementation report — reviewed classifications & per-device profiles

## Goal

Close the two gaps that blocked real use after Phase 2:

1. The real Infinix capture had **35 unclassified system packages**. They could not be selected, even when a human could see they were harmless vendor clutter.
2. An OTA update or factory reset can restore removed apps. The GUI already saved a profile, but nothing consumed it.

Both had to work for **any Android brand/version**, without root, and without weakening the guardlist.

## What was built

| File | Responsibility | Why it exists |
|---|---|---|
| `adbtidy/classifications.py` | Load, normalise, save and remove human reviews in `user_data/classifications.json` | Keeps reviews machine-local and user-owned; never shipped with the tool. |
| `adbtidy/database.py` (modified) | Compiles **four** layers: upstream UAD → overrides → user reviews → guardlist | Enforces the key rule: a human may *refine*, never *override*, a critical package. |
| `adbtidy/profiles.py` | Save per-serial plans; compute which profiled apps are installed again | Turns a saved dry run into OTA/reset recovery input. |
| `adbtidy/ui/classify_dialog.py` | Qt form for reviewing a package | Collects explicit human judgement with safe defaults. |
| `adbtidy/ui/main.py` (modified) | **Review app…**, **Forget review**, reconnect prompt, OEM hint in status | Exposes the new engine features without adding classification logic to the GUI. |
| `adbtidy/cli.py` (modified) | `classify`, `unclassify`, `profiles`, `auto-apply`; `--user` on plan/apply/restore | Gives a scriptable, testable path and multi-user support. |
| `adbtidy/planner.py`, `executor.py` (modified) | `enforce_capabilities(..., user)` and `restore(..., user)`; empty-description fix | Keeps restore commands on the same Android user as the apply. |
| `adbtidy/paths.py` (modified) | `classifications_path()`, `profiles_root()` | One place decides writable vs bundled paths, source vs PyInstaller. |
| `tests/test_phase3.py`, `tests/test_ui.py` | 11 new regression tests | Locks in the invariants, including guardlist precedence. |

## Algorithm 1 — the four-layer compiler

`PackageDatabase._compile()` runs once at startup:

```
rules = {}
for entry in upstream_uad_lists:      # layer 1: immutable, 2,400 entries
    rules[package] = rule_from_uad(entry)     # Recommended→SAFE, Advanced/Expert→CAUTION, Unsafe→CRITICAL

for patch in overrides.json:          # layer 2: curated local annotations
    rules[package] = merge(rules.get(package, default_caution), patch)

for patch in user_data/classifications.json:   # layer 3: human reviews
    rules[package] = merge(rules.get(package, new_rule), patch)
    if risk == SAFE and ownsUserData:           # defensive re-check
        risk = CAUTION

for entry in guardlist.json:          # layer 4: ALWAYS LAST
    rules[package] = CRITICAL / NONE / "GUARD: ..."
    if pattern matches(package): same
```

Complexity is O(n) with dict/set lookups. The order is the safety property: moving layer 4 earlier would let a later review re-enable a critical package. A unit test writes a SAFE review for `com.android.systemui` and asserts the planner still skips it as critical.

`digest` hashes the file **names and bytes** of all present source files, including the review file. So a plan built before a review carries a different fingerprint and cannot be confused with one built after it.

### Normalisation invariants (`classifications.normalise`)

- Input keys are whitelisted; unknown fields are dropped.
- Package names go through `validate_package()` — the same regex that guards ADB command construction. A malicious JSON file cannot inject shell text.
- `risk` is restricted to `safe`/`caution`; `critical` is never user-assignable.
- `ownsUserData=true` forces `caution` and appends a note explaining why.
- Every record is stamped `reviewedAt` and `source="user"`.
- Corrupt records are skipped, not fatal; `database.py` repeats the data-owner downgrade in case someone hand-edits the JSON.

## Algorithm 2 — review → selectable

GUI path:

1. User selects a row and clicks **Review app…**. The dialog refuses guardlisted and user-installed packages immediately.
2. `ClassificationDialog.values()` returns tier, data-owner flag, ads flag, reason and notes. Defaults: CAUTION + owns-data **checked** — an unreviewed app is assumed risky.
3. `save_classification()` upserts by package (atomic JSON write via `reports.write_json`).
4. `MainWindow` constructs a fresh `PackageDatabase` and calls `_reload_rows()`. Because the digest changed, the table, tiers and checkboxes all come from the newly compiled rules.
5. The reviewed row becomes selectable: SAFE→pre-ticked, CAUTION→opt-in.

CLI path is the same engine, minus Qt: `python -m adbtidy classify <pkg> --risk ... --no-user-data`. Explicit `--select <pkg>` on `plan` is an explicit opt-in, so CAUTION reviews still require that extra step.

**Forget review** deletes the record and reloads; the row relocks immediately. This makes the whole feature reversible without touching the device.

## Algorithm 3 — profile re-apply after OTA/reset

A saved profile is the reviewed `Plan` JSON, containing package IDs, tiers, reasons and ruleset digest. We deliberately do **not** store a replay list of shell commands.

On reconnect:

```
profile = load_profile(serial)                    # profiles/<safe(serial)>.json
returned = {a.package for a in profile.actions
            if a.action == UNINSTALL and a.package in fresh_snapshot.packages}
if not returned: report "profile intact"; stop

plan = Planner(CURRENT database).build(fresh_snapshot,
                                       selected=returned,
                                       include_caution=True)
plan.ruleset_digest = current_db.digest
show dry run → user confirms → re-probe capabilities → Executor.apply()
```

Why rebuild instead of replay:

- Today's guardlist may now forbid a package that was allowed last month.
- SDK bounds and user reviews may have changed.
- The device may now lack `pm install-existing`, requiring a downgrade to `disable`.
- DISABLE actions are excluded from `returned` because `pm list packages -s/-3` cannot reveal a re-enabled state; those stay manual.

The tool offers the dry run rather than acting silently. A factory reset is a destructive event; surprising the user with background changes would be worse than one extra confirmation.

## Threads and responsiveness

No new ADB work runs on the GUI thread. The profile check uses only local JSON plus the snapshot already captured in `TaskWorker`. The dialog is modal and touches no device. Classification I/O is a small atomic file write.

## Verification performed

### Automated

```
Ran 40 tests in 5.7s
OK
```

Breakdown: 22 engine tests (Phase 1) + 7 GUI tests (Phase 2) + 11 Phase 3 tests + 2 GUI Phase 3 tests within the GUI suite. New tests cover:

- unclassified → reviewed → selectable, and digest changes
- data-owner auto-downgrade
- guardlist beats a SAFE review
- planner emits a command for a reviewed package with an empty description (found and fixed an `IndexError` here)
- review removal relocks the package
- profile round-trip and `returned_packages`
- CLI `auto-apply` dry run rebuilds from current rules
- OEM hint detection (display-only, generic fallback)
- dialog safe defaults, GUI review/forget cycle with a fake dialog, and the reconnect prompt

### Real device metadata (no device changes)

Using `snapshots/infinix.json` (223 packages, Infinix X652A / Android 9):

| Check | Result |
|---|---|
| `plan --select com.transsion.calculator` before review | 0 actions, 223 skips, listed as unclassified |
| After `classify ... --risk safe --no-user-data` | **1 action** — `pm uninstall --user 0 com.transsion.calculator` |
| `classify com.transsion.systemupdate --risk safe --no-user-data` | Refused: guardlisted, OTA updater |
| After `unclassify` + removal of the test review file | Back to 0 actions, original state restored |
| `auto-apply --inventory snapshots\infinix.json` with a temporary profile | Fresh 1-action dry run for `com.transsion.magazineservice`, with "Auto-apply rebuild" warning |

The phone itself was never modified during Phase 3 validation. The temporary review file and temporary profile were deleted afterwards.

## Bugs found and fixed during implementation

1. **Empty description crash.** A reviewed package with no `description` reached `rule.description.splitlines()[0]` in `Planner` and raised `IndexError`. Replaced with a first-non-empty-line search. This also hardens hand-written override entries.
2. **`remove_classification()` NameError.** The robustness rewrite dropped the original record count used for the "was anything removed?" check. Fixed and covered by a test.
3. **GUI table re-sort.** After a review changes a row's tier, the row moves. The test initially selected the old index and tried to forget a different package; the implementation is fine, the test was corrected to look the row up again.
4. **Multi-user drift.** `enforce_capabilities()` and `restore()` still generated `--user 0` commands when a plan used another user. Both now thread the `user` value through.

## Deliberate non-goals for Phase 3

- No silent background re-apply after boot/OTA.
- No community-submitted classification bundles or signature verification.
- GUI remains user 0 (CLI supports `--user <id>`).
- No ad blocking, DNS filtering or firmware modifications — Phase 4 and later.

## Files changed in the working tree

All changes are uncommitted in `C:\win64\Projects\uninstall-unwanted-apps-android`, as before. `user_data/` and `profiles/` are gitignored because they are machine-local state, not source.
