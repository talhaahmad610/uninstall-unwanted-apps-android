# How it works

## 1. The no-root primitive

Android's `shell` ADB identity is allowed to change package state for the current user via `pm` (the Android package manager). That is an ordinary user-space IPC to `PackageManagerService` — not a kernel or filesystem privilege escalation.

| Command | Effect | Data |
|---|---|---|
| `pm uninstall --user 0 <pkg>` | Marks the package uninstalled for user 0. It disappears from the launcher and cannot run for that user. | **Data for user 0 is deleted.** This is the wanted behaviour for bloatware. |
| `pm disable-user --user 0 <pkg>` | Sets the package's enabled state to disabled for user 0. | Data is preserved. Used only as a fallback. |
| `pm install-existing --user 0 <pkg>` | Re-links a system package that was uninstalled for a user. | Restores the app, **not** its old data. |
| `pm enable --user 0 <pkg>` | Re-enables a disabled package. | Data was never removed. |

The APK still physically exists in the read-only `/system` partition. Removing it from there requires root or a flashed image — deliberately out of scope. Everything the tool does is per-user state in `/data`, which is why it is reversible without a backup of the firmware.

## 2. Why uninstall is the default and disable is the fallback

The product requirement is "remove the app **and its data**, permanently in daily use". `pm disable-user` would leave the app's databases, caches and preferences behind, so it does not satisfy that requirement. Therefore:

- SAFE tier → `pm uninstall --user 0`.
- If the device returns `Failure [...]` (some OEMs block uninstall for selected system apps), the executor retries with `pm disable-user --user 0` and records `fallbackFrom: "uninstall"` in the log. The user is told this was a partial result.
- If the Android version cannot `pm install-existing` (capability probe), the planner downgrades SAFE actions to disable **before execution** and adds a warning. This preserves reversibility on older Android versions.
- The check is performed **twice**: once when the plan is built (offline best guess) and again against the live phone in `apply` via `Planner.enforce_capabilities()`. A plan from another machine can never smuggle an irreversible uninstall through.

## 3. Why a factory reset brings apps back

A factory reset wipes `/data` and restores the stock system image. Our uninstall state lives in `/data`, so it is erased. Android verifies `/system` at boot, so changing it requires an unlocked bootloader and a flashed/modified image.

Consequences, stated plainly:

- An uninstall survives reboots and usually survives an OTA (OTA keeps `/data`), though some OEM updates re-add packages.
- It does **not** survive a factory reset.
- The tool stores a per-device profile. On reconnect it detects apps that came back and **offers a fresh dry run** built from current rules. It never re-applies silently, and a factory-reset profile still requires your confirmation.

## 4. The planner algorithm (fail-closed single pass)

For each installed package, in sorted order:

1. **User-installed?** `pm list packages -3` packages are skipped unconditionally. This closes a real hole found in testing: upstream UAD marks `com.whatsapp` as "Recommended", and without this check it would have been uninstalled.
2. **Guardlist match?** Exact package lookup first, then case-insensitive substring patterns (`account`, `auth`, `boot`, `keyguard`, `launcher`, `ota`, `recovery`, `telephony`, `webview`, `systemui`). Skipped as CRITICAL.
3. **Database rule?** Layers are upstream → overrides → user reviews → guardlist. No rule → `unclassified`, never auto-selected until a human reviews it.
4. **Tier check:** CRITICAL → skipped. CAUTION → skipped unless explicitly opted in.
5. **Selection check:** if a `--select` list was supplied, anything outside it is skipped.
6. **Data-owner check:** `ownsUserData=true` → skipped. Derived from a package-name heuristic (`gallery`, `camera`, `mms`, `messag`, `contact`, `note`, `browser`, `calendar`, `filemanager`, `dialer`, `launcher`, `download`, `photo`, `mail`, `cloud`, `backup`, `sync`, plus common chat apps).
7. **SDK bounds:** optional `minSdk`/`maxSdk` fields.
8. **Capability downgrade:** uninstall → disable if restoration is unavailable.
9. **Emit** a `PlannedAction` containing the exact shell string.

Every package ends in either an explicit action or an explicit skip with a readable reason. There is no implicit "do nothing because we forgot to handle it" branch. Complexity is O(n) with set/dict lookups.

`Plan.to_text()` prints those exact shell strings. Planner and executor call the **same** command-builder functions (`cmd_uninstall`, `cmd_disable`, ...), so the dry run cannot drift from what actually executes.

## 5. Safety details that are easy to miss

- **Host-side injection:** `subprocess.run` is called with an argv list and `shell=False`. No host shell exists to interpret metacharacters.
- **Device-side injection:** every package name must match `^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$` in `validate_package()`. Strings like `com.x; rm -rf /` are rejected before a command is built. (Single-segment names such as `android` are valid and accepted.)
- **Exit code is not truth:** `pm uninstall` can return exit code 0 while printing `Failure [...]`. `command_succeeded()` inspects stdout+stderr for failure markers before declaring success.
- **Guardlist precedence:** applied *after* overrides and user reviews, so neither a dataset edit nor a human review can make a critical package removable.
- **Reviewed data is local:** user classifications live in `user_data/`, are never shipped, and cannot assign the CRITICAL tier. A review that claims `safe` on a data-owning package is downgraded to CAUTION automatically.
- **Ruleset fingerprint:** SHA-256 of the shipped data files plus the user review file when present, recorded in snapshots, plans and logs. You can always tell which rule set produced an action.
- **Atomic persistence:** JSON outputs are written to a temp file in the same directory and `os.replace`d into place. JSONL action events are flushed and `fsync`ed, so a killed process leaves a usable log.
- **Verification after apply:** `pm list packages -d` is compared with the guardlist and with the set of packages we intentionally disabled; any mismatch is reported as unhealthy.

