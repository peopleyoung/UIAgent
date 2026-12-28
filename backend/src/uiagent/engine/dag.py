"""流程 DAG：合并执行连线与数据订阅，解析端口类型回退，给出拓扑序与依赖关系。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..operators.base import get_operator
from ..recipe.models import Diagnostic, Flow, Node


@dataclass(frozen=True)
class ResolvedEdge:
    source_node: str
    declared_source_port: str
    source_port: str
    target_node: str
    target_port: str
    fallback: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "sourceNodeId": self.source_node,
            "declaredSourcePortId": self.declared_source_port,
            "sourcePortId": self.source_port,
            "targetNodeId": self.target_node,
            "targetPortId": self.target_port,
            "fallback": self.fallback,
            "note": self.note,
        }


@dataclass
class FlowGraph:
    flow_id: str
    order: list[str] = field(default_factory=list)
    cyclic: list[str] = field(default_factory=list)
    edges: list[ResolvedEdge] = field(default_factory=list)
    dependencies: dict[str, set[str]] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    nodes: dict[str, Node] = field(default_factory=dict)

    def edge_for(self, node_id: str, target_port: str) -> ResolvedEdge | None:
        for edge in self.edges:
            if edge.target_node == node_id and edge.target_port == target_port:
                return edge
        return None

    def inputs_for(self, node_id: str) -> list[ResolvedEdge]:
        return [edge for edge in self.edges if edge.target_node == node_id]


def resolve_edges(flow: Flow) -> tuple[list[ResolvedEdge], list[Diagnostic]]:
    """解析订阅端口；声明类型不匹配时回退到同类型的兄弟输出端口。"""
    nodes = {node.id: node for node in flow.nodes}
    edges: list[ResolvedEdge] = []
    diagnostics: list[Diagnostic] = []

    for index, sub in enumerate(flow.inputSubscriptions):
        path = f"flow[{flow.id}].inputSubscriptions[{index}]"
        src_node = nodes.get(sub.sourceNodeId)
        dst_node = nodes.get(sub.targetNodeId)
        if src_node is None or dst_node is None:
            diagnostics.append(
                Diagnostic(
                    severity="warning",
                    code="EDGE_NODE_MISSING",
                    message=f"订阅引用了不存在的节点：{sub.sourceNodeId} -> {sub.targetNodeId}",
                    path=path,
                )
            )
            continue

        src_def = get_operator(src_node.operator.id)
        dst_def = get_operator(dst_node.operator.id)
        source_port = sub.sourcePortId
        fallback = False
        note = ""

        if src_def is None or dst_def is None:
            note = "算子未注册，按配方原样连线"
        else:
            src_spec = src_def.output_port(sub.sourcePortId)
            dst_spec = dst_def.input_port(sub.targetPortId)
            if src_spec is None:
                diagnostics.append(
                    Diagnostic(
                        severity="warning",
                        code="EDGE_SOURCE_PORT_UNKNOWN",
                        message=f"{src_def.op_id} 未声明输出端口 {sub.sourcePortId}",
                        path=path,
                    )
                )
            elif dst_spec is None:
                diagnostics.append(
                    Diagnostic(
                        severity="warning",
                        code="EDGE_TARGET_PORT_UNKNOWN",
                        message=f"{dst_def.op_id} 未声明输入端口 {sub.targetPortId}",
                        path=path,
                    )
                )
            elif src_spec.value_type != dst_spec.value_type:
                candidates = [p for p in src_def.output_ports if p.value_type == dst_spec.value_type]
                if candidates:
                    source_port = candidates[0].id
                    fallback = True
                    note = (
                        f"端口类型回退：{sub.sourcePortId}({src_spec.value_type.value}) -> "
                        f"{source_port}({candidates[0].value_type.value})，目标 {dst_spec.id}"
                        f"({dst_spec.value_type.value})"
                    )
                    diagnostics.append(Diagnostic(severity="info", code="PORT_TYPE_FALLBACK", message=note, path=path))
                else:
                    note = (
                        f"端口类型不一致但无同类型兄弟端口，按原端口取值："
                        f"{sub.sourcePortId}({src_spec.value_type.value}) -> "
                        f"{dst_spec.id}({dst_spec.value_type.value})"
                    )
                    diagnostics.append(
                        Diagnostic(severity="warning", code="PORT_TYPE_COERCION", message=note, path=path)
                    )

        edges.append(
            ResolvedEdge(
                source_node=sub.sourceNodeId,
                declared_source_port=sub.sourcePortId,
                source_port=source_port,
                target_node=sub.targetNodeId,
                target_port=sub.targetPortId,
                fallback=fallback,
                note=note,
            )
        )
    return edges, diagnostics


def build_graph(flow: Flow) -> FlowGraph:
    edges, diagnostics = resolve_edges(flow)
    graph = FlowGraph(flow_id=flow.id, edges=edges, diagnostics=diagnostics)
    graph.nodes = {node.id: node for node in flow.nodes}

    dependencies: dict[str, set[str]] = {node.id: set() for node in flow.nodes}
    for edge in edges:
        dependencies[edge.target_node].add(edge.source_node)
    for conn in flow.executionConnections:
        if conn.sourceNodeId in dependencies and conn.targetNodeId in dependencies:
            dependencies[conn.targetNodeId].add(conn.sourceNodeId)
    graph.dependencies = dependencies

    indegree = {node_id: len(deps) for node_id, deps in dependencies.items()}
    dependents: dict[str, list[str]] = {node_id: [] for node_id in dependencies}
    for node_id, deps in dependencies.items():
        for dep in deps:
            dependents[dep].append(node_id)

    ready = sorted(node_id for node_id, degree in indegree.items() if degree == 0)
    order: list[str] = []
    while ready:
        current = ready.pop(0)
        order.append(current)
        for nxt in sorted(dependents[current]):
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
        ready.sort()

    cyclic = sorted(node_id for node_id, degree in indegree.items() if degree > 0)
    graph.order = order
    graph.cyclic = cyclic
    if cyclic:
        diagnostics.append(
            Diagnostic(
                severity="error",
                code="DAG_CYCLE",
                message=f"流程存在循环依赖，{len(cyclic)} 个节点无法确定执行顺序",
                path=f"flow[{flow.id}]",
            )
        )
    return graph
