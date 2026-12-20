import argparse
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from baton import migrations
from baton.commands import checkpoint, sample, validate_gate
from baton.domain import ROLES, verify
from baton.schema import Json, Packet
from baton.service import BASE, SERVICE, Principal, Service, generate, open_db, provision
from tests import test_service
from tests.test_service import Session

session = test_service.session


@pytest.fixture
def s(session: Session) -> Session:
    for role in ROLES:
        session.enroll(role, role)
    return session


def call(s: Session, who: str, op: str, status: int = 200, /, **kw: Any) -> Json:
    return s.post("call", s.authorize(op, kw, actor=who), status)


def submit(s: Session, batch: str = "wave01", unique: bool = False) -> str:
    m = sample(s.clock.now)
    m["manifest"]["batch"] = batch
    if unique:
        m["remove"]["file"] = "5" * 64
        m["adopt"]["file"] = "6" * 64
    ref = Packet.model_validate(m).digest()
    assert call(s, "planner", "submit", **m)["reference"] == ref
    assert call(s, "reviewer", "approve", reference=ref, revision=1)["decision"] == "approved"
    return ref


def gate(s: Session, ref: str, step: int = 2, code: str = "3") -> Json:
    return call(
        s,
        "operator",
        "gate",
        reference=ref,
        revision=step,
        action="remove" if step == 2 else "adopt",
        plan=code * 64,
    )


def report(s: Session, ref: str, stage: str, revision: int) -> Json:
    return call(
        s,
        "observer",
        "observe",
        reference=ref,
        revision=revision,
        observation=checkpoint(s.clock.now, stage),
    )


def held(s: Session) -> str:
    ref = submit(s)
    assert gate(s, ref)["decision"] == "removing"
    assert report(s, ref, "gap", 3)["decision"] == "detached"
    assert gate(s, ref, 4, "4")["decision"] == "importing"
    assert report(s, ref, "partial", 5)["decision"] == "held"
    return ref


def test_parallel_permits(s: Session) -> None:
    ref = submit(s)
    requests = [
        s.authorize(
            "gate",
            dict(reference=ref, revision=2, action="remove", plan="3" * 64),
            actor="operator",
        )
        for _ in range(5)
    ]
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(lambda r: s.post("call", r), requests))
    assert sorted(r["decision"] for r in results) == ["block"] * 4 + ["removing"]
    assert report(s, ref, "gap", 3)["decision"] == "detached"
    assert gate(s, ref, 4, "4")["decision"] == "importing"
    assert report(s, ref, "destination", 5)["decision"] == "settled"
    assert call(s, "reader", "metrics")["reservations"] == 0
    assert len(call(s, "reader", "history", reference=ref)["events"]) == 5
    assert gate(s, submit(s, "replay"))["reason"] == "plan_already_used"
    assert gate(s, submit(s, "regression", True), code="5")["reason"] == "state_regressed"


def test_partial_requires_reconciled_resolution(s: Session) -> None:
    ref = held(s)
    assert call(s, "reader", "status", reference=ref)["phase"] == "held"
    assert gate(s, submit(s, "second", True), code="5")["reason"] == "workspace_reserved"
    args: Json = dict(
        reference=ref,
        revision=6,
        observation=checkpoint(s.clock.now, "partial"),
        disposition="destination",
        incident="e" * 64,
    )
    assert call(s, "admin", "resolve", **args)["reason"] == "stale_observation"
    args["observation"]["capture"]["sequence"] = 4
    assert call(s, "admin", "resolve", **args)["decision"] == "block"
    args["observation"]["states"]["storage"]["aws_s3_bucket.audit"] = "b" * 64
    assert call(s, "admin", "resolve", **args)["decision"] == "reconciled"
    assert call(s, "reader", "metrics")["reservations"] == 0


def test_halt_restore(s: Session) -> None:
    ref = submit(s)
    gate(s, ref)
    assert call(s, "admin", "halt", reference=ref, revision=3)["decision"] == "held"
    state = sample(s.clock.now)["before"]
    state["capture"]["sequence"] = 2
    assert (
        call(
            s,
            "admin",
            "resolve",
            reference=ref,
            revision=4,
            observation=state,
            disposition="source",
            incident="e" * 64,
        )["decision"]
        == "restored"
    )


def test_cross_role_and_cross_scope(s: Session) -> None:
    data = sample(s.clock.now)
    call(s, "reader", "submit", 403, **data)
    assert call(s, "planner", "submit", unexpected=True)["decision"] == "invalid"
    call(s, "planner", "submit", 403, **sample(s.clock.now, "outside"))
    ref = submit(s)
    call(s, "planner", "approve", 403, reference=ref, revision=1)
    s.store.enroll(
        Principal(actor="guest", tenant="north", role="reader", audience="another"),
        generate(s.root / "north-guest.key"),
    )
    assert call(s, "guest", "status", reference=ref)["reason"] == "unknown_batch"
    s.enroll("guest", "reader", "south")
    request = s.authorize("status", dict(reference=ref), tenant="south", actor="guest")
    assert s.post("call", request)["reason"] == "unknown_batch"
    assert call(s, "admin", "halt", reference=ref, revision=2)["decision"] == "cancelled"


