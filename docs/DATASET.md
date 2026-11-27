# The dataset

`PackageDatabase` compiles four independent layers at startup. The three shipped source files are never mutated at runtime; the fourth (user reviews) is machine-local.

## Layer 1 — upstream catalog (immutable)

`data/upstream/uad_lists.json` — a verbatim copy of UAD's 2,400-entry catalog (GPL-3.0, attribution in `data/upstream/SOURCE.md`).

Each entry has: `id`, `list`, `description`, `dependencies`, `neededBy`, `labels`, `removal`. We convert `removal` to our risk tier:

| UAD `removal` | Our tier | Default action |
|---|---|---|
| `Recommended` | SAFE | uninstall |
| `Advanced` | CAUTION | opt-in uninstall |
| `Expert` | CAUTION | opt-in uninstall |
| `Unsafe` | CRITICAL | never |

`description` becomes the human-readable "why" text shown in the dry run and later in the GUI. `dependencies` and `neededBy` are copied into `breaks` so the UI can warn about secondary effects.

## Layer 2 — local overrides

`data/overrides.json` is a list of partial patches keyed by package ID. Fields not supplied are inherited from layer 1. Currently we add:

- `name` — friendly labels
- `ads` — marks advertising/telemetry-related packages for the future ad module
- `oem` — tags such as `transsion`, `infinix`, `tecno`, `itel`
- `notes` — the short reason shown in a plan

These are **real package IDs** sourced from UAD, e.g.:

| Package | What it is | Flag |
|---|---|---|
| `com.transsion.magazineservice.hios` | HiOS lockscreen magazine | ads |
| `com.transsion.phonemaster` | Phone Master | ads |
| `com.transsion.batterylab` | Battery telemetry tied to ad ID | ads |
| `com.transsion.magicshow` | Video player with ads | ads |
| `com.transsion.trancare` | IMEI/app-list/location telemetry | telemetry |
| `com.transsion.stasticalsales` | Phone number + IMSI telemetry | telemetry |
| `com.transsion.health` | Personal data sent to vendor servers | telemetry |
| `net.bat.store` | AHA Games store | ads |

## Layer 3 — user reviews (machine-local)

`user_data/classifications.json` holds reviews written through the GUI's **Review app…** dialog or `python -m adbtidy classify`. It is applied after overrides and before the guardlist.

Invariants enforced in `classifications.normalise()`:

- Only `safe` and `caution` can be assigned — CRITICAL is never user-assignable.
- `ownsUserData=true` forces the tier down to CAUTION, even if the user selected SAFE.
- Every record is stamped with `reviewedAt` and `source="user"`.

A corrupt or hand-edited record cannot break startup: bad records are skipped, and `database.py` re-applies the data-owner downgrade defensively. Removing a review with **Forget review** / `unclassify` immediately relocks the package.

The file is included in the ruleset SHA-256 digest when present, so a plan made before a review cannot be silently reused after one.

## Layer 4 — guardlist (always wins)

`data/guardlist.json` contains:

- `packages` — exact IDs with reasons (launcher, SystemUI, Play Services, WebView, camera, gallery, dialer, SMS, contacts, clock, calendar, download manager, APK installer, Play Store, provisioning, keyguard)
- `patterns` — case-insensitive substrings (`account`, `auth`, `boot`, `keyguard`, `launcher`, `ota`, `recovery`, `telephony`, `webview`, `systemui`)

The guardlist is applied last, so it overrides both upstream and local rules. It sets `risk=CRITICAL`, `action=NONE` and appends `GUARD: <reason>` to the notes.

## Internal model

```json
{
  "package": "com.transsion.magazineservice.hios",
  "name": "HiOS Lockscreen Magazine",
  "category": "oem",
  "risk": "safe",
  "action": "uninstall",
  "ownsUserData": false,
  "description": "...",
  "source": "override",
  "sourceRemoval": "Recommended",
  "breaks": [],
  "ads": true,
  "oem": ["infinix", "tecno", "itel", "transsion"],
  "notes": "Trending news/wallpapers on lockscreen; talks to ad services"
}
```

**Invariant enforced at load time:** no SAFE rule may have `ownsUserData=true`.

## OEM hints

`oem_hint_for()` uses **longest-prefix matching** over a static prefix table (`com.transsion.` → transsion, `com.miui.` → xiaomi, etc.). `detect_oem()` reads `getprop` tokens for a device-level display hint (e.g. `infinix`, `samsung`, `generic`). Both are display metadata only — matching is always by exact package ID, which is the ground truth on the device. An OEM hint never selects or skips a package.

## Adding a package review (works for any brand)

1. Capture the real package list from the phone with `python -m adbtidy probe`.
2. Find packages in the dry run's `unclassified` section (or filter the GUI table to `unclassified`).
3. In the GUI select the row and click **Review app…**, or from CLI run:
   ```powershell
   python -m adbtidy classify com.vendor.promo --risk caution --description "Promo overlay" --no-user-data
   ```
4. Start with `caution`; only choose `safe` after you have checked that it is preinstalled, holds no user data and is not guardlisted.
5. Re-run `plan` / re-capture so the table and digest reflect the review. Use `unclassify` or **Forget review** to undo.
6. Run `python -m unittest discover -s tests -v`.
7. Test on the real device one batch at a time: apply → reboot → check phone functions → restore.

Contributing a review to the *shipped* dataset is different: add a patch to `data/overrides.json` with the same conservative fields and open a pull request with evidence. Never add a package to SAFE without verifying it is preinstalled, holds no user data, and is not in the guardlist.
