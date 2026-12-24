from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(StrictModel):
    schemeId: str
    flowId: str
    nodeId: str
    portId: str


class ReadBinding(StrictModel):
    id: str
    componentId: str
    propPath: str
    dataPath: str
    source: Source
    valueType: Literal["string", "number", "boolean", "object", "array"]
    staleAfterMs: int = Field(ge=0)
    nullable: bool


class Scope(StrictModel):
    flowIds: list[str] = Field(min_length=1)
    role: Literal["operator", "designer"]


class ExecuteAction(StrictModel):
    id: str
    componentId: str
    actionName: Literal["trigger.run", "stats.clear", "engine.stop"]
    scope: Scope
    confirm: bool
    cooldownMs: int = Field(ge=0)


class ResetTarget(StrictModel):
    flowId: str | None = None
    nodeId: str | None = None


class ResetAction(StrictModel):
    id: str
    componentId: str
    actionName: Literal["param.reset"]
    bindingId: str | None = None
    scope: Literal["scheme", "flow", "node"]
    target: ResetTarget

    @model_validator(mode="after")
    def target_matches_scope(self) -> ResetAction:
        if self.scope == "scheme" and (self.target.flowId or self.target.nodeId):
            raise ValueError("scheme target must be empty")
        if self.scope == "flow" and (not self.target.flowId or self.target.nodeId):
            raise ValueError("flow target requires only flowId")
        if self.scope == "node" and (not self.target.flowId or not self.target.nodeId):
            raise ValueError("node target requires flowId and nodeId")
        return self


ActionBinding = Annotated[ExecuteAction | ResetAction, Field(discriminator="actionName")]


class ParameterBinding(StrictModel):
    id: str
    componentId: str
    flowId: str
    nodeId: str
    parameterKey: str
    dataPath: str
    valueType: Literal["integer", "number", "boolean", "string"]
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = Field(default=None, gt=0)
    enum: list[Any] | None = None
    role: Literal["designer"]
    apply: Literal["next-run", "idle-only"]
    previewable: bool


class BindingSpec(StrictModel):
    schemaVersion: Literal["1.0"]
    documentId: str
    revision: int = Field(ge=1)
    bindings: list[ReadBinding]
    actions: list[ActionBinding]
    paramBindings: list[ParameterBinding]

    @model_validator(mode="after")
    def valid_uuids(self) -> BindingSpec:
        UUID(self.documentId)
        ids: set[str] = set()
        for item in [*self.bindings, *self.actions, *self.paramBindings]:
            UUID(item.id)
            if item.id in ids:
                raise ValueError("duplicate binding id")
            ids.add(item.id)
        return self
