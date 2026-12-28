"""流程执行器：按 DAG 拓扑序执行节点，采集输入/输出/中间产物，传播错误与跳过。"""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..operators.base import OperatorContext, OperatorError, OperatorServices, get_operator
from ..operators.params import build_effective_params, coerce_by_recipe_type
from ..recipe.manifest import node_display_name
from ..recipe.models import Flow, Node
from . import values as V
from .dag import FlowGraph, build_graph
from .frames import FrameStore

logger = logging.getLogger(__name__)

SKIP_STATUSES = {"error", "skipped", "empty", "unsupported"}


@dataclass
class RunContext:
    scheme_id: str
    run_id: str
    services: OperatorServices
    frames: FrameStore
    settings: Any
    param_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    node_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    emit: Callable[[dict[str, Any]], None] | None = None
    cached_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    raw_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)

    def publish(self, event: dict[str, Any]) -> None:
        if self.emit is not None:
            self.emit(event)


class FlowRunner:
    def __init__(self, ctx: RunContext) -> None:
        self.ctx = ctx

    async def run(self, flow: Flow, *, trigger: dict[str, Any], only: set[str] | None = None) -> dict[str, Any]:
        """执行流程。``only`` 给出时只跑这些节点，其余节点的输出从 ``cached_outputs`` 取。"""
        started = time.time()
        graph = build_graph(flow)
        self.ctx.publish({"type": "run.started", "runId": self.ctx.run_id, "flowId": flow.id, "trigger": trigger})

        raw_outputs: dict[str, dict[str, Any]] = {}
        statuses: dict[str, str] = {}
        results: list[dict[str, Any]] = []

        for node_id in graph.order:
            if only is not None and node_id not in only:
                continue
            node = graph.nodes[node_id]
            outcome = await self._execute_node(flow, graph, node, raw_outputs, statuses)
            statuses[node.id] = outcome["status"]
            results.append(outcome)
            self.ctx.node_results[node.id] = outcome
            self.ctx.publish({"type": "node.finished", "runId": self.ctx.run_id, "flowId": flow.id, "node": outcome})

        for node_id in graph.cyclic:
            if only is not None and node_id not in only:
                continue
            node = graph.nodes[node_id]
            outcome = self._error_result(
                node,
                flow,
                "DAG_CYCLE",
                "节点处于循环依赖中，无法确定执行顺序",
                {"cyclic": graph.cyclic},
                started_at=time.time(),
            )
            statuses[node.id] = outcome["status"]
            results.append(outcome)
            self.ctx.node_results[node.id] = outcome
            self.ctx.publish({"type": "node.finished", "runId": self.ctx.run_id, "flowId": flow.id, "node": outcome})

        finished = time.time()
        summary = _summarize(results)
        status = _run_status(summary)
        record = {
            "runId": self.ctx.run_id,
            "schemeId": self.ctx.scheme_id,
            "flowId": flow.id,
            "flowName": flow.name,
            "trigger": trigger,
            "status": status,
            "startedAt": started,
            "finishedAt": finished,
            "durationMs": round((finished - started) * 1000, 2),
            "summary": summary,
            "nodes": results,
            "diagnostics": [d.model_dump() for d in graph.diagnostics],
        }
        self.ctx.publish(
            {
                "type": "run.finished",
                "runId": self.ctx.run_id,
                "flowId": flow.id,
                "status": status,
                "summary": summary,
                "durationMs": record["durationMs"],
            }
        )
        return record

    # ------------------------------------------------------------------ 节点

    async def _execute_node(
        self,
        flow: Flow,
        graph: FlowGraph,
        node: Node,
        raw_outputs: dict[str, dict[str, Any]],
        statuses: dict[str, str],
    ) -> dict[str, Any]:
        started = time.time()
        display = node_display_name(node)
        base = {
            "nodeId": node.id,
            "flowId": flow.id,
            "opId": node.operator.id,
            "displayName": display,
            "instanceNumber": node.instanceNumber,
            "startedAt": started,
        }

        if not node.enabled:
            return self._finish(base, "skipped", started, warnings=["节点在配方中被禁用"], reason="disabled")

        blocked = [dep for dep in sorted(graph.dependencies.get(node.id, set())) if statuses.get(dep) in SKIP_STATUSES]
        if blocked:
            unsupported = [dep for dep in blocked if statuses.get(dep) == "unsupported"]
            note = f"上游节点未成功执行：{', '.join(blocked)}"
            if unsupported:
                note = f"上游算子未支持（未注册）：{', '.join(unsupported)}；其余未成功上游：{', '.join(blocked)}"
            return self._finish(
                base,
                "skipped",
                started,
                warnings=[note],
                reason="upstream",
            )

        definition = get_operator(node.operator.id)
        if definition is None:
            return self._error_result(
                node,
                flow,
                "UNSUPPORTED_OPERATOR",
                f"算子未注册：{node.operator.id}",
                {"opId": node.operator.id},
                started_at=started,
                display=display,
                status="unsupported",
            )

        edges = graph.inputs_for(node.id)
        inputs: dict[str, Any] = {}
        for edge in edges:
            producer = raw_outputs.get(edge.source_node) or self.ctx.cached_outputs.get(edge.source_node)
            if producer is None or edge.source_port not in producer:
                continue
            inputs[edge.target_port] = producer[edge.source_port]

        recipe_raw = {key: value.model_dump() for key, value in node.parameters.items()}
        recipe_flat = {key: coerce_by_recipe_type(value.type, value.value) for key, value in node.parameters.items()}
        try:
            params = build_effective_params(definition, recipe_raw, self.ctx.param_overrides.get(node.id, {}))
        except Exception as exc:  # pragma: no cover - 参数合并异常
            return self._error_result(
                node, flow, "PARAM_BUILD_FAILED", str(exc), {}, started_at=started, display=display
            )

        ctx = OperatorContext(
            node_id=node.id,
            flow_id=flow.id,
            scheme_id=self.ctx.scheme_id,
            run_id=self.ctx.run_id,
            node_display_name=display,
            services=self.ctx.services,
            recipe_params=recipe_flat,
            raw_params=recipe_raw,
        )

        try:
            result = await asyncio.to_thread(definition.execute, ctx, inputs, params)
        except OperatorError as exc:
            return self._error_result(
                node, flow, exc.code, exc.message, exc.details, started_at=started, display=display
            )
        except Exception as exc:  # pragma: no cover - 算子内部未预期异常
            logger.exception("节点 %s 执行异常", node.id)
            return self._error_result(
                node,
                flow,
                "OPERATOR_EXCEPTION",
                f"{type(exc).__name__}: {exc}",
                {"traceback": traceback.format_exc(limit=3)},
                started_at=started,
                display=display,
            )

        raw_outputs[node.id] = dict(result.outputs)
        self.ctx.raw_outputs[node.id] = dict(result.outputs)
        now = time.time()
        overlays = result.intermediates.get("overlays") if isinstance(result.intermediates, dict) else None
        overlays = overlays if isinstance(overlays, list) else None

        serialized_outputs = {
            port: V.to_json(
                value,
                frames=self.ctx.frames,
                now=now,
                max_regions=self.ctx.settings.max_regions_per_port,
                overlays=overlays if isinstance(value, V.np.ndarray) else None,
            )
            for port, value in result.outputs.items()
        }
        serialized_inputs = {
            port: V.to_json(value, frames=self.ctx.frames, now=now, max_regions=self.ctx.settings.max_regions_per_port)
            for port, value in inputs.items()
        }
        serialized_intermediates = {
            port: V.to_json(value, frames=self.ctx.frames, now=now, max_regions=self.ctx.settings.max_regions_per_port)
            for port, value in result.intermediates.items()
        }

        if definition.output_ports and not result.outputs:
            status = "empty"
        elif result.ok_ng is False:
            status = "ng"
        else:
            status = "ok"

        outcome = self._finish(
            base,
            status,
            started,
            warnings=list(result.warnings),
            inputs=serialized_inputs,
            outputs=serialized_outputs,
            intermediates=serialized_intermediates,
            value_types={
                "inputs": {port: V.value_type_of(value) for port, value in inputs.items()},
                "outputs": {port: V.value_type_of(value) for port, value in result.outputs.items()},
                "intermediates": {port: V.value_type_of(value) for port, value in result.intermediates.items()},
            },
            params=params,
            ok_ng=result.ok_ng,
            edges=[edge.to_dict() for edge in edges],
        )
        return outcome

    # ------------------------------------------------------------------ 结果构造

    def _finish(
        self,
        base: dict[str, Any],
        status: str,
        started: float,
        *,
        warnings: list[str] | None = None,
        inputs: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        intermediates: dict[str, Any] | None = None,
        value_types: dict[str, dict[str, str]] | None = None,
        params: dict[str, Any] | None = None,
        ok_ng: bool | None = None,
        edges: list[dict[str, Any]] | None = None,
        reason: str | None = None,
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        finished = time.time()
        return {
            **base,
            "status": status,
            "reason": reason,
            "okNg": ok_ng,
            "finishedAt": finished,
            "durationMs": round((finished - started) * 1000, 2),
            "inputs": inputs or {},
            "outputs": outputs or {},
            "intermediates": intermediates or {},
            "valueTypes": value_types or {"inputs": {}, "outputs": {}, "intermediates": {}},
            "params": params or {},
            "warnings": warnings or [],
            "error": error,
            "edges": edges or [],
        }

    def _error_result(
        self,
        node: Node,
        flow: Flow,
        code: str,
        message: str,
        details: dict[str, Any],
        *,
        started_at: float,
        display: str | None = None,
        status: str = "error",
    ) -> dict[str, Any]:
        base = {
            "nodeId": node.id,
            "flowId": flow.id,
            "opId": node.operator.id,
            "displayName": display or node_display_name(node),
            "instanceNumber": node.instanceNumber,
            "startedAt": started_at,
        }
        return self._finish(base, status, started_at, error={"code": code, "message": message, "details": details})


def _summarize(results: list[dict[str, Any]]) -> dict[str, int]:
    summary = {"total": len(results), "ok": 0, "ng": 0, "error": 0, "skipped": 0, "empty": 0, "unsupported": 0}
    for item in results:
        status = item["status"]
        if status in summary:
            summary[status] += 1
    return summary


def _run_status(summary: dict[str, int]) -> str:
    """运行状态优先级：error > partial(skipped/empty/unsupported) > ng > ok。

    ``unsupported`` 表示配方引用了未注册算子，属于"这一版跑不了"而不是"这次跑坏了"，
    因此绝不升级成 error，只让运行落到 partial。
    """
    if summary["error"]:
        return "error"
    if summary["skipped"] or summary["empty"] or summary["unsupported"]:
        return "partial"
    if summary["ng"]:
        return "ng"
    return "ok"
