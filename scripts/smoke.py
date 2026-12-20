"""Exercise the running service in a dedicated disposable Compose project."""

import os
import secrets
import subprocess  # nosec B404
import tempfile
from pathlib import Path
from typing import Any

from baton.service import Identity, client, generate


def compose(*args: str) -> str:
    command = ["docker", "compose", *args]
    raw = subprocess.check_output(command, timeout=150, text=True)  # nosec B603
    return raw.strip()


def check(ok: bool) -> None:
    if not ok:
        raise RuntimeError("service decision mismatch")


def main() -> None:
    if not os.environ.get("COMPOSE_PROJECT_NAME", "").startswith("baton-check-"):
        raise SystemExit("Choose a disposable baton-check- project")

    def operator(op: str, *args: str) -> str:
        return compose("exec", "-T", "api", "state-baton", op, "/state/app.db", *args)

    generation = operator("info")
    tenant = "test-" + secrets.token_hex(4)
    port = int(os.environ.get("APP_PORT", "8792"))
    with tempfile.TemporaryDirectory() as tmp:

        def enroll(role: str) -> None:
            operator("enroll", tenant, role, role, "support", generate(Path(tmp) / role))

        def call(actor: str, op: str, /, **kw: Any) -> dict[str, Any]:
            return client(
                port, Identity(tenant=tenant, actor=actor), Path(tmp) / actor, generation, op, kw
            )

        import sys
        import time

        from baton.domain import verify
        from scripts.trial import build

        root = Path(tmp)
        for role in ["admin", "planner", "reviewer", "operator", "observer", "reader"]:
            enroll(role)
        pin = operator("pin")
        packet, observations = build(root)
        ref = packet.digest()
        check(call("planner", "submit", **packet.model_dump())["reference"] == ref)
        check(call("reviewer", "approve", reference=ref, revision=1)["decision"] == "approved")
        compose("up", "-d", "--force-recreate", "--no-build", "--wait", "--wait-timeout", "100")

        def gate(revision: int, action: str, path: str, expected: int) -> None:
            cmd = [
                sys.executable,
                "-m",
                "baton.cli",
                "gate",
                "--revision",
                str(revision),
                "--port",
                str(port),
                "--",
                tenant,
                "support",
                "operator",
                generation,
                pin,
                ref,
                action,
                str(root / "raw" / path),
                str(root / "operator"),
            ]
            result = subprocess.run(cmd, timeout=30, capture_output=True, check=False)  # nosec B603
            if result.returncode != expected:
                raise RuntimeError(f"gate failed with exit {result.returncode}")

        gate(2, "remove", "target.plan.json", 2)
        gate(2, "remove", "source.plan.json", 0)
        gate(2, "remove", "source.plan.json", 2)

        def observe(name: str, revision: int) -> dict[str, Any]:
            data = observations[name].model_dump()
            data["capture"]["captured"] = int(time.time())
            return call("observer", "observe", revision=revision, reference=ref, observation=data)

        check(observe("detached", 3)["decision"] == "detached")
        gate(4, "adopt", "target.plan.json", 0)
        result = observe("committed", 5)
        check(result["decision"] == "settled" and bool(verify(result["receipt"], pin)))
        check(call("reader", "metrics")["reservations"] == 0)
        check(call("admin", "revoke", actor="planner")["decision"] == "revoked")
        backup = "/state/" + tenant + ".backup"
        restored = "/state/" + tenant + ".recovered"
        operator("backup", backup)
        check(
            compose("exec", "-T", "api", "state-baton", "restore", restored, backup) != generation
        )
        check(compose("exec", "-T", "api", "state-baton", "pin", restored) != pin)
        print(
            "Native Terraform replay, plan pins, restart, replay denial, two permits, signed settlement, revocation and restore verified."
        )
        check(bool(call("admin", "audit")["events"]))


if __name__ == "__main__":
    main()
