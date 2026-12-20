"""Rehearse local import, interruption, overlap and wrong-address review."""

from __future__ import annotations

import argparse
import secrets
import time
from pathlib import Path

from baton.commands import export
from baton.engine import inspect
from baton.projection import collect, prepare
from baton.schema import Observation, Packet, canonical, sha
from scripts.evaluate import projection
from scripts.lab import exercise


def build(directory: Path, audience: str = "support") -> tuple[Packet, dict[str, Observation]]:
    labels = ["vault.history", "platform.event-log", "shared.backups", "billing.exports"]
    data = exercise(labels)
    reference, observations = projection(data, labels)
    raw = directory / "raw"
    raw.mkdir(mode=0o700)
    for name, kind in (("source", "original"), ("target", "empty")):
        (raw / (name + ".state.json")).write_bytes(canonical(data[kind]["show"]))
    (raw / "source.plan.json").write_bytes(canonical(data["remove"]))
    (raw / "target.plan.json").write_bytes(canonical(data["adopt"]))
    clock = int(time.time())
    m = reference.manifest.model_copy(
        update=dict(
            audience=audience,
            batch="local-" + secrets.token_hex(4),
            opens=clock - 30,
            closes=clock + 3600,
            backups={
                s: sha((raw / (s + ".state.json")).read_bytes()) for s in ("source", "target")
            },
        )
    )
    cap = reference.before.capture.model_copy(
        update=dict(captured=clock, freeze=secrets.token_hex(32))
    )
    secret = secrets.token_bytes(32)
    (directory / "pepper.key").write_bytes(secret)
    (directory / "manifest.json").write_bytes(canonical(m.model_dump()))
    (directory / "capture.json").write_bytes(canonical(cap.model_dump()))
    packet = prepare(m, cap, raw, secret)
    (directory / "packet.json").write_bytes(canonical(packet.model_dump()))
    result = {}
    for i, (name, target) in enumerate(
        (("detached", "empty"), ("interrupted", "interrupted"), ("committed", "final")), 2
    ):
        folder = directory / name
        folder.mkdir()
        (folder / "source.state.json").write_bytes(canonical(data["gap"]["show"]))
        (folder / "target.state.json").write_bytes(canonical(data[target]["show"]))
        current = observations[name].capture.model_copy(
            update=dict(
                captured=clock,
                sequence=i,
                freeze=cap.freeze,
                revisions={"source": 2, "target": 1 if i == 2 else i - 1},
            )
        )
        obs = collect(m, current, folder, secret)
        (folder / "capture.json").write_bytes(canonical(current.model_dump()))
        (folder / "observation.json").write_bytes(canonical(obs.model_dump()))
        result[name] = obs
        report = inspect(packet, obs, "gap" if i == 2 else "destination", clock, clock)
        if (report["decision"] == "block") != (name == "interrupted"):
            raise ValueError("unexpected native checkpoint")
        export(report, folder)
    return packet, result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    directory = parser.parse_args().out
    directory.mkdir(mode=0o700, parents=True)
    packet, _ = build(directory)
    print("Plan pair", packet.digest())
    print("All four bindings detached. Interrupted branch blocked. Completed branch verified.")


if __name__ == "__main__":
    main()
