"""Shared immutable runtime contracts."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from time import monotonic
from uuid import UUID, uuid4

from .values import ImageValue, PortValue


class FlowState(StrEnum):
    IDLE = "Idle"
    RUNNING = "Running"
    SINGLE_STEP = "SingleStep"
    ERROR = "Error"


class RunState(StrEnum):
    PENDING = "Pending"
    RUNNING = "Running"
    OK = "Ok"
    FAIL = "Fail"
    ERROR = "Error"


@dataclass(frozen=True, slots=True)
class RunContext:
    flow_id: UUID | str
    run_id: UUID = field(default_factory=uuid4)
    scheme_revision: int = 1
    parameter_revision: int = 1
    source_frame_id: str | None = None
    cycle_id: str | None = None
    stats_epoch: int = 0
    epoch: int = 0
    preview: bool = False
    trigger_origin: str = "manual"
    payload: Mapping[str, object] = field(default_factory=dict)
    started: float = field(default_factory=monotonic)


@dataclass(slots=True)
class OperatorResult:
    state: RunState = RunState.OK
    outputs: dict[str, PortValue] = field(default_factory=dict)
    effects: tuple[Mapping[str, object], ...] = ()
    frames: tuple[ImageValue, ...] = ()
    overlays: tuple[Mapping[str, object], ...] = ()
    metrics: dict[str, float] = field(default_factory=dict)
    diagnostics: tuple[Mapping[str, object], ...] = ()
    elapsed_ms: float = 0.0
    error: str | None = None
    error_code: str | None = None

    @classmethod
    def ok(
        cls,
        outputs: Mapping[str, object] | None = None,
        effects: tuple[Mapping[str, object], ...] = (),
        frames: tuple[ImageValue, ...] = (),
        overlays: tuple[Mapping[str, object], ...] = (),
        metrics: dict[str, float] | None = None,
        diagnostics: tuple[Mapping[str, object], ...] = (),
    ) -> OperatorResult:
        typed_outputs = {key: PortValue.of(value) for key, value in (outputs or {}).items()}
        return cls(outputs=typed_outputs, effects=effects, frames=frames, overlays=overlays, metrics=metrics or {}, diagnostics=diagnostics)

    @classmethod
    def fail(cls, error: str, state: RunState = RunState.ERROR, code: str | None = None) -> OperatorResult:
        return cls(state=state, error=error, error_code=code)
