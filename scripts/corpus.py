"""Read pinned archives as data. Never load their Terraform configuration."""

from __future__ import annotations

import io
import re
import tarfile
from pathlib import Path
from typing import Any

import httpx

from baton.projection import read
from baton.schema import sha


def archive(row: dict[str, Any], root: Path, fetch: bool) -> bytes:
    path = root / (str(row["commit"]) + ".tgz")
    if not path.exists() and fetch:
        project, commit = row["project"], row["commit"]
        blob = (
            httpx.get(f"https://codeload.github.com/{project}/tar.gz/{commit}", timeout=90)
            .raise_for_status()
            .content
        )
        if sha(blob) != row["sha256"]:
            raise ValueError(project)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
    blob = path.read_bytes()
    if sha(blob) != row["sha256"] or len(blob) != row["size"]:
        raise ValueError("archive hash mismatch")
    return blob


def names(root: Path, fetch: bool) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for row in read(Path("fixtures/sources.json"))["sources"]:
        found = groups.setdefault(row["group"], [])
        with tarfile.open(fileobj=io.BytesIO(archive(row, root, fetch)), mode="r:gz") as source:
            for item in sorted(source, key=lambda i: i.name):
                if not item.isfile() or not item.name.endswith(".tf"):
                    continue
                content = source.extractfile(item)
                if content is None:
                    raise ValueError("missing archive member")
                with content:
                    for n, match in enumerate(
                        re.finditer(
                            rb'(?m)^\s*resource\s+"([\w-]+)"\s+"([\w-]+)"\s*\{', content.read()
                        )
                    ):
                        # Truncated hash disambiguates repeated labels in examples and child modules.
                        signature = sha((item.name + str(n)).encode())[:12]
                        found.append(".".join([match[1].decode(), match[2].decode(), signature]))
    return groups
