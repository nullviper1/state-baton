"""Measure individual binding errors and batch latency against independent local state pulls."""

from __future__ import annotations

import argparse
import platform
import secrets
import statistics
import sys
import time
from collections import defaultdict
from math import ceil
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from baton.engine import inspect
from baton.projection import plan, read, state
from baton.report import dump
from baton.schema import Capture, Json, Manifest, Move, Observation, Packet, canonical, sha
from scripts.corpus import names
from scripts.lab import exercise

SCENARIOS = {
    "committed": ("gap", "final"),
    "not_started": ("original", "empty"),
    "detached": ("gap", "empty"),
    "dual_owner": ("original", "final"),
    "interrupted": ("gap", "interrupted"),
    "misdirected": ("gap", "switched"),
}


def projection(data: Json, labels: list[str]) -> tuple[Packet, dict[str, Observation]]:
    key = secrets.token_bytes(32)
    source = state(data["original"]["show"], key)
    target = state(data["empty"]["show"], key)
    remove = plan(canonical(data["remove"]), "remove", key, source)
    adopt = plan(canonical(data["adopt"]), "adopt", key, target)
    timestamp = max(remove.generated, adopt.generated)
    manifest = Manifest(
        schema_version="1",
        audience="demo",
        batch="move",
        source="source",
        target="target",
        witnesses=[],
        opens=timestamp - 5,
        closes=timestamp + 3600,
        max_gap=900,
        backups={
            name: sha(canonical(group)) for name, group in (("source", source), ("target", target))
        },
        moves=[
            Move(start=f'terraform_data.origin["{s}"]', end=f'terraform_data.destination["{s}"]')
            for s in labels
        ],
    )
    capture = Capture(
        sequence=1,
        captured=timestamp,
        complete=True,
        freeze="e" * 64,
        revisions={"source": 1, "target": 1},
    )
    original = Observation(
        schema_version="1", capture=capture, states={"source": source, "target": target}
    )
    packet = Packet(
        schema_version="1", manifest=manifest, before=original, remove=remove, adopt=adopt
    )
    if inspect(packet, original, "source", timestamp)["decision"] != "allow":
        raise ValueError("real plan pair rejected")
    wrong = plan(canonical(data["wrong"]), "adopt", key, target)
    misdirected = packet.model_copy(update={"adopt": wrong})
    if "R1" not in inspect(misdirected, original, "source", timestamp)["rules"]:
        raise ValueError("misdirected plan accepted")
    later = capture.model_copy(
        update=dict(sequence=2, captured=timestamp + 15, revisions={"source": 2, "target": 2})
    )
    snapshots = {
        name: Observation(
            schema_version="1",
            capture=later,
            states={"source": state(data[a]["show"], key), "target": state(data[b]["show"], key)},
        )
        for name, (a, b) in SCENARIOS.items()
    }
    return packet, snapshots


def analyze(
    data: Json, labels: list[str], repeats: int
) -> tuple[list[dict[str, bool]], list[float], Json]:
    packet, obs = projection(data, labels)
    start = packet.before.capture.captured
    examples: list[dict[str, bool]] = []
    times = []
    details = {}
    for name, (left, right) in SCENARIOS.items():
        src, dst = data[left]["truth"], data[right]["truth"]
        locations: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for workspace, rows in (("source", src), ("target", dst)):
            for address, raw_id in rows.items():
                locations[raw_id].append((workspace, address))
        for _ in range(repeats):
            begin = time.perf_counter_ns()
            report = inspect(packet, obs[name], "destination", start + 15, start)
            times.append((time.perf_counter_ns() - begin) / 1e6)
        missed = 0
        for i, label in enumerate(labels):
            origin = 'terraform_data.origin["' + label + '"]'
            end = 'terraform_data.destination["' + label + '"]'
            oid = data["original"]["truth"][origin]
            true_locations = locations[oid]
            unsafe = true_locations != [("target", end)]
            row = report["bindings"][i]
            if row["start"] != origin or row["owners"] != [
                list(pair) for pair in sorted(true_locations)
            ]:
                raise ValueError("owner mismatch")
            examples.append(
                dict(
                    truth=unsafe,
                    exact=row["status"] != "destination",
                    counts=len(src) != 0 or len(dst) != len(labels),
                    id_only=len(true_locations) != 1 or true_locations[0][0] != "target",
                )
            )
            missed += int(unsafe)
        if (report["decision"] == "block") != bool(missed):
            raise ValueError("unexpected batch decision")
        details[name] = {
            "unsafe": missed,
            "decision": report["decision"],
            "totals": report["totals"],
        }
    return examples, times, details


def metrics(records: list[dict[str, bool]], times: list[float]) -> Json:
    result: Json = {
        "observations": len(records),
        "timed_batches": len(times),
        "median_ms": round(statistics.median(times), 3),
        "p95_ms": round(sorted(times)[ceil(0.95 * len(times)) - 1], 3),
    }

    def ratio(n: int, d: int) -> float | None:
        return round(n / d, 6) if d else None

    for k in ("counts", "id_only", "exact"):
        tp, fp, tn, fn = (
            sum(r["truth"] == a and r[k] == b for r in records)
            for a, b in [(True, True), (False, True), (False, False), (True, False)]
        )
        result[k] = dict(
            tp=tp,
            fp=fp,
            tn=tn,
            fn=fn,
            precision=ratio(tp, tp + fp),
            recall=ratio(tp, tp + fn),
            fpr=ratio(fp, fp + tn),
            f1=ratio(2 * tp, 2 * tp + fp + fn),
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--reuse", action="store_true", help="use previously saved local replay")
    parser.add_argument("--out", type=Path, default=Path("benchmark.json"))
    args = parser.parse_args()
    groups = names(args.root, args.fetch)
    records = []
    times = []
    report: Json = {
        "schema_version": "1",
        "source_sha256": sha(Path("fixtures/sources.json").read_bytes()),
        "python": platform.python_version(),
        "os": platform.system(),
        "terraform": "1.14.7",
        "families": {},
        "unique_bindings": sum(len(g) for g in groups.values()),
        "repetitions": 20,
    }
    for family, labels in groups.items():
        path = args.root / (family + ".json")
        if args.reuse:
            cache = read(path)
            if cache["labels"] != labels:
                raise ValueError("different corpus")
            data = cache["data"]
            elapsed = cache["elapsed"]
        else:
            started = time.perf_counter()
            data = exercise(labels)
            elapsed = time.perf_counter() - started
            path.write_bytes(canonical(dict(labels=labels, data=data, elapsed=elapsed)))
        if data["remove"]["terraform_version"] != report["terraform"]:
            raise ValueError("wrong Terraform version")
        examples, timing, details = analyze(data, labels, 20)
        report["families"][family] = {
            "bindings": len(labels),
            "checkpoints": details,
            "local_lab_seconds": round(elapsed, 2),
            **metrics(examples, timing),
        }
        records.extend(examples)
        times.extend(timing)
    report["all"] = metrics(records, times)
    args.out.write_bytes((dump(report) + "\n").encode())
    print(dump(report["all"]))
    if report["all"]["exact"]["fp"] or report["all"]["exact"]["fn"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