## 6. Restore semantics

Restore iterates the apply log **in reverse order**:

- an uninstalled app → `pm install-existing --user 0 <pkg>`
- a disabled app → `pm enable --user 0 <pkg>`

App data is intentionally not reconstructed. For the bloatware we target, that data is what the user wanted deleted. If you need it back, use the phone's own cloud/local backup made before the first apply.

## 7. Testing strategy

`SimulatorAdb` implements the same `AdbLike` protocol as the real `Adb` class. It holds in-memory sets for base packages, hidden (uninstalled-for-user) packages and disabled packages, and parses the same `pm` command strings. The production planner/executor run unchanged against it.

The 22 regression tests cover:

- injection rejection and exit-code parsing
- dataset integrity (2,400+ entries, stable digest, guardlist overriding upstream)
- no SAFE rule owning user data
- user-installed app exclusion
- guardlist / unclassified / caution skips
- capability downgrade
- apply → verify → restore round trip
- uninstall-failure fallback
- log durability and the offline demo command
- live-capability downgrade of an already-reviewed plan
- both capture formats (real `probe` objects and demo strings)
- Android 9 capability probe and OTA-updater guardlist

## 8. Real-device validation (Infinix X652A, Android 9 / SDK 28)

A read-only `probe` captured **223 packages**; no changes have been applied to that phone. Findings that changed the code:

1. **`pm help` lies on Android 9.** It does not list `install-existing`, but invoking the verb with no arguments returns `Error: package name not specified`, proving it exists. A help-only probe would have silently downgraded every removal to `disable`, keeping all bloatware data. `parse_install_existing_support()` now combines both signals and has a regression test.
2. **Upstream SAFE was too broad for daily use.** Gmail, Maps, YouTube, Spotify and games were pre-selected. They are now CAUTION (explicit opt-in) via `data/overrides.json`; the real-device SAFE tier contains only 25 bloatware/telemetry entries.
3. **The real OTA package is not in the upstream catalog.** `com.transsion.systemupdate` is now an exact guardlist entry. `com.transsion.plat.appupdate` was downgraded from SAFE to CAUTION because its scope could not be verified offline.
4. **Capture format mismatch.** Real snapshots store `{"package": ..., "system": ...}` objects; `installed_from_capture()` now accepts objects, plain strings and `userPackages` so offline planning works on any captured inventory.
5. **False guard violation.** The phone already had `com.google.android.webview` disabled before we ran. The first verifier blamed our run. `ActionLog.baselineDisabled` now snapshots pre-existing disabled packages before the first action, and verification reports only *new* violations.
6. **Stale digest in plans.** An old inventory carried an old ruleset digest into a newly built plan, causing a false "rules changed" warning. `cmd_plan` now stamps the current database digest.

A controlled single-package test was executed on the phone: `com.transsion.magazineservice` was uninstalled with `pm uninstall --user 0`, verification confirmed it disappeared, then `pm install-existing --user 0` restored it. The device is back to its original state. That run is what exposed finding 5.

The dry run on that capture produces 25 uninstall actions, 198 documented skips, and zero actions on guarded, unclassified or user-installed packages.

Phase 3 review validation on the same capture (metadata only — **no device changes**):

- `com.transsion.calculator` was unclassified → 0 actions; after `classify --risk safe --no-user-data` → exactly 1 action; after `unclassify` → 0 actions again.
- `classify com.transsion.systemupdate --risk safe --no-user-data` was refused because the guardlist wins over reviews.
- A saved profile for `com.transsion.magazineservice` plus the current capture produced a fresh 1-action `auto-apply` dry run.

## 9. How profile re-apply works (Phase 3)

1. Every successful apply saves `profiles/<serial>.json` — the reviewed plan (package IDs, tiers, reasons, digest), not a blob of executed shell strings.
2. On reconnect, capture a fresh snapshot and intersect the profile's UNINSTALL actions with the currently installed packages. DISABLE actions are excluded: `pm list packages` cannot tell us whether a package was re-enabled.
3. If nothing returned, report that the profile is intact. If packages returned, feed that set into the **current** `Planner` with `include_caution=True`, stamp the current digest and show a dry run.
4. The user confirms (GUI checkboxes or CLI `--confirm`); live capabilities are re-probed and may downgrade uninstall → disable; only then does `Executor` run.

This rebuild is deliberate: a plan from last month may conflict with today's guardlist, SDK bounds or user reviews. Replaying its stored command string would bypass every one of those gates.

## 10. Current limitations

- OTA/factory-reset re-apply is offered as a dry run on reconnect, not performed silently in the background.
- `--user <id>` works in CLI plan/apply/restore; the GUI still targets user 0.
- Reviewed classifications are local to one machine; there is no community bundle import/export yet.
- No ad-related system settings or DNS blocking (Phase 4).
- No root/firmware branch is supported in this repository.
