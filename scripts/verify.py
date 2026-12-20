"""Offline schema, report and reproducibility gates."""

import json
import re
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

import jsonschema
from pydantic import ValidationError

from baton.commands import export
from baton.engine import inspect
from baton.projection import read
from baton.schema import Json, Observation, Packet, sha


def replay(case: Json) -> list[str]:
    try:
        return list(
            inspect(
                Packet.model_validate(case["packet"]),
                Observation.model_validate(case["observation"]),
                case["phase"],
                case["now"],
                1800000000,
            )["rules"]
        )
    except ValidationError:
        return ["invalid"]


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def main() -> None:
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf8"))
    pkg = data["project"]
    locks: list[tuple[str, list[str]]] = [
        ("requirements.txt", []),
        (
            "requirements-dev.txt",
            pkg["optional-dependencies"]["dev"] + data["build-system"]["requires"],
        ),
    ]
    for filename, extra in locks:
        pins = set(re.findall(r"^([A-Za-z0-9_.-]+==[^\s]+)", Path(filename).read_text(), re.M))
        require(set(pkg["dependencies"] + extra) <= pins, "regenerate " + filename)
    for config in ("Dockerfile", "docker-compose.yml", ".github/workflows/ci.yml"):
        require(
            "state-baton" + ("==" if config == "Dockerfile" else ":") + pkg["version"]
            in Path(config).read_text(),
            "version drift",
        )
    schema = read(Path("docs/packet-v1.schema.json"))
    require(schema == Packet.model_json_schema(), "unreviewed wire change")
    jsonschema.Draft202012Validator.check_schema(schema)
    cases = json.loads(Path("fixtures/benchmark_data.json").read_bytes())
    require(len(cases) == 20, "control count")
    for case in cases:
        require(replay(case) == case["expect"], case["name"])
    bench = read(Path("reports/benchmark.json"))
    require(
        bench["source_sha256"] == sha(Path("fixtures/sources.json").read_bytes()), "source manifest"
    )
    for method in ("counts", "exact", "id_only"):
        totals = bench["all"][method]
        for k in ("tp", "fp", "tn", "fn"):
            require(
                sum(group[method][k] for group in bench["families"].values()) == totals[k],
                "metric totals",
            )
        require(
            sum(totals[k] for k in ("tp", "tn", "fp", "fn")) == 6 * bench["unique_bindings"],
            "scenario count",
        )
    packet = Packet.model_validate(read(Path("fixtures/packet.json")))
    obs = Observation.model_validate(read(Path("fixtures/partial.json")))
    report = inspect(packet, obs, "destination", 1800000030, 1800000000)
    report.update(historical=True, evaluated=1800000030, observation=obs.digest())
    with TemporaryDirectory() as tmp:
        export(report, Path(tmp))
        for file in Path(tmp).iterdir():
            require(
                file.read_bytes() == Path("reports/example" + file.suffix).read_bytes(), file.name
            )
    print("Verified v1 schema, lock metadata, 20 regressions, benchmark totals and report formats.")


if __name__ == "__main__":
    main()
