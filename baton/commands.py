"""Local projection, offline checks and the online, one-shot gate."""

from __future__ import annotations

import argparse
import os
import secrets
import time
from pathlib import Path
from typing import Any

from .domain import verify
from .engine import RULES, inspect
from .migrations import upgrade
from .projection import collect, file_bytes, prepare, read
from .report import dump, render, sarif
from .schema import Capture, Json, Manifest, Observation, Packet, sha


def configure(commands: argparse._SubParsersAction[Any]) -> None:
    p = commands.add_parser(
        "gate", help="consume a reviewed transition against a specific saved plan JSON"
    )
    for name in ("tenant", "audience", "actor", "generation", "pin", "reference"):
        p.add_argument(name)
    p.add_argument("action", choices=["remove", "adopt"])
    p.add_argument("plan", type=Path)
    p.add_argument("key", type=Path)
    p.add_argument("--revision", type=int, required=True)
    p.add_argument("--port", type=int, default=8792)
    for op in ("collect", "prepare"):
        p = commands.add_parser(op)
        for name in ("manifest", "capture", "directory", "pepper"):
            p.add_argument(name, type=Path)
    p = commands.add_parser("check")
    p.add_argument("packet", type=Path)
    p.add_argument("--observation", type=Path)
    p.add_argument("--started", type=int)
    p.add_argument(
        "--phase", choices=["source", "gap", "destination", "restored"], default="source"
    )
    p.add_argument("--at", type=int)
    p.add_argument("--out", type=Path, required=True)
    p = commands.add_parser("upgrade")
    p.add_argument("db", type=Path)
    p.add_argument("backup", type=Path)
    p = commands.add_parser("verify")
    p.add_argument("receipt", type=Path)
    p.add_argument("pin")
    commands.add_parser("pepper").add_argument("file", type=Path)
    commands.add_parser("schema")


def validate_gate(response: Json, args: argparse.Namespace, plan: str, now: int) -> None:
    signed = response["receipt"]
    verify(signed, args.pin)
    event = signed["event"]
    expected = dict(
        audience=args.audience,
        actor=args.actor,
        reference=args.reference,
        generation=args.generation,
        tenant=args.tenant,
        revision=args.revision + 1,
        action=args.action,
        plan=plan,
        phase="removing" if args.action == "remove" else "importing",
    )
    if (
        response["decision"] != expected["phase"]
        or any(event[k] != v for k, v in expected.items())
        or not event["at"] <= now < event["until"]
    ):
        raise ValueError("permit mismatch")


def export(report: Json, out: Path) -> None:
    out.mkdir(exist_ok=True, parents=True)
    table = [
        ("Checkpoint", report["phase"]),
        ("Decision", report["decision"].upper()),
        ("Risk", str(report["risk"])),
        ("Packet", report["reference"]),
        ("Deadline UTC epoch", str(report["deadline"])),
    ]
    table.extend((code, RULES[code]) for code in report["rules"])
    table.extend((state, str(n)) for state, n in sorted(report["totals"].items()))
    for row in report["bindings"]:
        names = [x + " / " + y for x, y in row["owners"]]
        summary = f"{row['start']} → {row['end']} | seen in " + (
            ", ".join(names) or "no observed state"
        )
        table.append((row["status"], summary + " | " + row["next"]))
    for name, text in {
        "check.json": dump(report),
        "check.sarif": dump(sarif("state-baton", [report], RULES)),
        "review.html": render("State Baton", table),
    }.items():
        (out / name).write_bytes((text + "\n").encode())


def execute(args: argparse.Namespace) -> None:
    match args.op:
        case "prepare" | "collect":
            fn = prepare if args.op == "prepare" else collect
            result = fn(
                Manifest.model_validate(read(args.manifest)),
                Capture.model_validate(read(args.capture)),
                args.directory,
                file_bytes(args.pepper),
            )
            print(dump(result.model_dump()))
        case "gate":
            from .service import Identity, client

            digest = sha(file_bytes(args.plan))
            result_data = client(
                args.port,
                Identity(tenant=args.tenant, actor=args.actor),
                args.key,
                args.generation,
                "gate",
                dict(
                    reference=args.reference,
                    revision=args.revision,
                    action=args.action,
                    plan=digest,
                ),
            )
            validate_gate(result_data, args, digest, int(time.time()))
            print(dump(result_data))
        case "schema":
            print(dump(Packet.model_json_schema()))
        case "pepper":
            fd = os.open(
                args.file, os.O_CREAT | os.O_WRONLY | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
            )
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
        case "upgrade":
            print(upgrade(args.db, args.backup))
        case "verify":
            print(verify(read(args.receipt), args.pin))
        case "check":
            packet = Packet.model_validate(read(args.packet))
            if (args.phase == "source") != bool(args.observation is None):
                raise ValueError("wrong observation mode")
            observation = (
                packet.before
                if args.observation is None
                else Observation.model_validate(read(args.observation))
            )
            now = int(time.time()) if args.at is None else args.at
            report = inspect(packet, observation, args.phase, now, args.started)
            report.update(
                historical=args.at is not None, evaluated=now, observation=observation.digest()
            )
            export(report, args.out)
            print(dump(report))
            if report["decision"] != "allow":
                raise SystemExit(1)
        case _:
            raise ValueError("unknown command")


def sample(now: int, audience: str = "staff") -> Json:
    source = {"aws_s3_bucket.archive": "a" * 64, "aws_s3_bucket.logs": "b" * 64}
    target = {"aws_s3_bucket.cold": "a" * 64, "aws_s3_bucket.audit": "b" * 64}
    return dict(
        schema_version="1",
        manifest=dict(
            schema_version="1",
            audience=audience,
            batch="split-042",
            source="shared",
            target="storage",
            witnesses=["archive"],
            opens=now - 30,
            closes=now + 1800,
            max_gap=600,
            moves=[dict(start=a, end=b) for a, b in zip(source, target, strict=True)],
            backups=dict(shared="d" * 64, storage="e" * 64),
        ),
        before=dict(
            schema_version="1",
            capture=dict(
                sequence=1,
                captured=now,
                complete=True,
                freeze="f" * 64,
                revisions=dict(shared=19, storage=7, archive=5),
            ),
            states=dict(shared=source.copy(), storage={}, archive={}),
        ),
        remove=dict(file="3" * 64, generated=now, changes=source),
        adopt=dict(file="4" * 64, generated=now, changes=target),
    )


def checkpoint(now: int, phase: str) -> Json:
    packet = sample(now)
    obs: Json = packet["before"]
    obs["capture"]["sequence"] = 2 if phase == "gap" else 3
    obs["capture"]["revisions"]["shared"] += 1
    obs["states"]["shared"] = {}
    if phase != "gap":
        obs["capture"]["revisions"]["storage"] += 1
        obs["states"]["storage"] = packet["adopt"]["changes"]
        if phase == "partial":
            obs["states"]["storage"].pop("aws_s3_bucket.audit")
    return obs


def demo() -> None:
    now = 1800000000
    sample_packet = Packet.model_validate(sample(now))
    obs = Observation.model_validate(checkpoint(now + 30, "partial"))
    report = inspect(sample_packet, obs, "destination", now + 30, now)
    print(
        dump(
            {
                "decision": report["decision"],
                "rules": report["rules"],
                "totals": report["totals"],
                "attention": [r["end"] for r in report["bindings"] if r["rules"]],
            }
        )
    )
