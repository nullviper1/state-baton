"""Generate a synthetic local-only Terraform experiment from validated names on stdin."""

import json
import re
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path


def tf(wd: Path, *args: str) -> bytes:
    p = subprocess.run(  # nosec B603
        ["/usr/local/bin/terraform", *args], cwd=wd, capture_output=True, timeout=360
    )
    if p.returncode:
        raise RuntimeError(args[0] + " " + p.stderr.decode()[:850])
    return p.stdout


def init(wd: Path, source: str) -> None:
    wd.mkdir()
    (wd / "main.tf").write_text(source)
    tf(wd, "init", "-input=false", "-no-color")


def plan(wd: Path) -> dict:
    tf(wd, "plan", "-out=move", "-no-color", "-input=false", "-parallelism=8")
    return json.loads(tf(wd, "show", "-json", "move"))


def apply(wd: Path) -> None:
    tf(wd, "apply", "-no-color", "-input=false", "-parallelism=8", "move")


def capture(wd: Path) -> dict:
    # Independent observer reads raw local state, never a plan's embedded prior_state.
    show = json.loads(tf(wd, "show", "-json"))
    raw = tf(wd, "state", "pull")
    objects = {}
    if raw.strip():
        for item in json.loads(raw)["resources"]:
            for instance in item["instances"]:
                address = (
                    item["type"]
                    + "."
                    + item["name"]
                    + "["
                    + json.dumps(instance["index_key"])
                    + "]"
                )
                objects[address] = instance["attributes"]["id"]
    return {"show": show, "truth": objects}


def imports(wd: Path, pairs: dict[str, str]) -> dict:
    init(
        wd,
        "locals {\n mapping = "
        + json.dumps(pairs)
        + "\n}\n"
        + 'resource "terraform_data" "destination" {\n for_each = local.mapping\n}\n'
        + "import {\n for_each = local.mapping\n to = terraform_data.destination[each.key]\n id = each.value\n}\n",
    )
    return plan(wd)


def exercise(root: Path, labels: list[str]) -> dict:
    if (
        not 4 <= len(labels) <= 2000
        or len(set(labels)) != len(labels)
        or any(
            not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,140}", label)
            for label in labels
        )
    ):
        raise ValueError("unexpected label")
    src = root / "origin"
    dst = root / "target"
    init(
        src,
        'resource "terraform_data" "origin" {\n for_each = toset(' + json.dumps(labels) + ")\n}\n",
    )
    plan(src)
    apply(src)
    original = capture(src)
    ids = {name: original["truth"]['terraform_data.origin["' + name + '"]'] for name in labels}
    if len(set(ids.values())) != len(ids):
        raise ValueError("duplicate local ID")
    (src / "main.tf").write_text(
        "removed {\n from = terraform_data.origin\n lifecycle { destroy = false }\n}\n"
    )
    remove = plan(src)
    adopt = imports(dst, ids)
    empty = capture(dst)
    apply(src)
    gap = capture(src)
    apply(dst)
    final = capture(dst)
    interrupted = root / "interrupted"
    imports(interrupted, {label: ids[label] for label in labels[::2]})
    apply(interrupted)
    switched = root / "switched"
    swapped = dict(ids)
    for a, b in zip(labels[0::4], labels[1::4], strict=False):
        swapped[a], swapped[b] = ids[b], ids[a]
    wrong = imports(switched, swapped)
    apply(switched)
    return dict(
        original=original,
        empty=empty,
        gap=gap,
        final=final,
        interrupted=capture(interrupted),
        switched=capture(switched),
        remove=remove,
        adopt=adopt,
        wrong=wrong,
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        result = exercise(Path(td), json.load(sys.stdin))
        print(json.dumps(result, separators=(",", ":")))
