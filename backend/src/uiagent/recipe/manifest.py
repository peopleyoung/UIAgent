"""方案清单（Manifest）：把配方、算子注册表、端口回退与在线覆盖合并成前端可直接使用的结构。"""

from __future__ import annotations

from typing import Any

from ..engine.dag import build_graph
from ..operators.base import get_operator
from ..operators.params import coerce_by_recipe_type
from .models import Flow, Node, ParsedRecipe


def node_display_name(node: Node) -> str:
    if node.customName:
        return node.customName
    definition = get_operator(node.operator.id)
    base = definition.display_name if definition is not None else node.operator.id.split(".")[-1]
    return f"{base} {node.instanceNumber}" if node.instanceNumber else base


def _param_entries(node: Node, overrides: dict[str, Any]) -> list[dict[str, Any]]:
    definition = get_operator(node.operator.id)
    raw = node.parameters
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    if definition is not None:
        for spec in definition.params_schema:
            seen.add(spec.key)
            raw_value = raw.get(spec.key)
            recipe_value = coerce_by_recipe_type(raw_value.type, raw_value.value) if raw_value is not None else None
            overridden = spec.key in overrides
            entries.append(
                {
                    **spec.to_dict(),
                    "recipeValue": recipe_value,
                    "value": overrides[spec.key]
                    if overridden
                    else (recipe_value if raw_value is not None else spec.default),
                    "overridden": overridden,
                    "declared": True,
                }
            )
    for key, raw_value in raw.items():
        if key in seen:
            continue
        entries.append(
            {
                "key": key,
                "label": key,
                "type": "string",
                "default": None,
                "min": None,
                "max": None,
                "enumValues": [],
                "description": "配方中存在但算子未声明的参数（透传）",
                "unit": None,
                "recipeValue": coerce_by_recipe_type(raw_value.type, raw_value.value),
                "value": coerce_by_recipe_type(raw_value.type, raw_value.value),
                "overridden": False,
                "declared": False,
            }
        )
    return entries


def _node_entry(node: Node, flow: Flow, overrides: dict[str, Any]) -> dict[str, Any]:
    definition = get_operator(node.operator.id)
    layout = next((item for item in flow.layout if item.nodeId == node.id), None)
    return {
        "id": node.id,
        "displayName": node_display_name(node),
        "opId": node.operator.id,
        "contractVersion": node.operator.contractVersion,
        "recipeContractVersion": node.operator.contractVersion,
        "registryContractVersion": definition.contract_version if definition is not None else None,
        "enabled": node.enabled,
        "instanceNumber": node.instanceNumber,
        "supported": definition is not None,
        "params": _param_entries(node, overrides),
        "inputPorts": [p.to_dict() for p in definition.input_ports] if definition else [],
        "outputPorts": [p.to_dict() for p in definition.output_ports] if definition else [],
        "intermediatePorts": [p.to_dict() for p in definition.intermediate_ports] if definition else [],
        "layout": {"x": layout.x, "y": layout.y} if layout is not None else None,
    }


def build_manifest(
    parsed: ParsedRecipe,
    *,
    param_overrides: dict[str, dict[str, Any]] | None = None,
    source_overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    param_overrides = param_overrides or {}
    source_overrides = source_overrides or {}
    project = parsed.project

    flows: list[dict[str, Any]] = []
    for flow in project.flows:
        graph = build_graph(flow)
        nodes = [_node_entry(node, flow, param_overrides.get(node.id, {})) for node in flow.nodes]
        for entry in nodes:
            entry["sourceOverride"] = source_overrides.get(entry["id"])
            entry["edges"] = [edge.to_dict() for edge in graph.inputs_for(entry["id"])]
        flows.append(
            {
                "id": flow.id,
                "name": flow.name,
                "nodeCount": len(flow.nodes),
                "nodes": nodes,
                "executionConnections": [
                    {"id": c.id, "sourceNodeId": c.sourceNodeId, "targetNodeId": c.targetNodeId}
                    for c in flow.executionConnections
                ],
                "order": graph.order,
                "cyclic": graph.cyclic,
                "diagnostics": [d.model_dump() for d in graph.diagnostics],
            }
        )

    return {
        "schemaVersion": parsed.file.schemaVersion,
        "projectId": project.id,
        "sourceName": parsed.source_name,
        "sizeBytes": parsed.size_bytes,
        "flows": flows,
        "queues": [
            {
                "id": q.id,
                "name": q.name,
                "cacheRows": q.cacheRows,
                "asyncTrigger": q.asyncTrigger,
                "triggerFlowIds": list(q.triggerFlowIds),
                "columns": [c.model_dump() for c in q.columns],
            }
            for q in project.dataQueues
        ],
        "globals": [
            {"name": g.name, "type": g.type, "initialValue": g.initialValue, "comment": g.comment}
            for g in project.globalVariables
        ],
        "devices": [d.model_dump() for d in project.communicationDevices],
        "receiveEvents": [e.model_dump() for e in project.communicationReceiveEvents],
        "sendEvents": [e.model_dump() for e in project.communicationSendEvents],
        "triggers": [t.model_dump() for t in project.communicationTriggers],
        "diagnostics": [d.model_dump() for d in parsed.diagnostics],
    }
