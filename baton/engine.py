"""Exact binding reconciliation. No Terraform, network or provider access."""

from collections import Counter, defaultdict

from .schema import Json, Observation, Packet

RULES = {
    "R1": "Remove and import plans disagree with the reviewed mapping",
    "R2": "Another binding exists or an address is occupied",
    "R3": "A binding is missing, misdirected or outside its expected phase",
    "R4": "The maintenance window or unbound time budget is exhausted",
    "R5": "Evidence is partial, stale, inconsistent or no longer frozen",
}
WEIGHTS = {"R1": 65, "R2": 75, "R3": 55, "R4": 60, "R5": 85}
NEXT = {
    "source": "Keep the original binding until the full batch is ready",
    "gap": "Hold other writers. Reconcile the missing binding against the approved import",
    "destination": "Verify the destination and keep the source retired",
    "collision": "Freeze all writers. Identify the authoritative owner before changing state",
    "wrong_target": "Stop and reconcile the object ID with the exact approved address",
    "unknown": "Recapture all workspaces and verify the source ID",
}
type Index = dict[str, list[tuple[str, str]]]


def index(obs: Observation) -> Index:
    owners: Index = defaultdict(list)
    for scope, table in obs.states.items():
        for addr, value in table.items():
            owners[value].append((scope, addr))
    return owners


def classify(found: list[tuple[str, str]], old: tuple[str, str], new: tuple[str, str]) -> str:
    if not found:
        return "gap"
    if len(found) > 1:
        return "collision"
    if found[0] == old:
        return "source"
    return "destination" if found[0] == new else "wrong_target"


def outcome(ref: str, flags: set[str], details: list[Json], phase: str, deadline: int) -> Json:
    return {
        "schema_version": "1",
        "reference": ref,
        "decision": "block" if flags else "allow",
        "phase": phase,
        "rules": sorted(flags),
        "deadline": deadline,
        "risk": min(100, sum(WEIGHTS[r] for r in flags)),
        "weights": {r: WEIGHTS[r] for r in sorted(flags)},
        "totals": dict(Counter(row["status"] for row in details)),
        "bindings": details,
    }


def inspect(
    packet: Packet, observation: Observation, phase: str, now: int, started: int | None = None
) -> Json:
    """Validate a checkpoint against both independently obtained plans and frozen state."""
    if phase not in {"source", "gap", "destination", "restored"}:
        raise ValueError("unknown checkpoint")
    m = packet.manifest
    flags: set[str] = set()
    dest = phase == "destination"
    fresh = phase == "source"
    expected = "source" if phase == "restored" else phase
    baseline = packet.before
    original = baseline.capture
    current = observation.capture
    deadline = m.closes
    if not fresh:
        if started is None or not m.opens <= started <= current.captured:
            flags.add("R5")
        elif phase != "restored":
            deadline = min(started + m.max_gap, deadline)
        if current.sequence <= original.sequence or current.captured < original.captured:
            flags.add("R5")
    elif observation != baseline:
        flags.add("R5")
    if not m.opens <= now < deadline or (fresh and now + m.max_gap > deadline):
        flags.add("R4")
    if (
        not original.complete
        or not current.complete
        or original.freeze != current.freeze
        or set(observation.states) != m.workspaces
        or set(baseline.states) != m.workspaces
        or not 0 <= now - current.captured < 300
        or original.captured > now
        or any(
            not 0 <= original.captured - p.generated < 1800 for p in (packet.remove, packet.adopt)
        )
    ):
        flags.add("R5")
    for space, revision in original.revisions.items():
        latest = current.revisions.get(space, 0)
        if latest < revision or (space in m.witnesses and latest != revision):
            flags.add("R5")
        if (
            space == m.source and phase in {"gap", "destination"} or space == m.target and dest
        ) and latest <= revision:
            flags.add("R5")
        if phase == "gap" and space == m.target and latest != revision:
            flags.add("R5")
    before = index(baseline)
    observed = index(observation)
    rows = []
    left = baseline.states.get(m.source, {})
    right = baseline.states.get(m.target, {})
    if set(packet.remove.changes) != {move.start for move in m.moves} or set(
        packet.adopt.changes
    ) != {move.end for move in m.moves}:
        flags.add("R1")
    permitted = {name: dict(table) for name, table in baseline.states.items()}
    for move in m.moves:
        reason: set[str] = set()
        uid = left.get(move.start)
        here = (m.source, move.start)
        there = (m.target, move.end)
        if not uid:
            reason.add("R5")
        if (
            not uid
            or packet.remove.changes.get(move.start) != uid
            or packet.adopt.changes.get(move.end) != uid
        ):
            reason.add("R1")
        if move.end in right or (uid and before[uid] != [here]):
            reason.add("R2")
        found = observed.get(uid, []) if uid else []
        status = classify(found, here, there) if uid else "unknown"
        if status != expected:
            reason.add("R2" if status == "collision" else "R3")
        if phase in {"gap", "destination"}:
            permitted.get(m.source, {}).pop(move.start, None)
            if dest and uid:
                permitted.get(m.target, {})[move.end] = uid
        flags.update(reason)
        rows.append(
            {
                "start": move.start,
                "end": move.end,
                "status": status,
                "owners": [list(x) for x in sorted(found)[:8]],
                "owner_count": len(found),
                "rules": sorted(reason),
                "next": NEXT[status],
            }
        )
    if permitted != observation.states:
        flags.add("R3")
    return outcome(packet.digest(), flags, rows, phase, deadline)
