"""运行接口：单次/批量运行、连续运行、状态、统计、在线改参、节点结果与帧图像。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field

from ..engine.runtime import aggregate_runs
from .deps import runtime_of

router = APIRouter(prefix="/api/v1", tags=["runtime"])

RUN_MODES = {"node", "flow", "all", "batch"}
PARAM_SCOPES = {"none", "node", "flow", "scheme"}
RERUN_SCOPES = PARAM_SCOPES


class RunBody(BaseModel):
    mode: str | None = None
    flowId: str | None = None
    flowIds: list[str] | None = None
    nodeId: str | None = None
    trigger: dict[str, Any] | None = None


class ContinuousBody(BaseModel):
    flowIds: list[str] | None = None
    intervalMs: int | None = Field(default=None, ge=1)


class NodeParamsBody(BaseModel):
    values: dict[str, Any]
    rerun: bool = False
    scope: str | None = None
    rerunScope: str | None = None


@router.post("/runs")
async def run_flow(request: Request, body: RunBody) -> dict[str, Any]:
    """运行入口。

    ``mode`` 显式取值：``node``（配 ``nodeId``）、``flow``（配 ``flowId``）、
    ``all``/``batch``（跑全部可触发流程，或 ``flowIds`` 指定的多个）。
    拼错或不支持的 ``mode`` 一律 400，绝不静默退化成"跑三个流程"。
    缺省 ``mode`` 时保持既有行为：``flowId`` 跑单流程，否则跑全部可触发流程。
    """
    runtime = runtime_of(request)
    trigger = body.trigger or {"kind": "manual", "source": "api"}
    if body.mode is not None and body.mode not in RUN_MODES:
        raise ValueError(f"mode 只能是 {sorted(RUN_MODES)}：{body.mode!r}")

    if body.mode == "node":
        if not body.nodeId:
            raise ValueError("mode=node 必须提供 nodeId")
        record = await runtime.run_node(body.nodeId, trigger)
        record.setdefault("scope", "node")
        record.setdefault("fallback", None)
        return record

    if body.mode == "flow":
        if not body.flowId:
            raise ValueError("mode=flow 必须提供 flowId")
        return await runtime.run_flow(body.flowId, trigger)

    if body.mode is None and body.flowIds is None and body.flowId is not None and body.flowId != "all":
        return await runtime.run_flow(body.flowId, trigger)

    if body.flowIds:
        refs = list(body.flowIds)
    else:
        refs = [flow.id for flow in runtime.triggerable_flows()]
    if not refs:
        raise KeyError("没有可运行的流程")
    records = await runtime.run_flows(refs, trigger)
    aggregate = aggregate_runs(records)
    return {
        "batch": True,
        "flowIds": [record["flowId"] for record in records],
        "runs": records,
        "status": aggregate["status"],
        "summary": aggregate["summary"],
        "trigger": trigger,
    }


@router.post("/runs/continuous")
async def start_continuous(request: Request, body: ContinuousBody) -> dict[str, Any]:
    return await runtime_of(request).start_continuous(body.flowIds, body.intervalMs)


@router.post("/runs/continuous/stop")
async def stop_continuous(request: Request) -> dict[str, Any]:
    return await runtime_of(request).stop_continuous()


@router.post("/runs/stop")
async def stop_runs(request: Request) -> dict[str, Any]:
    """``/runs/continuous/stop`` 的等价别名。"""
    return await runtime_of(request).stop_continuous()


@router.get("/runs/recent")
def recent_runs(request: Request, limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    runtime = runtime_of(request)
    if runtime.scheme_id is None:
        return {"runs": []}
    return {"runs": runtime.storage.recent_runs(runtime.scheme_id, limit)}


@router.get("/runs/latest")
def latest_run(request: Request) -> dict[str, Any]:
    runtime = runtime_of(request)
    if runtime.scheme_id:
        rows = runtime.storage.recent_runs(runtime.scheme_id, 1)
        if rows:
            return {"run": rows[0]}
    return {"run": runtime.last_run}


@router.get("/state")
def state(request: Request) -> dict[str, Any]:
    return runtime_of(request).state()


@router.get("/stats")
def stats(request: Request) -> dict[str, Any]:
    return runtime_of(request).stats_snapshot()


@router.post("/stats/reset")
def reset_stats(request: Request) -> dict[str, Any]:
    return runtime_of(request).reset_stats()


@router.get("/nodes/{node_id}/params")
def node_params(request: Request, node_id: str) -> dict[str, Any]:
    return runtime_of(request).node_params(node_id)


async def _apply_node_params(request: Request, node_id: str, body: NodeParamsBody) -> dict[str, Any]:
    runtime = runtime_of(request)
    scope = body.scope if body.scope is not None else body.rerunScope
    if scope is not None and scope not in PARAM_SCOPES:
        raise ValueError(f"scope 只能是 {sorted(PARAM_SCOPES)}：{scope!r}")
    if scope is None:
        scope = "flow" if body.rerun else "none"
    result = runtime.set_node_params(node_id, body.values)
    result["scope"] = scope
    trigger = {"kind": "manual", "source": "param-rerun"}
    if scope == "node":
        record = await runtime.run_node(node_id, trigger)
        result["run"] = record
        result["fallback"] = record.get("fallback")
        result["reusedUpstream"] = record.get("reusedUpstream", [])
    elif scope == "flow":
        result["run"] = await runtime.run_flow(runtime.flow_id_of_node(node_id), trigger)
    elif scope == "scheme":
        refs = [flow.id for flow in runtime.triggerable_flows()]
        if not refs:
            raise KeyError("没有可运行的流程")
        records = await runtime.run_flows(refs, trigger)
        aggregate = aggregate_runs(records)
        result["runs"] = records
        result["status"] = aggregate["status"]
        result["summary"] = aggregate["summary"]
    return result


@router.put("/nodes/{node_id}/params")
async def update_node_params(request: Request, node_id: str, body: NodeParamsBody) -> dict[str, Any]:
    return await _apply_node_params(request, node_id, body)


@router.post("/nodes/{node_id}/params")
async def post_node_params(request: Request, node_id: str, body: NodeParamsBody) -> dict[str, Any]:
    """``PUT /nodes/{id}/params`` 的等价别名。"""
    return await _apply_node_params(request, node_id, body)


@router.delete("/nodes/{node_id}/params")
def reset_node_params(
    request: Request,
    node_id: str,
    keys: str | None = Query(default=None, description="逗号分隔的参数键；缺省清空全部覆盖"),
) -> dict[str, Any]:
    key_list = [item.strip() for item in keys.split(",") if item.strip()] if keys else None
    return runtime_of(request).reset_node_params(node_id, key_list)


@router.get("/nodes/{node_id}/result")
def node_result(request: Request, node_id: str) -> dict[str, Any]:
    """节点最近一次结果；与 ``/state`` 用同一套帧过期过滤，绝不返回已淘汰帧的旧 URL。"""
    return runtime_of(request).node_result(node_id)


@router.get("/nodes/{node_id}/latest")
def node_latest(request: Request, node_id: str) -> dict[str, Any]:
    """``/nodes/{id}/result`` 的等价别名。"""
    return runtime_of(request).node_result(node_id)


@router.get("/frames/{image_id}")
def frame(request: Request, image_id: str) -> Response:
    png = runtime_of(request).frames.encode_png(image_id)
    if png is None:
        raise KeyError(f"帧不存在或已淘汰：{image_id}")
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})
