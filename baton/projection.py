"""Project terraform show -json output on the runner without forwarding values."""

from __future__ import annotations

import hmac
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .schema import Capture, Json, Manifest, Observation, Packet, Plan, canonical, sha


def pairs(values: list[tuple[str, Any]]) -> Json:
    if len(dict(values)) != len(values):
        raise ValueError("duplicate JSON field")
    return dict(values)


def decode(blob: bytes) -> Json:
    data = json.loads(blob, object_pairs_hook=pairs)
    if not isinstance(data, dict):
        raise ValueError("object required")
    return data


def file_bytes(path: Path) -> bytes:
    with path.open("rb") as source:
        raw = source.read(64 * 1024**2 + 1)
    if len(raw) > 64 * 1024**2:
        raise ValueError("artifact too large")
    return raw


def read(path: Path) -> Json:
    return decode(file_bytes(path))


def identity(row: Json, identifier: object, key: bytes) -> str:
    if len(key) < 32 or not isinstance(identifier, str) or not identifier.strip():
        raise ValueError("unknown identity")
    provider, kind = row["provider_name"], row["type"]
    if not isinstance(provider, str) or not provider or not isinstance(kind, str) or not kind:
        raise ValueError("missing type")
    return hmac.digest(
        key, canonical(["state-baton/v1", provider, kind, identifier]), "sha256"
    ).hex()


def state(data: Json, key: bytes) -> dict[str, str]:
    if (
        data.get("format_version") != "1.0"
        or "resource_changes" in data
        or "planned_values" in data
    ):
        raise ValueError("expected separate state show file")
    result = {}

    def visit(module: Json) -> None:
        for row in module.get("resources", []):
            if row["mode"] == "data":
                continue
            address = row["address"]
            if row["mode"] != "managed" or address in result or row.get("deposed"):
                raise ValueError("unsupported state entry")
            result[address] = identity(row, row["values"]["id"], key)
        for child in module.get("child_modules", []):
            visit(child)

    if "values" in data:
        visit(data["values"]["root_module"])
    elif set(data) - {"format_version", "terraform_version"}:
        raise ValueError("unrecognized empty state")
    return result


def plan(blob: bytes, side: str, key: bytes, baseline: dict[str, str]) -> Plan:
    data = decode(blob)
    if (
        data.get("format_version") != "1.2"
        or data.get("complete") is not True
        or data.get("applyable") is not True
        or data.get("errored") is not False
        or data.get("resource_drift")
        or data.get("deferred_changes")
        or data.get("action_invocations")
        or any(c.get("status") != "pass" for c in data.get("checks", []))
        or any(o["actions"] != ["no-op"] for o in data.get("output_changes", {}).values())
    ):
        raise ValueError("incomplete plan or unrelated drift")
    changes: dict[str, str] = {}
    seen: set[str] = set()
    prior: dict[str, str] = {}
    for row in data["resource_changes"]:
        address = row["address"]
        c = row["change"]
        actions = c["actions"]
        if (
            row["mode"] != "managed"
            or row.get("previous_address")
            or row.get("deposed")
            or address in seen
            or c.get("generated_config")
            or c.get("replace_paths")
        ):
            raise ValueError("unexpected state operation")
        seen.add(address)
        if "importing" in c:
            if side != "adopt" or actions != ["no-op"] or c.get("after_unknown"):
                raise ValueError("impure import")
            expected = identity(row, c["importing"]["id"], key)
            if (
                identity(row, c["after"]["id"], key) != expected
                or identity(row, c["before"]["id"], key) != expected
            ):
                raise ValueError("import id is not the state id")
            changes[address] = expected
        else:
            prior[address] = identity(row, c["before"]["id"], key)
            if side == "remove" and actions == ["forget"] and c.get("after") is None:
                changes[address] = prior[address]
            elif actions != ["no-op"] or identity(row, c["after"]["id"], key) != prior[address]:
                raise ValueError("only forget and pure import supported")
    if prior != baseline:
        raise ValueError("plan does not describe complete independent state")
    when = datetime.fromisoformat(data["timestamp"])
    if when.tzinfo is None:
        raise ValueError("timezone required")
    return Plan(file=sha(blob), generated=int(when.timestamp()), changes=changes)


def collect(manifest: Manifest, capture: Capture, directory: Path, key: bytes) -> Observation:
    return Observation(
        schema_version="1",
        capture=capture,
        states={
            name: state(read(directory / (name + ".state.json")), key)
            for name in sorted(manifest.workspaces)
        },
    )


def prepare(manifest: Manifest, capture: Capture, directory: Path, key: bytes) -> Packet:
    before = collect(manifest, capture, directory, key)
    return Packet(
        schema_version="1",
        manifest=manifest,
        before=before,
        remove=plan(
            file_bytes(directory / (manifest.source + ".plan.json")),
            "remove",
            key,
            before.states[manifest.source],
        ),
        adopt=plan(
            file_bytes(directory / (manifest.target + ".plan.json")),
            "adopt",
            key,
            before.states[manifest.target],
        ),
    )
