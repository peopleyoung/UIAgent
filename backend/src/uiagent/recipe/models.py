"""`.improject` 配方的 Pydantic v2 模型：宽松兼容未知字段，保留原始 JSON。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RecipeModel(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class ParamValue(RecipeModel):
    type: str | None = None
    value: Any = None


class OperatorRef(RecipeModel):
    id: str
    contractVersion: int | None = None


class Node(RecipeModel):
    id: str
    customName: str | None = None
    instanceNumber: int = 0
    enabled: bool = True
    operator: OperatorRef
    parameters: dict[str, ParamValue] = Field(default_factory=dict)


class ExecutionConnection(RecipeModel):
    id: str | None = None
    sourceNodeId: str
    targetNodeId: str
    exitSide: str | None = None


class InputSubscription(RecipeModel):
    sourceNodeId: str
    sourcePortId: str
    targetNodeId: str
    targetPortId: str


class NodeLayout(RecipeModel):
    nodeId: str
    x: float = 0
    y: float = 0


class Flow(RecipeModel):
    id: str
    name: str = ""
    nodes: list[Node] = Field(default_factory=list)
    executionConnections: list[ExecutionConnection] = Field(default_factory=list)
    inputSubscriptions: list[InputSubscription] = Field(default_factory=list)
    layout: list[NodeLayout] = Field(default_factory=list)
    inputPorts: list[dict[str, Any]] = Field(default_factory=list)


class DataQueueColumn(RecipeModel):
    name: str
    type: str | None = None


class DataQueue(RecipeModel):
    id: str
    name: str = ""
    cacheRows: int = 256
    asyncTrigger: bool = False
    triggerFlowIds: list[str] = Field(default_factory=list)
    columns: list[DataQueueColumn] = Field(default_factory=list)
    imageRows: int | None = None


class GlobalVariable(RecipeModel):
    name: str
    type: str = "string"
    initialValue: Any = None
    comment: str | None = None


class CommunicationDevice(RecipeModel):
    id: str
    name: str = ""
    type: str = "tcp-server"
    address: str | None = None
    port: int | None = None
    localAddress: str | None = None
    localPort: int | None = None
    pollIntervalMs: int | None = None


class ReceiveEventField(RecipeModel):
    name: str
    type: str = "string"
    start: int = 0
    length: int = 0


class ReceiveEventRule(RecipeModel):
    field: str
    op: str = "equal"
    value: Any = None


class CommunicationReceiveEvent(RecipeModel):
    id: str
    name: str = ""
    deviceId: str | None = None
    mode: str = "text-assembly"
    separator: str = ","
    fields: list[ReceiveEventField] = Field(default_factory=list)
    rules: list[ReceiveEventRule] = Field(default_factory=list)


class SendEventItem(RecipeModel):
    name: str
    type: str = "string"


class CommunicationSendEvent(RecipeModel):
    id: str
    name: str = ""
    deviceId: str | None = None
    mode: str = "text-direct"
    separator: str = ","
    items: list[SendEventItem] = Field(default_factory=list)


class CommunicationTrigger(RecipeModel):
    id: str
    name: str = ""
    kind: str = "event"
    eventId: str | None = None
    command: str = "run-flow"
    targetId: str = ""
    matchMode: str = "exact"
    matchText: str = ""
    priority: int = 0
    action: str = ""
    parameter: str = ""


class Project(RecipeModel):
    id: str = ""
    flows: list[Flow] = Field(default_factory=list)
    cameras: list[dict[str, Any]] = Field(default_factory=list)
    communicationDevices: list[CommunicationDevice] = Field(default_factory=list)
    communicationReceiveEvents: list[CommunicationReceiveEvent] = Field(default_factory=list)
    communicationSendEvents: list[CommunicationSendEvent] = Field(default_factory=list)
    communicationTriggers: list[CommunicationTrigger] = Field(default_factory=list)
    dataQueues: list[DataQueue] = Field(default_factory=list)
    globalVariables: list[GlobalVariable] = Field(default_factory=list)


class ImprojectFile(RecipeModel):
    schemaVersion: int | None = None
    project: Project


class Diagnostic(BaseModel):
    severity: str
    code: str
    message: str
    path: str = ""

    model_config = ConfigDict(extra="forbid")


class ParsedRecipe(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    file: ImprojectFile
    raw: dict[str, Any]
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    source_name: str = ""
    size_bytes: int = 0

    @property
    def project(self) -> Project:
        return self.file.project

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "error"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "warning"]

    def node_map(self) -> dict[str, tuple[Flow, Node]]:
        out: dict[str, tuple[Flow, Node]] = {}
        for flow in self.project.flows:
            for node in flow.nodes:
                out[node.id] = (flow, node)
        return out

    def flow_by_id(self, flow_id: str) -> Flow | None:
        for flow in self.project.flows:
            if flow.id == flow_id:
                return flow
        return None
