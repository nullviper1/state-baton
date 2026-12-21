"""Two separate permits with independently observed checkpoints between them."""

from __future__ import annotations

import json
import sqlite3
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .engine import inspect
from .schema import Digest, Json, Model, Observation, Packet, Revision, canonical, sha

ROLES = {"admin", "planner", "reviewer", "operator", "observer", "reader"}
PERMISSIONS = {
    "submit": "planner",
    "approve": "reviewer",
    "gate": "operator",
    "observe": "observer",
    "halt": "admin",
    "resolve": "admin",
}
PREFIX = b"state-baton/v1/event/"
LIVE = {"removing", "detached", "importing"}
DONE = {"settled", "cancelled", "reconciled", "restored"}


class Ref(Model):
    reference: Digest


class Change(Ref):
    revision: Revision


class Request(Change):
    action: Literal["remove", "adopt"]
    plan: Digest


class Checkpoint(Change):
    observation: Observation


class Resolution(Checkpoint):
    disposition: Literal["source", "destination"]
    incident: Digest


def reset_after_restore(db: sqlite3.Connection) -> None:
    db.execute("""UPDATE transfers SET phase=CASE WHEN phase IN ('proposed','approved') THEN 'cancelled'
        ELSE 'held' END, revision=revision+1
        WHERE phase NOT IN ('settled','cancelled','restored','reconciled')""")


def refusal(reason: str, ref: str = "") -> Json:
    return dict(decision="block", reason=reason, reference=ref, risk=85, rules=["R5"])


def verify(envelope: Json, pin: str) -> str:
    body = envelope["event"]
    if set(envelope) != {"event", "signature"} or not isinstance(body, dict):
        raise ValueError("receipt envelope")
    raw = PREFIX + canonical(body)
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin)).verify(
            bytes.fromhex(envelope["signature"]), raw
        )
    except InvalidSignature as exc:
        raise ValueError("receipt mismatch") from exc
    return sha(raw)


def valid_authorities(db: sqlite3.Connection, r: sqlite3.Row) -> bool:
    return all(
        db.execute(
            "SELECT 1 FROM identities WHERE tenant=? AND audience=? AND actor=? AND active=1",
            (r["tenant"], r["audience"], actor),
        ).fetchone()
        for actor in (r["planner"], r["reviewer"])
    )


def metrics(db: sqlite3.Connection, scope: tuple[str, str], data: Json) -> Json:
    Model.model_validate(data)
    phases = db.execute(
        "SELECT phase,count(*) AS n FROM transfers WHERE tenant=? AND audience=? GROUP BY phase",
        scope,
    )
    locks = db.execute(
        "SELECT count(*) FROM reservations WHERE tenant=? AND audience=?", scope
    ).fetchone()[0]
    return {
        "decision": "ok",
        "phases": {r["phase"]: r["n"] for r in phases},
        "reservations": locks,
    }


def submit(
    db: sqlite3.Connection, scope: tuple[str, str], actor: str, data: Json, now: int
) -> Json:
    packet = Packet.model_validate(data)
    if packet.manifest.audience != scope[1]:
        return {"decision": "refused"}
    before = packet.before
    review = inspect(packet, before, "source", now)
    if review["decision"] != "allow":
        return review
    ref = packet.digest()
    count = db.execute(
        "INSERT OR IGNORE INTO transfers VALUES(?,?,?,?,?,?,NULL,'proposed',?,?,NULL,1)",
        (
            *scope,
            ref,
            packet.manifest.batch,
            canonical(data),
            actor,
            before.capture.sequence,
            before.capture.captured,
        ),
    ).rowcount
    if count != 1:
        return refusal("batch_exists", ref)
    return {"decision": "proposed", "reference": ref, "revision": 1}


