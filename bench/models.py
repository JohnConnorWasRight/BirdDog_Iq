from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Expr:
    op: str
    items: list[Expr] = field(default_factory=list)
    tag: str = ""


@dataclass
class Coil:
    kind: str
    tag: str


@dataclass
class Rung:
    program: str
    routine: str
    number: int
    comment: str
    text: str
    language: str
    logic: Expr
    coils: list[Coil]


@dataclass
class Tag:
    name: str
    description: str
    data_type: str
    value: float


@dataclass
class Project:
    name: str
    controller: str
    vendor: str
    source_label: str
    tags: list[Tag]
    rungs: list[Rung]


@dataclass
class FailedCheck:
    tag: str
    instruction: str
    actual: float | None
    need: str


@dataclass
class CitedRung:
    program: str
    routine: str
    number: int
    text: str
    comment: str


@dataclass
class TraceStep:
    tag: str
    actual: float | None
    need: str
    reason: str
    failed: list[FailedCheck]
    rungs: list[CitedRung]


@dataclass
class Finding:
    narrative: str
    steps: list[TraceStep]
    cited: list[CitedRung]
