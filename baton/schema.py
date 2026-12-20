"""Strict public contracts. Raw Terraform values stay on the protected runner."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,95}$")]
Address = Annotated[
    str, Field(min_length=3, max_length=512, pattern=r"^[A-Za-z_][A-Za-z0-9_\.:\[\]\x22/-]+$")
]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Stamp = Annotated[int, Field(gt=0, le=253402300799)]
Revision = Annotated[int, Field(ge=1, le=2**31 - 1)]
type Json = dict[str, Any]


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    def digest(self) -> str:
        return sha(canonical(self.model_dump()))


class Move(Model):
    start: Address
    end: Address


class Manifest(Model):
    schema_version: Literal["1"]
    audience: Name
    batch: Name
    source: Name
    target: Name
    witnesses: list[Name] = Field(max_length=16)
    opens: Stamp
    closes: Stamp
    max_gap: int = Field(ge=30, le=3600)
    moves: list[Move] = Field(min_length=1, max_length=2000)
    backups: dict[Name, Digest] = Field(max_length=2)

    @property
    def workspaces(self) -> set[str]:
        return {self.source, self.target, *self.witnesses}

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len(self.workspaces) != len(self.witnesses) + 2 or set(self.backups) != {
            self.source,
            self.target,
        }:
            raise ValueError("distinct workspace roster and both backups required")
        if not self.max_gap <= self.closes - self.opens <= 86400:
            raise ValueError("invalid maintenance budget")
        if len({x.start for x in self.moves}) != len(self.moves) or len(
            {x.end for x in self.moves}
        ) != len(self.moves):
            raise ValueError("ambiguous address mapping")
        return self


class Capture(Model):
    sequence: Revision
    captured: Stamp
    complete: bool
    freeze: Digest
    revisions: dict[Name, Revision] = Field(max_length=18)


class Observation(Model):
    schema_version: Literal["1"]
    capture: Capture
    states: dict[Name, dict[Address, Digest]] = Field(max_length=18)

    @model_validator(mode="after")
    def bounded(self) -> Self:
        if (
            sum(map(len, self.states.values())) > 12000
            or self.states.keys() != self.capture.revisions.keys()
        ):
            raise ValueError("missing revisions or inventory too large")
        return self


class Plan(Model):
    file: Digest
    generated: Stamp
    changes: dict[Address, Digest] = Field(min_length=1, max_length=2000)


class Packet(Model):
    schema_version: Literal["1"]
    manifest: Manifest
    before: Observation
    remove: Plan
    adopt: Plan