def reserve(
    db: sqlite3.Connection, packet: Packet, scope: tuple[str, str], ref: str, now: int
) -> Json:
    """Claim the workspaces and plans. Returns the review on success, else the refusal."""
    m = packet.manifest
    report = inspect(packet, packet.before, "source", now)
    if report["decision"] != "allow":
        return report
    if any(
        db.execute(
            "SELECT 1 FROM reservations WHERE tenant=? AND workspace=?", (scope[0], w)
        ).fetchone()
        for w in m.workspaces
    ):
        return refusal("workspace_reserved", ref)
    if packet.remove.file == packet.adopt.file or any(
        db.execute("SELECT 1 FROM spent WHERE tenant=? AND file=?", (scope[0], digest)).fetchone()
        for digest in (packet.remove.file, packet.adopt.file)
    ):
        return refusal("plan_already_used", ref)
    if any(
        db.execute(
            "SELECT 1 FROM watermarks WHERE tenant=? AND workspace=? AND serial>?",
            (scope[0], w, serial),
        ).fetchone()
        for w, serial in packet.before.capture.revisions.items()
    ):
        return refusal("state_regressed", ref)
    db.executemany(
        "INSERT INTO spent VALUES(?,?)",
        [(scope[0], v) for v in (packet.remove.file, packet.adopt.file)],
    )
    db.executemany(
        "INSERT OR REPLACE INTO watermarks VALUES(?,?,?)",
        [(scope[0], w, n) for w, n in packet.before.capture.revisions.items()],
    )
    db.executemany(
        "INSERT INTO reservations VALUES(?,?,?,?)",
        [(scope[0], w, scope[1], ref) for w in sorted(m.workspaces)],
    )
    return report


def observe(
    db: sqlite3.Connection,
    row: sqlite3.Row,
    packet: Packet,
    pointer: Checkpoint,
    scope: tuple[str, str],
    ref: str,
    now: int,
) -> tuple[Json, None] | tuple[None, tuple[str, Json, Json, int, int]]:
    """Judge a state snapshot. Returns (refusal, None) or (None, next state)."""
    m = packet.manifest
    phase = row["phase"]
    seq, at, started = row["last_seq"], row["last_at"], row["started"]
    evidence: Json = {}
    report: Json = {}
    obs = pointer.observation
    capture = obs.capture
    if capture.sequence <= seq or capture.captured < at or capture.captured > now:
        return refusal("stale_observation", ref), None
    regressed = any(
        db.execute(
            "SELECT 1 FROM watermarks WHERE tenant=? AND workspace=? AND serial>?",
            (scope[0], w, serial),
        ).fetchone()
        for w, serial in capture.revisions.items()
    )
    if isinstance(pointer, Resolution):
        if phase != "held":
            return refusal("manual_hold_required", ref), None
        # Administrative closure records the observed state only. No new permit.
        target = {k: dict(v) for k, v in packet.before.states.items()}
        if pointer.disposition == "destination":
            for move in m.moves:
                target[m.target][move.end] = target[m.source].pop(move.start)
        if (
            regressed
            or not capture.complete
            or now - capture.captured >= 300
            or obs.states != target
            or any(
                capture.revisions.get(s, 0) < v for s, v in packet.before.capture.revisions.items()
            )
        ):
            return refusal("reconciliation_incomplete", ref), None
        new = "restored" if pointer.disposition == "source" else "reconciled"
        evidence.update(incident=pointer.incident, disposition=pointer.disposition)
    elif phase in {"removing", "importing"}:
        stage = "gap" if phase == "removing" else "destination"
        report = inspect(packet, obs, stage, now, started)
        new = "detached" if phase == "removing" else "settled"
        if regressed or report["decision"] != "allow" or not valid_authorities(db, row):
            new = "held"
            if report["decision"] == "allow":
                report = refusal("state_regressed" if regressed else "inactive_signer", ref)
    else:
        return refusal("unexpected_checkpoint", ref), None
    seq, at = capture.sequence, capture.captured
    if capture.complete and not regressed and set(obs.states) == m.workspaces:
        db.executemany(
            "INSERT OR REPLACE INTO watermarks VALUES(?,?,?)",
            [(scope[0], w, n) for w, n in capture.revisions.items()],
        )
    evidence.update(observation=obs.digest())
    return None, (new, report, evidence, seq, at)


