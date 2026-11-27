"""Turn any captured inventory into a review spreadsheet.

Brand-agnostic: it reads only the package IDs reported by the device and the
curated database. It never connects to a phone and never removes anything.

Usage:
    python tools/classify_capture.py snapshots/infinix.json capture_review.csv
"""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adbtidy.database import PackageDatabase  # noqa: E402
from adbtidy.models import Snapshot  # noqa: E402
from adbtidy.reports import read_json  # noqa: E402

# Heuristics only *suggest* flags for unclassified packages. They never cause
# an action. A human decides what, if anything, to add to overrides.json.
SUSPICIOUS = {
    "ads": re.compile(r"ads?\b|advert|promo|recommend|sponsor", re.I),
    "telemetry": re.compile(r"telemetry|analytic|statistic|trancare|hamal|logger", re.I),
    "vendor_service": re.compile(r"service|assistant|master|care|store|center|panel", re.I),
}


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2

    snapshot = Snapshot.from_dict(read_json(sys.argv[1]))
    output = Path(sys.argv[2])
    database = PackageDatabase()
    rows: list[dict[str, object]] = []

    for installed in sorted(snapshot.packages, key=lambda p: p.package):
        package = installed.package
        guard = database.guard_reason(package)
        rule = database.rule_for(package)
        hints = [name for name, pattern in SUSPICIOUS.items() if pattern.search(package)]
        if rule:
            hints += [name for name, pattern in SUSPICIOUS.items() if pattern.search(rule.description)]
        hints = sorted(set(hints))

        if guard:
            tier, action = "critical", "none"
            reason = f"guardlist: {guard}"
        elif rule is None:
            tier, action = "unclassified", "none"
            reason = "not in catalog - decide manually, never auto-selected"
        else:
            tier, action = rule.risk.value, rule.action.value
            reason = rule.notes or (rule.description.splitlines()[0] if rule.description else "")

        rows.append({
            "package": package,
            "installedBy": "system" if installed.system else "user",
            "tier": tier,
            "action": action,
            "adsFlag": "yes" if (rule and rule.ads) or "ads" in hints else "no",
            "ownsUserData": "yes" if rule and rule.owns_user_data else "no",
            "heuristics": ",".join(hints),
            "name": rule.name if rule else "",
            "reason": reason[:240],
        })

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    counts: dict[str, int] = {}
    for row in rows:
        key = str(row["tier"])
        counts[key] = counts.get(key, 0) + 1
    print(f"Device: {snapshot.device.brand} {snapshot.device.model} "
          f"(Android {snapshot.device.release}, SDK {snapshot.device.sdk})")
    print(f"Packages: {len(rows)} -> {output}")
    print("Tiers: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print("Next: review the CSV, then add only verified entries to data/overrides.json.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
