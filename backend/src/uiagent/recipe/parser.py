"""`.improject` 通用解析与引用完整性诊断。

解析器只做结构与引用校验，不依赖具体算子实现；端口契约由调用方注入的
``port_lookup`` 提供（来自算子注册表），未注册的算子只给 warning，不报错。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from .models import Diagnostic, ImprojectFile, ParsedRecipe

EXPECTED_SCHEMA_VERSION = 6

PortLookup = Callable[[str], "tuple[set[str], set[str]] | None"]


class RecipeParseError(Exception):
    """结构性解析失败（HTTP 422）。"""

    def __init__(self, message: str, diagnostics: list[Diagnostic] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.diagnostics = diagnostics or []


def parse_improject(
    payload: bytes | str | dict[str, Any],
    *,
    source_name: str = "",
    port_lookup: PortLookup | None = None,
) -> ParsedRecipe:
    if isinstance(payload, (bytes, bytearray)):
        size = len(payload)
        try:
            text = bytes(payload).decode("utf-8-sig")
        except UnicodeDecodeError as exc:  # pragma: no cover - 防御分支
            raise RecipeParseError(f"文件不是合法 UTF-8 文本：{exc}") from exc
        raw = _load_json(text)
    elif isinstance(payload, str):
        size = len(payload.encode("utf-8"))
        raw = _load_json(payload)
    else:
        raw = payload
        size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    if not isinstance(raw, dict):
        raise RecipeParseError("配方顶层必须是 JSON 对象")
    if "project" not in raw or not isinstance(raw.get("project"), dict):
        raise RecipeParseError("配方缺少顶层 project 对象")

    try:
        model = ImprojectFile.model_validate(raw)
    except ValidationError as exc:
        raise RecipeParseError("配方结构不符合 schema", _pydantic_diagnostics(exc)) from exc

    diagnostics = _validate_references(model, port_lookup)
    return ParsedRecipe(
        file=model,
        raw=raw,
        diagnostics=diagnostics,
        source_name=source_name,
        size_bytes=size,
    )


def _load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RecipeParseError(f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}") from exc


def _pydantic_diagnostics(exc: ValidationError) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    for err in exc.errors()[:50]:
        loc = ".".join(str(part) for part in err.get("loc", ()))
        out.append(
            Diagnostic(
                severity="error",
                code="SCHEMA_INVALID",
                message=f"{err.get('msg')} (type={err.get('type')})",
                path=loc,
            )
        )
    return out


def _validate_references(model: ImprojectFile, port_lookup: PortLookup | None) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    project = model.project

    if model.schemaVersion is None:
        diags.append(
            Diagnostic(
                severity="error", code="SCHEMA_VERSION_MISSING", message="缺少 schemaVersion 字段", path="schemaVersion"
            )
        )
    elif model.schemaVersion != EXPECTED_SCHEMA_VERSION:
        diags.append(
            Diagnostic(
                severity="warning",
                code="SCHEMA_VERSION_UNEXPECTED",
                message=f"schemaVersion={model.schemaVersion}，预期 {EXPECTED_SCHEMA_VERSION}；已按宽松模式解析",
                path="schemaVersion",
            )
        )

    if not project.flows:
        diags.append(Diagnostic(severity="error", code="NO_FLOWS", message="project.flows 为空", path="project.flows"))

    flow_ids: set[str] = set()
    node_ids: set[str] = set()
    for fi, flow in enumerate(project.flows):
        fpath = f"project.flows[{fi}]"
        if flow.id in flow_ids:
            diags.append(
                Diagnostic(
                    severity="error", code="DUPLICATE_FLOW_ID", message=f"Flow id 重复：{flow.id}", path=f"{fpath}.id"
                )
            )
        flow_ids.add(flow.id)
        if not flow.name:
            diags.append(
                Diagnostic(
                    severity="warning", code="FLOW_NAME_EMPTY", message=f"Flow {flow.id} 没有名称", path=f"{fpath}.name"
                )
            )

        local_ids: set[str] = set()
        for ni, node in enumerate(flow.nodes):
            npath = f"{fpath}.nodes[{ni}]"
            if not node.id:
                diags.append(
                    Diagnostic(severity="error", code="NODE_ID_EMPTY", message="节点缺少 id", path=f"{npath}.id")
                )
                continue
            if node.id in node_ids:
                diags.append(
                    Diagnostic(
                        severity="error",
                        code="DUPLICATE_NODE_ID",
                        message=f"节点 id 重复：{node.id}",
                        path=f"{npath}.id",
                    )
                )
            node_ids.add(node.id)
            local_ids.add(node.id)
            if not node.operator.id:
                diags.append(
                    Diagnostic(
                        severity="error",
                        code="OPERATOR_ID_EMPTY",
                        message="节点缺少 operator.id",
                        path=f"{npath}.operator.id",
                    )
                )

        for ci, conn in enumerate(flow.executionConnections):
            cpath = f"{fpath}.executionConnections[{ci}]"
            for key in ("sourceNodeId", "targetNodeId"):
                ref = getattr(conn, key)
                if ref not in local_ids:
                    diags.append(
                        Diagnostic(
                            severity="warning",
                            code="CONNECTION_NODE_MISSING",
                            message=f"执行连线 {key}={ref} 在本 Flow 中不存在",
                            path=f"{cpath}.{key}",
                        )
                    )

        for si, sub in enumerate(flow.inputSubscriptions):
            spath = f"{fpath}.inputSubscriptions[{si}]"
            for key in ("sourceNodeId", "targetNodeId"):
                ref = getattr(sub, key)
                if ref not in local_ids:
                    diags.append(
                        Diagnostic(
                            severity="warning",
                            code="SUBSCRIPTION_NODE_MISSING",
                            message=f"数据订阅 {key}={ref} 在本 Flow 中不存在",
                            path=f"{spath}.{key}",
                        )
                    )
            if port_lookup is not None:
                src = next((n for n in flow.nodes if n.id == sub.sourceNodeId), None)
                dst = next((n for n in flow.nodes if n.id == sub.targetNodeId), None)
                if src is not None:
                    ports = port_lookup(src.operator.id)
                    if ports is not None and sub.sourcePortId not in ports[1]:
                        diags.append(
                            Diagnostic(
                                severity="warning",
                                code="SUBSCRIPTION_PORT_UNKNOWN",
                                message=(
                                    f"源节点 {src.operator.id} 未声明输出端口 {sub.sourcePortId}"
                                    f"（已声明：{sorted(ports[1])}）"
                                ),
                                path=f"{spath}.sourcePortId",
                            )
                        )
                if dst is not None:
                    ports = port_lookup(dst.operator.id)
                    if ports is not None and sub.targetPortId not in ports[0]:
                        diags.append(
                            Diagnostic(
                                severity="warning",
                                code="SUBSCRIPTION_PORT_UNKNOWN",
                                message=(
                                    f"目标节点 {dst.operator.id} 未声明输入端口 {sub.targetPortId}"
                                    f"（已声明：{sorted(ports[0])}）"
                                ),
                                path=f"{spath}.targetPortId",
                            )
                        )

    queue_names = {q.name for q in project.dataQueues} | {q.id for q in project.dataQueues}
    for fi, flow in enumerate(project.flows):
        for ni, node in enumerate(flow.nodes):
            if node.operator.id not in ("indusmind.send-data", "indusmind.receive-data"):
                continue
            raw_queue = node.parameters.get("data_queue")
            name = raw_queue.value if raw_queue else None
            if name and str(name) not in queue_names:
                diags.append(
                    Diagnostic(
                        severity="warning",
                        code="QUEUE_REF_MISSING",
                        message=f"节点引用的数据队列不存在：{name}",
                        path=f"project.flows[{fi}].nodes[{ni}].parameters.data_queue",
                    )
                )

    device_ids = {d.id for d in project.communicationDevices}
    event_ids = {e.id for e in project.communicationReceiveEvents}
    flow_names = {f.name for f in project.flows} | flow_ids
    for ti, trig in enumerate(project.communicationTriggers):
        tpath = f"project.communicationTriggers[{ti}]"
        if trig.eventId and trig.eventId not in event_ids:
            diags.append(
                Diagnostic(
                    severity="warning",
                    code="TRIGGER_EVENT_MISSING",
                    message=f"触发器引用的事件不存在：{trig.eventId}",
                    path=f"{tpath}.eventId",
                )
            )
        if trig.targetId and trig.targetId not in flow_names:
            diags.append(
                Diagnostic(
                    severity="warning",
                    code="TRIGGER_TARGET_MISSING",
                    message=f"触发器目标 Flow 不存在：{trig.targetId}",
                    path=f"{tpath}.targetId",
                )
            )
    for ei, ev in enumerate(project.communicationReceiveEvents):
        if ev.deviceId and ev.deviceId not in device_ids:
            diags.append(
                Diagnostic(
                    severity="warning",
                    code="EVENT_DEVICE_MISSING",
                    message=f"接收事件引用的通信设备不存在：{ev.deviceId}",
                    path=f"project.communicationReceiveEvents[{ei}].deviceId",
                )
            )
    return diags