def test_observer_sequence_and_expiry(s: Session) -> None:
    ref = submit(s)
    assert gate(s, ref, 2, "7")["reason"] == "phase_or_plan"
    gate(s, ref)
    obs = checkpoint(s.clock.now, "gap")
    obs["capture"]["sequence"] = 1
    assert (
        call(s, "observer", "observe", reference=ref, revision=3, observation=obs)["reason"]
        == "stale_observation"
    )
    assert report(s, ref, "gap", 3)["decision"] == "detached"
    s.clock.now += 300
    assert gate(s, ref, 4, "4")["reason"] == "expired_checkpoint"
    assert call(s, "reader", "metrics")["reservations"] == 3


@pytest.mark.parametrize("actor", ["planner", "reviewer"])
def test_revocation_mid_window(s: Session, actor: str) -> None:
    ref = submit(s)
    gate(s, ref)
    report(s, ref, "gap", 3)
    call(s, "admin", "revoke", actor=actor)
    assert gate(s, ref, 4, "4")["reason"] == "inactive_signer"


def test_receipt_context_and_expiration(s: Session) -> None:
    ref = submit(s)
    result = gate(s, ref)
    pin = s.store.signer.public_key().public_bytes_raw().hex()
    args = argparse.Namespace(
        pin=pin,
        audience="staff",
        actor="operator",
        reference=ref,
        generation=s.store.generation,
        tenant="north",
        revision=2,
        action="remove",
    )
    validate_gate(result, args, "3" * 64, s.clock.now)
    with pytest.raises(ValueError):
        validate_gate(result, args, "a" * 64, s.clock.now)
    with pytest.raises(ValueError):
        validate_gate(result, args, "3" * 64, s.clock.now + 30)
    result["receipt"]["event"]["action"] = "adopt"
    with pytest.raises(ValueError):
        verify(result["receipt"], pin)


def test_backup_with_active_reservations(s: Session) -> None:
    ref = submit(s)
    gate(s, ref)
    backup = s.root / "image"
    backup.touch()
    with closing(open_db(s.store.path)) as src, closing(open_db(backup)) as dst:
        src.backup(dst)
    recovered = s.root / "recovered"
    provision(recovered, backup)
    assert Service(recovered).generation != s.store.generation
    with closing(open_db(recovered)) as db:
        assert db.execute("SELECT phase FROM transfers").fetchone()[0] == "held"
        assert db.execute("SELECT count(*) FROM reservations").fetchone()[0] == 3
        assert not db.execute("SELECT 1 FROM identities WHERE active=1").fetchone()


def prior(path: Path) -> None:
    path.touch()
    generate(path.with_name(path.name + ".key"))
    with closing(open_db(path)) as db:
        db.executescript(BASE + migrations.V1)
        db.execute("INSERT INTO config VALUES(?,?,0)", ("g" * 43, SERVICE))
        db.execute("INSERT INTO audit VALUES(1,1,'tenant','actor','gate','removing','ref')")
        db.execute(
            "INSERT INTO transfers VALUES('t','p','r','m',?,'a','b','removing',1,1,1,3)",
            (Packet.model_validate(sample(1800000000)).model_dump_json(),),
        )
        db.execute("INSERT INTO reservations VALUES('t','source','p','r')")


def test_rehearse_upgrade(tmp_path: Path) -> None:
    p = tmp_path / "db"
    prior(p)
    with pytest.raises(ValueError):
        Service(p)
    backup = tmp_path / "snapshot"
    assert migrations.upgrade(p, backup) == migrations.CURRENT
    assert migrations.upgrade(p, backup) == migrations.CURRENT
    assert Service(p).generation == "g" * 43
    with closing(open_db(p)) as db, closing(open_db(backup)) as old:
        assert migrations.version(old) == 1
        assert db.execute("SELECT phase FROM transfers").fetchone()[0] == "held"
        assert old.execute("SELECT phase FROM transfers").fetchone()[0] == "removing"
        for name in ["audit", "reservations"]:
            assert (
                db.execute(f"SELECT * FROM {name}").fetchall()
                == old.execute(f"SELECT * FROM {name}").fetchall()
            )


def test_rollback_fault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = tmp_path / "db"
    prior(p)
    monkeypatch.setitem(migrations.UPGRADES, 3, ("INVALID DDL",))
    with pytest.raises(sqlite3.Error):
        migrations.upgrade(p, tmp_path / "backup")
    with closing(open_db(p)) as db:
        assert migrations.version(db) == 1
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='transfers_phase'").fetchone()
        db.execute("PRAGMA user_version=9999")
    with pytest.raises(ValueError):
        migrations.upgrade(p, tmp_path / "future")
