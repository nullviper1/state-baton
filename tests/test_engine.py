import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from baton import cli
from baton.commands import checkpoint, sample
from baton.engine import inspect
from baton.projection import decode, plan, prepare, read, state
from baton.schema import Json, Observation, Packet, canonical
from scripts.evaluate import metrics
from scripts.verify import main, replay

NOW = 1800000000
KEY = b"x" * 32
ROW = dict(
    address="terraform_data.one",
    mode="managed",
    type="terraform_data",
    provider_name="terraform.io/builtin/terraform",
)
RESOURCE = {**ROW, "values": {"id": "a-private-object", "data": "private-sentinel"}}


def manifest() -> Json:
    return dict(
        format_version="1.0",
        values=dict(root_module=dict(child_modules=[{"resources": [RESOURCE]}])),
    )


def raw(importing: bool) -> Json:
    values = dict(id="a-private-object", data="private-sentinel")
    change: Json = dict(actions=["forget"], before=values, after=None)
    if importing:
        change.update(actions=["no-op"], after=values, importing={"id": values["id"]})
    return dict(
        format_version="1.2",
        complete=True,
        applyable=True,
        errored=False,
        timestamp="2027-01-15T08:00:00Z",
        resource_changes=[{**ROW, "change": change}],
        prior_state=manifest(),
    )


@pytest.mark.parametrize(
    "case", json.loads(Path("fixtures/benchmark_data.json").read_bytes()), ids=lambda x: x["name"]
)
def test_case(case: Json) -> None:
    assert replay(case) == case["expect"]


def test_schema_and_exports() -> None:
    main()
    assert (
        metrics([dict(truth=False, counts=True, exact=False, id_only=False)], [1.0])["counts"]["fp"]
        == 1
    )


def test_packet_projection_separates_plan_prior_state(tmp_path: Path) -> None:
    m = sample(NOW)
    m["manifest"]["moves"] = [{"start": ROW["address"], "end": ROW["address"]}]
    p = Packet.model_validate(m)
    for name in ("shared", "storage", "archive"):
        (tmp_path / (name + ".state.json")).write_bytes(
            canonical(manifest() if name == "shared" else {"format_version": "1.0"})
        )
    for name in ("shared", "storage"):
        (tmp_path / (name + ".plan.json")).write_bytes(canonical(raw(name == "storage")))
    result = prepare(p.manifest, p.before.capture, tmp_path, KEY)
    assert result.remove.changes == result.adopt.changes
    assert not result.before.states["storage"]
    for value in ("private-sentinel", "a-private-object"):
        assert value not in result.model_dump_json()
    assert inspect(result, result.before, "source", NOW)["decision"] == "allow"
    assert state(manifest(), b"y" * 32) != state(manifest(), KEY)


@pytest.mark.parametrize(
    "attr", ["resource_drift", "deferred_changes", "action_invocations", "errored"]
)
def test_partial_plan(attr: str) -> None:
    data = raw(True)
    data[attr] = True
    with pytest.raises(ValueError):
        plan(canonical(data), "adopt", KEY, {})


@pytest.mark.parametrize(
    "mutation",
    [
        "delete",
        "create",
        "update",
        "replace",
        "id",
        "hidden",
        "different",
        "mode",
        "move",
        "duplicate",
    ],
)
def test_plan_rejections(mutation: str) -> None:
    data = raw(True)
    record = data["resource_changes"][0]
    c = record["change"]
    match mutation:
        case "id":
            c["importing"]["id"] = ""
        case "hidden":
            c["after_unknown"] = dict(id=True)
        case "different":
            c["importing"]["id"] = "alias"
        case "mode":
            record["mode"] = "data"
        case "move":
            record["previous_address"] = "terraform_data.old"
        case "duplicate":
            data["resource_changes"].append(record)
        case _:
            c["actions"] = [mutation]
    with pytest.raises(ValueError):
        plan(canonical(data), "adopt", KEY, {})


def test_malformed_state() -> None:
    with pytest.raises(ValueError):
        state(raw(False), KEY)
    with pytest.raises(ValueError):
        state(manifest(), b"short")
    with pytest.raises(ValueError):
        state(
            dict(format_version="1.0", values={"root_module": {"resources": [RESOURCE, RESOURCE]}}),
            KEY,
        )
    with pytest.raises(ValueError):
        decode(b'{"a":1,"a":2}')
    with pytest.raises(ValueError):
        plan(canonical(raw(False)), "remove", KEY, {})


@pytest.mark.parametrize("age,flag", [(299, False), (300, True), (-1, True)])
def test_age(age: int, flag: bool) -> None:
    p = Packet.model_validate(sample(NOW))
    assert ("R5" in inspect(p, p.before, "source", NOW + age)["rules"]) == flag


def test_deadline_and_missing_evidence() -> None:
    p = Packet.model_validate(sample(NOW))
    state = Observation.model_validate(checkpoint(NOW + 600, "destination"))
    assert inspect(p, state, "destination", NOW + 600, NOW)["rules"] == ["R4"]
    assert inspect(p, state, "destination", NOW + 600)["rules"] == ["R5"]
    assert inspect(p, state, "destination", NOW + 600, NOW + 1)["decision"] == "allow"


def test_unknown_id_and_boundaries() -> None:
    data = sample(NOW)
    data["before"]["states"]["shared"].clear()
    p = Packet.model_validate(data)
    result = inspect(p, p.before, "source", NOW)
    assert result["risk"] == 100 and result["totals"] == {"unknown": 2}
    data["manifest"]["source"] = "storage"
    with pytest.raises(ValidationError):
        Packet.model_validate(data)
    with pytest.raises(ValueError):
        inspect(p, p.before, "bogus", NOW)


def test_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def run(*args: str) -> None:
        monkeypatch.setattr(sys, "argv", ["state-baton", *args])
        cli.main()

    run("demo")
    run("schema")
    run("pepper", str(tmp_path / "key"))
    assert len((tmp_path / "key").read_bytes()) == 32
    args = ["check", "fixtures/packet.json", "--out", str(tmp_path)]
    run(*args, "--at", str(NOW))
    assert read(tmp_path / "check.json")["decision"] == "allow"
    with pytest.raises(SystemExit) as error:
        run(
            *args,
            "--observation",
            "fixtures/partial.json",
            "--phase",
            "destination",
            "--started",
            str(NOW),
            "--at",
            str(NOW + 30),
        )
    assert error.value.code == 1
    with pytest.raises(SystemExit) as error:
        run(*args, "--phase", "gap")
    assert error.value.code == 2
