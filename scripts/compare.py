"""Compare non-timing facts after a fresh Terraform replay."""

import sys
from pathlib import Path

from baton.projection import read
from baton.schema import Json


def stable(path: Path) -> Json:
    report = read(path)
    for record in (report["all"], *report["families"].values()):
        for key in ("median_ms", "p95_ms", "local_lab_seconds"):
            record.pop(key, None)
    for key in ("python", "os"):
        report.pop(key)
    return report


if __name__ == "__main__":
    if stable(Path("reports/benchmark.json")) != stable(Path(sys.argv[1])):
        raise SystemExit(
            "Reproduction differs. Inspect inputs, state projection and reference labels."
        )
    print("Every non-timing decision and count matches the reference.")