def dispatch(
    db: sqlite3.Connection,
    user: sqlite3.Row,
    op: str,
    data: Json,
    now: int,
    key: Ed25519PrivateKey,
    generation: str,
) -> Json:
    scope = (user["tenant"], user["audience"])
    actor = user["actor"]
    if op not in {"status", "metrics", "history"} and PERMISSIONS.get(op) != user["role"]:
        return {"decision": "refused"}
    if op == "metrics":
        return metrics(db, scope, data)
    if op == "submit":
        return submit(db, scope, actor, data, now)
    if op in {"status", "history"}:
        pointer = Ref.model_validate(data)
    elif op == "observe":
        pointer = Checkpoint.model_validate(data)
    elif op == "resolve":
        pointer = Resolution.model_validate(data)
    elif op == "gate":
        pointer = Request.model_validate(data)
    else:
        pointer = Change.model_validate(data)
    ref = pointer.reference
    ident = (*scope, ref)
    row = db.execute(
        "SELECT * FROM transfers WHERE tenant=? AND audience=? AND reference=?", ident
    ).fetchone()
    if not row:
        return refusal("unknown_batch")
    phase = row["phase"]
    packet = Packet.model_validate_json(row["packet"])
    m = packet.manifest
    if op == "status":
        return {
            "decision": "ok",
            "reference": ref,
            "revision": row["revision"],
            "phase": phase,
            "planner": row["planner"],
            "reviewer": row["reviewer"],
            "packet": packet.model_dump(),
            "deadline": min(m.closes, row["started"] + m.max_gap) if row["started"] else m.closes,
        }
    if op == "history":
        events = db.execute(
            """SELECT event FROM history WHERE tenant=? AND audience=? AND reference=?
             ORDER BY revision DESC LIMIT 30""",
            ident,
        )
        return {
            "decision": "ok",
            "reference": ref,
            "events": [json.loads(r["event"]) for r in events],
        }
    if not isinstance(pointer, Change) or pointer.revision != row["revision"] or phase in DONE:
        return refusal("stale_transition", ref)
    seq, at, started = row["last_seq"], row["last_at"], row["started"]
    reviewer = row["reviewer"]
    evidence: Json = {}
    report: Json = {}
    if op == "approve" and phase == "proposed":
        report = inspect(packet, packet.before, "source", now)
        if report["decision"] != "allow":
            return report
        reviewer = actor
        new = "approved"
    elif isinstance(pointer, Request):
        if not valid_authorities(db, row):
            return refusal("inactive_signer", ref)
        if (
            phase == "approved"
            and pointer.action == "remove"
            and pointer.plan == packet.remove.file
        ):
            report = reserve(db, packet, scope, ref, now)
            if report["decision"] != "allow":
                return report
            new, started = "removing", now
        elif (
            phase == "detached" and pointer.action == "adopt" and pointer.plan == packet.adopt.file
        ):
            if now >= min(started + m.max_gap, m.closes, at + 300):
                return refusal("expired_checkpoint", ref)
            new = "importing"
        else:
            return refusal("phase_or_plan", ref)
        evidence.update(
            action=pointer.action,
            plan=pointer.plan,
            until=min(now + 30, started + m.max_gap, m.closes, at + 300),
        )
        at = now
    elif op == "halt" and phase != "held":
        new = "held" if phase in LIVE else "cancelled"
    elif isinstance(pointer, Checkpoint):
        refused, outcome = observe(db, row, packet, pointer, scope, ref, now)
        if outcome is None:
            assert refused is not None  # nosec B101
            return refused
        new, report, evidence, seq, at = outcome
    else:
        return refusal("unexpected_transition", ref)
    next_revision = pointer.revision + 1
    if new in DONE:
        db.execute("DELETE FROM reservations WHERE tenant=? AND audience=? AND reference=?", ident)
    event = dict(
        schema_version="1",
        tenant=scope[0],
        audience=scope[1],
        generation=generation,
        reference=ref,
        revision=next_revision,
        actor=actor,
        planner=row["planner"],
        reviewer=reviewer,
        phase=new,
        prior=phase,
        at=now,
        report=sha(canonical(report)),
        **evidence,
    )
    signed = {"event": event, "signature": key.sign(PREFIX + canonical(event)).hex()}
    db.execute("INSERT INTO history VALUES(?,?,?,?,?)", (*ident, next_revision, canonical(signed)))
    db.execute(
        """UPDATE transfers SET phase=?,reviewer=?,revision=?,last_seq=?,last_at=?,started=?
        WHERE tenant=? AND audience=? AND reference=?""",
        (new, reviewer, next_revision, seq, at, started, *ident),
    )
    return dict(decision=new, reference=ref, revision=next_revision, receipt=signed, report=report)
