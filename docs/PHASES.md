# Roadmap

## Phase 1 — M1: headless engine ✅ complete

Delivered:

- Three-layer dataset (UAD catalog + overrides + guardlist) with SHA-256 fingerprint
- ADB discovery, device listing, capability probes, read-only inventory capture
- Fail-closed dry-run planner with tier/session/data-owner/SDK gates
- Executor with uninstall→disable fallback, append-only JSONL logs, reverse-order restore, post-action verification
- In-memory ADB simulator and 22 regression tests
- Brand-agnostic capture review tool (`tools/classify_capture.py`)
- Real-device validation of read-only capture on an Infinix X652A (Android 9)
- Offline `demo` command and the documentation set

Acceptance met: simulated apply → verify → restore returns every package to its original state, zero destructive commands outside `pm` package-state operations.

## Phase 2 — M2: desktop GUI ✅ complete

Delivered:

- PySide6 setup wizard: adb resolver, Developer Options / USB Debugging instructions, authorization test, Wi-Fi connect
- Package table: friendly name, category, tier badge, ads flag, data-owner flag, source and "may break" details
- Mandatory dry-run review screen with the exact commands and two confirmations
- Apply in a background Qt thread with streamed log and progress; one-click restore
- In-app explanation of the factory-reset limitation and the backup prompt
- Per-serial profile saved on every successful apply (foundation for Phase 3 auto-reapply)
- 7 headless GUI tests plus offscreen screenshot tooling; 29 tests total

Acceptance met: the GUI calls the same Planner/Executor as the CLI, and an offscreen smoke test builds all four steps, filters the table and captures a screenshot.

## Phase 3 — M3: reviewed classifications & profiles ✅ complete

Delivered:

- Human-reviewed classification store (`user_data/classifications.json`, machine-local, never shipped) applied as the last rule layer **before** the guardlist
- GUI **Review app… / Forget review** workflow; a data-owning review is automatically downgraded to CAUTION and guardlisted/user-installed apps cannot be reviewed into targets
- CLI `classify`, `unclassify`, `profiles` and `auto-apply` commands; dry run is mandatory unless `--confirm` is given
- Per-serial profiles saved from every apply; `auto-apply` detects returned packages and rebuilds a plan from **current** rules instead of replaying stale commands
- `getprop`-based OEM hint (display only — it never gates a decision)
- `--user <id>` on plan/apply/restore for multi-user and work-profile support; GUI remains user 0
- Plans are portable JSON already (`plan --out`, `apply --plan`); no separate import format was needed
- 11 new regression tests (40 total), plus real-capture verification of classify → select → unclassify and auto-apply dry run

Acceptance met on a real 223-package capture: an unclassified package (`com.transsion.calculator`) went from 0 actions to exactly 1 action after review and back to 0 after the review was removed. A guardlisted update package (`com.transsion.systemupdate`) was refused even with a review. `auto-apply` dry run produced a fresh 1-action plan from a saved profile. No device changes were made during these checks.

Deferred: actual OTA-triggered background re-apply (the tool offers the dry run on reconnect instead of acting silently), and community-submitted classification bundles.

## Phase 4 — later

- Ad module: disable OEM ad components, optional DNS-level blocking with one-click revert
- Shizuku-based Android companion for phone-only operation
- Optional documented firmware-debloat branch (requires bootloader unlock + flashing; clearly marked as separate from the supported no-root path)
