from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Protocol
from uuid import UUID, uuid4, uuid5

import cv2
import numpy as np

from ..engine.frames import Frame, FrameStore
from ..engine.queues import AggregateBatch, DataQueue, QueueCoordinator, QueueFullError
from ..schemes.parser import Scheme
from ..state import FlowState, RunContext, RunState
from ..values import ImageValue, PortValue
from .dag import topological_order
from .operators import registry
from .operators._base import OperatorParameters
from .variables import VariableStore

FLOW_TIMEOUT_SECONDS = 60.0
NODE_TIMEOUT_SECONDS = 10.0


class TcpTransport(Protocol):
    async def send_to(self, client_id: str, payload: str | bytes) -> bool: ...

    async def broadcast(self, payload: str | bytes) -> int: ...

    def is_connected(self, client_id: str) -> bool: ...


@dataclass(slots=True)
class FlowRuntime:
    state: FlowState = FlowState.IDLE
    epoch: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    active_run_id: str | None = None
    last_run_id: str | None = None
    pending: int = 0
    cursor: int = 0
    image_cursor: int = 0
    last_error: str | None = None
    step_outputs: dict[tuple[str, str], PortValue] = field(default_factory=dict)
    step_retained_frame_ids: set[str] = field(default_factory=set)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _json_value(value: object) -> object:
    if isinstance(value, PortValue):
        return _json_value(value.value)
    if isinstance(value, ImageValue):
        return value.descriptor()
    if hasattr(value, "regions") and hasattr(value, "shape"):
        return {"count": len(value.regions), "shape": list(value.shape)}
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if hasattr(value, "shape") and hasattr(value, "dtype"):
        shape: tuple[int, ...] = tuple(getattr(value, "shape", (0, 0)))
        return {"height": int(shape[0]), "width": int(shape[1]), "channels": int(shape[2]) if len(shape) > 2 else 1, "dtype": str(value.dtype)}
    if hasattr(value, "item"):
        return value.item()
    return value


class EngineService:
    """Single runtime shared by REST, TCP and WebSocket entry points."""

    def __init__(
        self,
        scheme: Scheme,
        variables: VariableStore,
        queues: dict[str, DataQueue],
        frame_store: FrameStore,
        publish: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        tcp: TcpTransport | None = None,
        frame_seq: int = 0,
    ) -> None:
        cv2.setNumThreads(1)
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="uiagent-cv")
        self._node_slots = asyncio.Semaphore(128)
        self.scheme = scheme
        self.variables = variables
        scheme_uuid = UUID(scheme.scheme_id)
        self.queue_source_ids: dict[str, str] = {}
        internal_queues: dict[str, DataQueue] = {}
        for source_id, queue in queues.items():
            queue_uuid = str(uuid5(scheme_uuid, "queue/" + source_id))
            queue.source_id = source_id
            queue.queue_id = queue_uuid
            queue.queue_uuid = queue_uuid
            self.queue_source_ids[queue_uuid] = source_id
            internal_queues[queue_uuid] = queue
        self.queues = internal_queues
        self.frame_store = frame_store
        self.publish = publish
        self.tcp = tcp
        self.flows = {str(flow["id"]): FlowRuntime() for flow in scheme.flows}
        self.events: deque[dict[str, Any]] = deque(maxlen=1000)
        self._event_seq = 0
        self.stats_epoch = 0
        self.scheme_revision = 1
        self.parameter_revision = 1
        self._committed_parameters: dict[tuple[str, str], Any] = {}
        self._committed_typed_parameters: dict[tuple[str, str], Any] = {}
        self._global_lock = asyncio.Lock()
        self.aggregate_lock = asyncio.Lock()
        self._run_count = 0
        self._frame_seq = frame_seq
        self._closed = False
        self._series: list[dict[str, Any]] = []
        self._rows: list[dict[str, Any]] = []
        self._comm_logs: list[dict[str, Any]] = []
        self._stats_total = 0
        self._stats_ok = 0
        self._stats_ng = 0
        self._batch_results: dict[str, dict[str, Any]] = {}
        self._communication_retry: dict[str, dict[str, Any]] = {}
        self.preview_assets: dict[str, list[str]] = {}
        self.preview_run_ids: dict[str, list[str]] = {}
        self._initial_parameters: dict[tuple[str, str], Any] = {
            (str(node["uuid"]), str(parameter["key"])): parameter["current"]
            for node in scheme.manifest()["nodes"]
            for parameter in node["parameters"]
            if parameter["writable"]
        }
        required = tuple(str(uuid5(scheme_uuid, "queue/" + str(queue["id"]))) for queue in scheme.project.get("dataQueues", []))
        self.coordinator = QueueCoordinator(self.queues, required, self.stats_epoch) if required else None

    def close(self) -> None:
        """Release resources owned by a replaced engine instance."""
        if self._closed:
            return
        self._closed = True
        for runtime in self.flows.values():
            runtime.epoch += 1
        self.executor.shutdown(wait=False, cancel_futures=True)

    @property
    def frame_seq(self) -> int:
        return self._frame_seq

    def _flow(self, flow_id: str) -> tuple[dict[str, Any], FlowRuntime]:
        for flow in self.scheme.flows:
            if str(flow.get("id", "")).lower() == flow_id.lower() or str(flow.get("name", "")).casefold() == flow_id.casefold():
                return flow, self.flows[str(flow["id"])]
        raise KeyError(flow_id)

    def parameter_values(self) -> dict[str, dict[str, Any]]:
        values: dict[str, dict[str, Any]] = {}
        for flow in self.scheme.flows:
            for node in flow.get("nodes", []):
                node_id = str(UUID(str(node["id"])))
                node_params: dict[str, Any] = {}
                for key, wrapped in node.get("parameters", {}).items():
                    key_str = str(key)
                    if (node_id, key_str) in self._committed_parameters:
                        node_params[key_str] = self._committed_parameters[(node_id, key_str)]
                    else:
                        node_params[key_str] = wrapped.get("value") if isinstance(wrapped, Mapping) else wrapped
                values[node_id] = node_params
        return values

    def committed_typed_parameter(self, node_uuid: str, key: str, fallback: Any) -> Any:
        return self._committed_typed_parameters.get((node_uuid, key), fallback)

    def update_parameters(self, changes: list[dict[str, Any]]) -> str | None:
        targets: list[tuple[str, dict[str, Any], str, object]] = []
        effective_after_run_id: str | None = None
        for change in changes:
            flow, runtime = self._flow(str(change["flowId"]))
            applies = str(change.get("applies", "next-run"))
            if applies == "idle-only" and runtime.state not in {FlowState.IDLE, FlowState.ERROR}:
                raise RuntimeError("ENGINE_BUSY")
            if runtime.state == FlowState.RUNNING and (runtime.active_run_id or runtime.last_run_id):
                effective_after_run_id = runtime.active_run_id or runtime.last_run_id
            node = next((item for item in flow.get("nodes", []) if str(UUID(str(item["id"]))) == change["nodeId"]), None)
            if node is None:
                raise KeyError(str(change["nodeId"]))
            entry = node.get("parameters", {}).get(change["key"])
            if not isinstance(entry, dict) or "value" not in entry:
                raise KeyError(str(change["key"]))
            targets.append((str(change["nodeId"]), entry, str(change["key"]), change["value"]))
        for node_id, entry, key, value in targets:
            serialized = str(value) if entry.get("type") in {"unsignedInteger", "string"} and not isinstance(value, bool) else value
            self._committed_parameters[(node_id, key)] = serialized
            self._committed_typed_parameters[(node_id, key)] = value
        self.parameter_revision += 1
        return effective_after_run_id

    def initial_parameter(self, node_uuid: str, key: str, fallback: Any) -> Any:
        return self._initial_parameters.get((node_uuid, key), fallback)

    def reset_parameters(self, changes: list[dict[str, Any]]) -> str | None:
        return self.update_parameters(changes)

    def _event(self, payload: dict[str, Any]) -> dict[str, Any]:
        event = dict(payload)
        self.events.append(event)
        return event

    async def _publish(self, payload: dict[str, Any]) -> None:
        if self._closed:
            return
        self._event_seq += 1
        event = self._event({"seq": self._event_seq, **payload})
        if self.publish:
            await self.publish(event)

    def _aggregate_origin(self, batch: AggregateBatch) -> tuple[str | None, bool]:
        origins = tuple(row.source_client_id for row in batch.rows)
        if origins and len(set(origins)) == 1:
            source_client_id = origins[0]
            if isinstance(source_client_id, str) and source_client_id and self.tcp is not None and self.tcp.is_connected(source_client_id):
                return source_client_id, False
        return None, True

    async def _publish_frame(
        self,
        *,
        flow_id: str,
        run_id: str,
        frame: Frame,
        preview: bool,
        overlays: list[dict[str, Any]],
        region_count: int,
        ok_ng: bool,
        preview_session_id: str = "",
    ) -> None:
        self._frame_seq += 1
        height, width = int(frame.image.shape[0]), int(frame.image.shape[1])
        updated_at = _utc_now()
        await self._publish(
            {
                "type": "frame.updated",
                "flowId": flow_id,
                "runId": run_id,
                "frameSeq": self._frame_seq,
                "frameId": frame.frame_id,
                "preview": preview,
                **({"previewSessionId": preview_session_id} if preview and preview_session_id else {}),
                "source": frame.source,
                "dataModel": {
                    "flowId": flow_id,
                    "frameSeq": self._frame_seq,
                    "frameId": frame.frame_id,
                    "imageUrl": f"/api/v1/frames/{frame.frame_id}",
                    "width": width,
                    "height": height,
                    "overlays": overlays,
                    "regionCount": region_count,
                    "okNg": ok_ng,
                    "unknown": False,
                    "updatedAt": updated_at,
                    "runId": run_id,
                    "source": frame.source,
                },
            }
        )

    async def _statistics_event(self, flow_id: str | None = None) -> dict[str, Any]:
        vars_snapshot = await self.variables.snapshot()
        raw_total = vars_snapshot.get("ProductTotal")
        raw_ok = vars_snapshot.get("ProductOK")
        if isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool):
            total = int(raw_total)
            ok = int(raw_ok) if isinstance(raw_ok, (int, float)) and not isinstance(raw_ok, bool) else 0
            ng = max(0, total - ok)
        else:
            total, ok, ng = self._stats_total, self._stats_ok, self._stats_ng
        rate = round(ok * 100.0 / total, 1) if total > 0 else 0.0
        series_payload = (
            [{"name": "区域数", "color": "#40d6c1", "points": [{"x": pt["x"], "y": pt["y"]} for pt in self._series]}]
            if self._series
            else []
        )
        payload: dict[str, Any] = {
            "type": "statistics.updated",
            "statsEpoch": self.stats_epoch,
            "total": total,
            "ok": ok,
            "ng": ng,
            "rate": rate,
            "series": series_payload,
            "rows": list(self._rows),
            "variables": vars_snapshot,
        }
        if flow_id is not None:
            payload["flowId"] = flow_id
        return payload

    async def record_communication_event(
        self,
        *,
        direction: str,
        outcome: str,
        text: str = "",
        flow_id: str | None = None,
        run_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        ts = _utc_now()
        entry = {
            "id": f"{ts[11:23]}-{len(self._comm_logs) + 1}",
            "direction": direction,
            "outcome": outcome,
            "text": text.strip()[:160],
        }
        self._comm_logs.insert(0, entry)
        del self._comm_logs[100:]
        status = "connected" if outcome in {"sent", "matched", "resent"} else "error" if outcome == "retry" else "listening"
        event: dict[str, Any] = {
            "type": "communication.event",
            "direction": direction,
            "outcome": outcome,
            "text": text,
            "status": status,
            "pending": len(self._communication_retry),
            "lastEventAt": ts,
            "log": entry,
            "logs": list(self._comm_logs),
        }
        if flow_id is not None:
            event["flowId"] = flow_id
        if run_id is not None:
            event["runId"] = run_id
        if extra:
            event.update(extra)
        await self._publish(event)

    async def trigger(
        self,
        flow_id: str,
        inputs: dict[str, dict[str, object]] | None = None,
        *,
        trigger_origin: str = "manual",
        payload: dict[str, Any] | None = None,
        cycle_id: str | None = None,
        preview: bool = False,
        aggregate_batch: AggregateBatch | None = None,
        _resume: bool = False,
    ) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError("ENGINE_REPLACED")
        flow, runtime = self._flow(flow_id)
        run_stats_epoch = self.stats_epoch
        if (not preview and runtime.pending >= 32) or self._run_count >= 128:
            raise RuntimeError("BUSY")
        if any(not registry.supported(str(node.get("operator", {}).get("id")), int(node.get("operator", {}).get("contractVersion", 0))) for node in flow.get("nodes", [])):
            raise RuntimeError("UNKNOWN_OPERATOR")
        if not preview:
            runtime.pending += 1
        self._run_count += 1
        run_id = str(uuid4())
        preview_session_id = str((payload or {}).get("preview_session_id", "")) if preview else ""
        if preview and preview_session_id:
            self.preview_run_ids.setdefault(preview_session_id, []).append(run_id)
        epoch = runtime.epoch
        execution_runtime = FlowRuntime(epoch=epoch, image_cursor=0) if preview else runtime
        if not preview:
            runtime.last_run_id = run_id
            runtime.active_run_id = run_id
            runtime.state = FlowState.RUNNING if _resume else FlowState.SINGLE_STEP if runtime.state == FlowState.SINGLE_STEP else FlowState.RUNNING
            await self._publish({"type": "engine.state", "flowId": str(flow["id"]), "runId": run_id, "state": runtime.state.value, "statsEpoch": run_stats_epoch})
        elif preview_session_id:
            await self._publish({"type": "engine.state", "flowId": str(flow["id"]), "runId": run_id, "state": "Preview", "statsEpoch": run_stats_epoch, "preview": True, "previewSessionId": preview_session_id})
        try:
            async def execute_run() -> dict[str, Any]:
                result = await asyncio.wait_for(
                    self._run_nodes(
                        flow,
                        execution_runtime,
                        run_id,
                        epoch,
                        inputs or {},
                        trigger_origin,
                        payload or {},
                        cycle_id,
                        preview,
                        aggregate_batch,
                        run_stats_epoch,
                        _resume,
                        preview_session_id,
                    ),
                    FLOW_TIMEOUT_SECONDS,
                )
                if result.get("state") == RunState.ERROR.value:
                    if not preview:
                        runtime.state = FlowState.ERROR
                        runtime.last_error = str(result.get("error", "run failed"))
                elif not preview and runtime.state != FlowState.SINGLE_STEP:
                    runtime.state = FlowState.IDLE
                return result
            if preview:
                return await execute_run()
            async with runtime.lock:
                return await execute_run()
        except QueueFullError as exc:
            if not preview:
                runtime.state = FlowState.ERROR
                runtime.last_error = QueueFullError.code
                await self._publish({"type": "engine.state", "flowId": str(flow["id"]), "runId": run_id, "state": "Error", "errorCode": QueueFullError.code})
            return {"runId": run_id, "flowId": str(flow["id"]), "state": "Error", "errorCode": QueueFullError.code, "error": str(exc)}
        except ValueError as exc:
            if not preview:
                runtime.state = FlowState.ERROR
                runtime.last_error = str(exc)
                await self._publish({"type": "engine.state", "flowId": str(flow["id"]), "runId": run_id, "state": "Error", "errorCode": "EFFECT_ERROR"})
            return {"runId": run_id, "flowId": str(flow["id"]), "state": "Error", "errorCode": "EFFECT_ERROR", "error": str(exc)}
        except TimeoutError:
            if not preview:
                runtime.epoch += 1
                runtime.state = FlowState.ERROR
                runtime.last_error = "FLOW_TIMEOUT"
                await self._publish({"type": "engine.state", "flowId": str(flow["id"]), "runId": run_id, "state": "Error", "errorCode": "FLOW_TIMEOUT"})
            return {"runId": run_id, "flowId": str(flow["id"]), "state": "Error", "errorCode": "FLOW_TIMEOUT"}
        finally:
            if not preview:
                if runtime.active_run_id == run_id:
                    runtime.active_run_id = None
                runtime.pending = max(0, runtime.pending - 1)
            self._run_count = max(0, self._run_count - 1)

    async def _run_nodes(
        self,
        flow: dict[str, Any],
        runtime: FlowRuntime,
        run_id: str,
        epoch: int,
        inputs: dict[str, dict[str, object]],
        trigger_origin: str,
        payload: dict[str, Any],
        cycle_id: str | None,
        preview: bool,
        aggregate_batch: AggregateBatch | None,
        run_stats_epoch: int,
        resume: bool,
        preview_session_id: str,
    ) -> dict[str, Any]:
        flow_id = str(flow["id"])
        committed_snapshot = dict(self._committed_parameters)
        node_by_id = {str(node["id"]): node for node in flow.get("nodes", [])}
        order = topological_order(flow.get("nodes", []), flow.get("executionConnections", []), flow.get("inputSubscriptions", []))
        subscriptions = flow.get("inputSubscriptions", [])
        single_step = runtime.state == FlowState.SINGLE_STEP
        resuming = resume and runtime.cursor > 0
        if single_step or resuming:
            if runtime.cursor == 0:
                runtime.step_outputs.clear()
            outputs: dict[tuple[str, str], PortValue] = dict(runtime.step_outputs)
        else:
            outputs = {}
        image_cursor_state: dict[str, int] = {"value": runtime.image_cursor}
        all_effects: list[Mapping[str, object]] = []
        frame_id: str | None = None
        last_outputs: dict[str, PortValue] = {}
        source_image: np.ndarray | None = None
        source_origin = "synthetic"
        last_image: np.ndarray | None = None
        last_image_source = "synthetic"
        final_overlays: list[dict[str, Any]] = []
        final_region_count = 0
        final_ok_ng = True
        has_inspection_result = False
        selected_order = order[runtime.cursor : runtime.cursor + 1] if single_step else order[runtime.cursor :] if resuming else order
        for node_id in selected_order:
            if self._closed:
                return {"runId": run_id, "flowId": flow_id, "state": "Error", "errorCode": "ENGINE_REPLACED"}
            if runtime.epoch != epoch:
                return {"runId": run_id, "flowId": flow_id, "state": "Error", "errorCode": "STOPPED"}
            node = node_by_id[node_id]
            op_id = str(node["operator"]["id"])
            params = {key: wrapped.get("value") if isinstance(wrapped, Mapping) else wrapped for key, wrapped in node.get("parameters", {}).items()}
            try:
                canonical_node_id = str(UUID(node_id))
            except ValueError:
                canonical_node_id = node_id
            for (param_node_id, param_key), param_value in committed_snapshot.items():
                if param_node_id == canonical_node_id or param_node_id == node_id:
                    params[param_key] = param_value
            overrides = payload.get("parameter_overrides", {})
            if isinstance(overrides, Mapping):
                node_overrides = overrides.get(node_id)
                if node_overrides is None:
                    try:
                        node_overrides = overrides.get(str(UUID(node_id)))
                    except ValueError:
                        node_overrides = None
                if isinstance(node_overrides, Mapping):
                    params.update({str(key): value for key, value in node_overrides.items()})
            node_inputs: dict[str, PortValue] = {key: PortValue.of(value) for key, value in inputs.get(node_id, {}).items()}
            for sub in subscriptions:
                if str(sub.get("targetNodeId")) != node_id:
                    continue
                key = (str(sub.get("sourceNodeId")), str(sub.get("sourcePortId")))
                if key in outputs:
                    node_inputs[str(sub["targetPortId"])] = outputs[key]
            context_payload = {**payload, "flow_name": flow.get("name", ""), "image_cursor": image_cursor_state["value"], "image_cursor_state": image_cursor_state}
            context = RunContext(flow_id=flow_id, run_id=UUID(run_id), scheme_revision=self.scheme_revision, parameter_revision=self.parameter_revision, source_frame_id=frame_id, cycle_id=cycle_id, stats_epoch=run_stats_epoch, epoch=epoch, preview=preview, trigger_origin=trigger_origin, payload=context_payload)
            operator = registry.get(op_id, int(node["operator"]["contractVersion"]))
            async with self._node_slots:
                if self._closed:
                    return {"runId": run_id, "flowId": flow_id, "state": "Error", "errorCode": "ENGINE_REPLACED"}
                future = asyncio.get_running_loop().run_in_executor(self.executor, operator.execute, node_inputs, OperatorParameters.model_validate(params), context)
                try:
                    result = await asyncio.wait_for(future, NODE_TIMEOUT_SECONDS)
                except TimeoutError:
                    if not preview:
                        runtime.epoch += 1
                    return {"runId": run_id, "flowId": flow_id, "state": "Error", "errorCode": "NODE_TIMEOUT"}
            if self._closed:
                return {"runId": run_id, "flowId": flow_id, "state": "Error", "errorCode": "ENGINE_REPLACED"}
            if runtime.epoch != epoch:
                return {"runId": run_id, "flowId": flow_id, "state": "Error", "errorCode": "STOPPED"}
            if result.state != RunState.OK:
                await self._publish({
                    "type": "node.error",
                    "flowId": flow_id,
                    "runId": run_id,
                    "nodeId": node_id,
                    "error": result.error,
                    "errorCode": result.error_code,
                    **({"preview": True, "previewSessionId": preview_session_id} if preview else {}),
                })
                return {"runId": run_id, "flowId": flow_id, "state": "Error", "error": result.error, "errorCode": result.error_code}
            if self._closed or runtime.epoch != epoch:
                return {"runId": run_id, "flowId": flow_id, "state": "Error", "errorCode": "ENGINE_REPLACED" if self._closed else "STOPPED"}
            if not preview:
                runtime.image_cursor = image_cursor_state["value"]
            for port, value in result.outputs.items():
                outputs[(node_id, port)] = value
                last_outputs[port] = value
            all_effects.extend(result.effects)

            # Capture structured inspection metrics and overlays without churning frame pool.
            if "overlays" in result.outputs:
                raw_overlays = result.outputs["overlays"].value if isinstance(result.outputs["overlays"], PortValue) else result.outputs["overlays"]
                if isinstance(raw_overlays, list):
                    final_overlays = [item for item in raw_overlays if isinstance(item, dict)]
            if "region_count" in result.outputs:
                raw_rc = result.outputs["region_count"].value if isinstance(result.outputs["region_count"], PortValue) else result.outputs["region_count"]
                if isinstance(raw_rc, (int, float)) and not isinstance(raw_rc, bool):
                    final_region_count = int(raw_rc)
                    has_inspection_result = True
            if "ok_ng" in result.outputs:
                raw_ok = result.outputs["ok_ng"].value if isinstance(result.outputs["ok_ng"], PortValue) else result.outputs["ok_ng"]
                if isinstance(raw_ok, bool):
                    final_ok_ng = raw_ok
                    has_inspection_result = True

            for value in result.outputs.values():
                raw_value = value.value if isinstance(value, PortValue) else value
                if isinstance(raw_value, ImageValue):
                    last_image = raw_value.image
                    last_image_source = raw_value.source
                    if op_id == "indusmind.image-load" and not preview:
                        source_frame = self.frame_store.pin_source(raw_value, flow_id, raw_value.source)
                        frame_id = source_frame.frame_id
                        source_image = raw_value.image
                        source_origin = raw_value.source
                        if single_step or resuming:
                            await self._publish_frame(
                                flow_id=flow_id,
                                run_id=run_id,
                                frame=source_frame,
                                preview=False,
                                overlays=final_overlays,
                                region_count=final_region_count,
                                ok_ng=final_ok_ng,
                            )
                    elif not preview and (single_step or resuming):
                        step_frame = self.frame_store.add_step(raw_value, raw_value.source, flow_id)
                        self.frame_store.retain(step_frame.frame_id)
                        runtime.step_retained_frame_ids.add(step_frame.frame_id)
                        frame_id = step_frame.frame_id
                        await self._publish_frame(
                            flow_id=flow_id,
                            run_id=run_id,
                            frame=step_frame,
                            preview=False,
                            overlays=final_overlays,
                            region_count=final_region_count,
                            ok_ng=final_ok_ng,
                        )
                elif isinstance(raw_value, np.ndarray) and raw_value.ndim in (2, 3):
                    last_image = raw_value
                    if not preview and (single_step or resuming):
                        step_frame = self.frame_store.add_step(raw_value, source_origin, flow_id)
                        self.frame_store.retain(step_frame.frame_id)
                        runtime.step_retained_frame_ids.add(step_frame.frame_id)
                        frame_id = step_frame.frame_id
                        await self._publish_frame(
                            flow_id=flow_id,
                            run_id=run_id,
                            frame=step_frame,
                            preview=False,
                            overlays=final_overlays,
                            region_count=final_region_count,
                            ok_ng=final_ok_ng,
                        )
            await self._publish({
                "type": "node.ok",
                "flowId": flow_id,
                "runId": run_id,
                "nodeId": node_id,
                **({"preview": True, "previewSessionId": preview_session_id} if preview else {}),
            })

        if single_step:
            runtime.step_outputs = dict(outputs)
            runtime.cursor += 1
            if runtime.cursor >= len(order):
                runtime.cursor = 0
                runtime.step_outputs.clear()
                self._release_step_frames(runtime)
                runtime.state = FlowState.IDLE
        elif resuming:
            runtime.cursor = 0
            runtime.step_outputs.clear()
            self._release_step_frames(runtime)
            runtime.state = FlowState.IDLE
        else:
            # Normal or preview run: store at most ONE final display frame and emit ONE frame.updated.
            display_image = source_image if (source_image is not None and not preview) else last_image
            display_source = source_origin if (source_image is not None and not preview) else last_image_source
            if display_image is not None:
                display_frame = self.frame_store.add(display_image, preview=preview, source=display_source, flow_id=flow_id)
                frame_id = display_frame.frame_id
                await self._publish_frame(
                    flow_id=flow_id,
                    run_id=run_id,
                    frame=display_frame,
                    preview=preview,
                    overlays=final_overlays,
                    region_count=final_region_count,
                    ok_ng=final_ok_ng,
                    preview_session_id=preview_session_id,
                )
                if preview and preview_session_id:
                    self.preview_assets.setdefault(preview_session_id, []).append(frame_id)

        if self._closed or runtime.epoch != epoch:
            return {"runId": run_id, "flowId": flow_id, "state": "Error", "errorCode": "ENGINE_REPLACED" if self._closed else "STOPPED"}
        if not preview:
            if has_inspection_result and run_stats_epoch == self.stats_epoch:
                async with self._global_lock:
                    if run_stats_epoch == self.stats_epoch:
                        self._stats_total += 1
                        if final_ok_ng:
                            self._stats_ok += 1
                        else:
                            self._stats_ng += 1
                        self._series.append({"x": len(self._series) + 1, "y": final_region_count, "ok": final_ok_ng})
                        if len(self._series) > 120:
                            del self._series[:-120]
                        self._rows.insert(
                            0,
                            {
                                "id": f"{flow.get('name', flow_id[:6])}-{run_id[:6]}",
                                "result": "OK" if final_ok_ng else "NG",
                                "regionCount": final_region_count,
                                "updatedAt": _utc_now(),
                            },
                        )
                        del self._rows[100:]
            await self._commit_effects(
                all_effects,
                run_id,
                flow_id,
                trigger_origin,
                aggregate_batch,
                run_stats_epoch,
            )
        await self._publish({"type": "engine.state", "flowId": flow_id, "runId": run_id, "state": "Preview" if preview else runtime.state.value, "statsEpoch": self.stats_epoch, "preview": preview, **({"previewSessionId": preview_session_id} if preview and preview_session_id else {})})
        return {"runId": run_id, "flowId": flow_id, "state": "Ok", "outputs": _json_value(last_outputs), "frameId": frame_id}

    async def _commit_effects(
        self,
        effects: list[Mapping[str, object]],
        run_id: str,
        flow_id: str,
        trigger_origin: str,
        aggregate_batch: AggregateBatch | None = None,
        run_stats_epoch: int | None = None,
    ) -> None:
        epoch = self.stats_epoch if run_stats_epoch is None else run_stats_epoch
        async with self._global_lock:
            if aggregate_batch is not None:
                if aggregate_batch.stats_epoch != epoch or epoch != self.stats_epoch or any(effect.get("statsEpoch", epoch) != epoch for effect in effects):
                    return
                snapshot = await self.variables.snapshot()
                variable_updates: dict[str, object] = {}
                for effect in effects:
                    if effect.get("kind") != "global-variable":
                        continue
                    name = str(effect.get("global", ""))
                    if name not in snapshot:
                        continue
                    value: object = effect.get("text", "")
                    old = snapshot[name]
                    try:
                        if isinstance(old, int) and not isinstance(old, bool):
                            value = int(str(value).strip())
                        elif isinstance(old, float):
                            value = float(str(value).strip())
                    except ValueError as exc:
                        raise ValueError(f"global variable {name} cannot accept {value!r}") from exc
                    variable_updates[name] = value

                async def commit_variables() -> bool:
                    return await self.variables.set_many(variable_updates, epoch)

                if self.coordinator is None or not await self.coordinator.complete_with(aggregate_batch, commit_variables):
                    return
            for effect in effects:
                if effect.get("runId") and effect["runId"] != run_id:
                    continue
                if epoch != self.stats_epoch or effect.get("statsEpoch", epoch) != epoch:
                    continue
                if effect.get("kind") == "data-queue":
                    queue_name = str(effect.get("queue", ""))
                    queue = next(
                        (
                            queue
                            for queue in self.queues.values()
                            if queue_name
                            and (
                                queue.queue_uuid == queue_name
                                or queue.source_id == queue_name
                                or any(item.get("id") == queue.source_id and item.get("name") == queue_name for item in self.scheme.project.get("dataQueues", []))
                            )
                        ),
                        None,
                    )
                    if queue is None:
                        continue
                    try:
                        source_client = effect.get("sourceClientId")
                        await queue.put(
                            str(effect.get("text", "")),
                            run_id,
                            stats_epoch=epoch,
                            source_client_id=source_client if isinstance(source_client, str) else None,
                        )
                    except QueueFullError:
                        await self._publish(
                            {
                                "type": "queue.updated",
                                "flowId": flow_id,
                                "queueUuid": queue.queue_uuid,
                                "depth": queue.depth(),
                                "capacity": queue.cache_rows,
                                "oldestWaitMs": 0,
                                "errorCode": "QUEUE_FULL",
                            }
                        )
                        raise
                    rows_snapshot = queue.snapshot()
                    oldest_wait_ms = int(max(0.0, (monotonic() - rows_snapshot[0].created) * 1000)) if rows_snapshot else 0
                    await self._publish(
                        {
                            "type": "queue.updated",
                            "flowId": flow_id,
                            "queueUuid": queue.queue_uuid,
                            "depth": queue.depth(),
                            "capacity": queue.cache_rows,
                            "oldestWaitMs": oldest_wait_ms,
                        }
                    )
                elif effect.get("kind") == "global-variable":
                    if aggregate_batch is not None:
                        continue
                    name = str(effect.get("global", ""))
                    if name:
                        value = effect.get("text", "")
                        old = await self.variables.get(name)
                        if isinstance(old, int) and not isinstance(old, bool):
                            value = int(str(value).strip())
                        elif isinstance(old, float):
                            value = float(str(value).strip())
                        await self.variables.set(name, value)
                elif effect.get("kind") == "communication-device":
                    payload = effect.get("payload", effect.get("text", ""))
                    wire_payload: str | bytes = payload if isinstance(payload, (str, bytes)) else str(payload)
                    text_repr = wire_payload.decode("utf-8", errors="replace") if isinstance(wire_payload, bytes) else wire_payload
                    retry_id = str(uuid4())
                    source_client = effect.get("sourceClientId")
                    try:
                        if self.tcp is None:
                            raise ConnectionError("TCP server is unavailable")
                        if isinstance(source_client, str) and source_client:
                            if not await self.tcp.send_to(source_client, wire_payload):
                                raise ConnectionError("source client disconnected")
                        elif not await self.tcp.broadcast(wire_payload):
                            raise ConnectionError("no connected TCP client accepted the reply")
                    except (ConnectionError, RuntimeError) as exc:
                        self._communication_retry[retry_id] = {
                            "text": wire_payload,
                            "flowId": flow_id,
                            "runId": run_id,
                            "triggerOrigin": trigger_origin,
                            "sourceClientId": source_client,
                            "error": type(exc).__name__,
                        }
                        if len(self._communication_retry) > 1000:
                            self._communication_retry.pop(next(iter(self._communication_retry)))
                        await self._publish(
                            {
                                "type": "communication.retry",
                                "flowId": flow_id,
                                "runId": run_id,
                                "retryId": retry_id,
                                "errorCode": type(exc).__name__,
                            }
                        )
                        await self.record_communication_event(
                            direction="send",
                            outcome="retry",
                            text=text_repr,
                            flow_id=flow_id,
                            run_id=run_id,
                            extra={"retryId": retry_id, "errorCode": type(exc).__name__},
                        )
                    else:
                        await self.record_communication_event(
                            direction="send",
                            outcome="sent",
                            text=text_repr,
                            flow_id=flow_id,
                            run_id=run_id,
                        )
        await self._publish(await self._statistics_event(flow_id))

    async def stop(self, flow_id: str | None = None) -> None:
        selected = self.flows.values() if flow_id in (None, "all") else [self._flow(str(flow_id))[1]]
        for runtime in selected:
            runtime.epoch += 1
            runtime.state = FlowState.IDLE
            runtime.cursor = 0
            runtime.step_outputs.clear()
            self._release_step_frames(runtime)

    async def step(self, flow_id: str) -> dict[str, Any]:
        _, runtime = self._flow(flow_id)
        runtime.state = FlowState.SINGLE_STEP
        result = await self.trigger(flow_id)
        return {**result, "state": runtime.state.value, "cursor": runtime.cursor}

    async def resume(self, flow_id: str) -> dict[str, Any]:
        _, runtime = self._flow(flow_id)
        result = await self.trigger(flow_id, _resume=True)
        return {**result, "state": runtime.state.value, "cursor": runtime.cursor}

    async def reset_error(self, flow_id: str) -> dict[str, Any]:
        _, runtime = self._flow(flow_id)
        runtime.last_error = None
        runtime.cursor = 0
        runtime.step_outputs.clear()
        self._release_step_frames(runtime)
        runtime.state = FlowState.IDLE
        return {"flowId": flow_id, "state": runtime.state.value}

    def _release_step_frames(self, runtime: FlowRuntime) -> None:
        for frame_id in tuple(runtime.step_retained_frame_ids):
            self.frame_store.release(frame_id)
        runtime.step_retained_frame_ids.clear()

    def states(self) -> dict[str, str]:
        return {key: runtime.state.value for key, runtime in self.flows.items()}

    @property
    def engine_state(self) -> FlowState:
        states = [runtime.state for runtime in self.flows.values()]
        if FlowState.RUNNING in states:
            return FlowState.RUNNING
        if FlowState.SINGLE_STEP in states:
            return FlowState.SINGLE_STEP
        if FlowState.ERROR in states:
            return FlowState.ERROR
        return FlowState.IDLE

    async def clear_stats(self, expected_epoch: int | None = None) -> dict[str, Any]:
        async with self._global_lock:
            if expected_epoch is not None and expected_epoch != self.stats_epoch:
                raise RuntimeError("STATS_EPOCH_CONFLICT")
            old_epoch = self.stats_epoch
            vars_snapshot = await self.variables.snapshot()
            raw_total = vars_snapshot.get("ProductTotal")
            raw_ok = vars_snapshot.get("ProductOK")
            if isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool):
                prev_total = int(raw_total)
                prev_ok = int(raw_ok) if isinstance(raw_ok, (int, float)) and not isinstance(raw_ok, bool) else 0
            else:
                prev_total, prev_ok = self._stats_total, self._stats_ok
            previous = {"total": prev_total, "ok": prev_ok}
            self.stats_epoch += 1
            self._series.clear()
            self._rows.clear()
            self._stats_total = 0
            self._stats_ok = 0
            self._stats_ng = 0
            await self.variables.reset()
            cleared = await self.coordinator.clear(self.stats_epoch) if self.coordinator else 0
        await self._publish(await self._statistics_event())
        return {"statsEpoch": self.stats_epoch, "oldEpoch": old_epoch, "newEpoch": self.stats_epoch, "previous": previous, "discardedRows": cleared, "clearedRows": cleared, "variables": await self.variables.snapshot()}

    async def retry_batch(self, batch_id: str) -> dict[str, Any]:
        committed = self._batch_results.get(batch_id)
        if committed is not None:
            return {"batchId": batch_id, "state": committed.get("state", "Ok"), "result": committed, "idempotent": True}
        if not self.coordinator:
            raise KeyError(batch_id)
        batch = await self.coordinator.retry(batch_id)
        if batch is None:
            raise KeyError(batch_id)
        aggregate_id = next((flow_id for queue in self.scheme.project.get("dataQueues", []) for flow_id in queue.get("triggerFlowIds", [])), None)
        if aggregate_id is None:
            await self.coordinator.fail(batch)
            raise KeyError(batch_id)
        rows: dict[str, object] = {}
        for queue_id, row in zip(batch.queue_ids, batch.rows, strict=True):
            rows[queue_id] = row.value
            queue_meta = next((item for item in self.scheme.project.get("dataQueues", []) if item.get("id") == self.queue_source_ids.get(queue_id)), None)
            if queue_meta and queue_meta.get("name"):
                rows[str(queue_meta["name"])] = row.value
        source_client_id, mixed_origin = self._aggregate_origin(batch)
        if mixed_origin:
            await self.record_communication_event(
                direction="send",
                outcome="mixed-origin",
                text=f"batch:{batch.batch_id[:8]}",
                extra={"batchId": batch.batch_id, "sourceClientIds": [row.source_client_id for row in batch.rows]},
            )
        try:
            result = await self.trigger(
                str(aggregate_id),
                trigger_origin="aggregate-retry",
                payload={
                    "queue_rows": rows,
                    "variables": await self.variables.snapshot(),
                    "batch_id": batch.batch_id,
                    "source_client_id": source_client_id,
                    "mixed_origin": mixed_origin,
                },
                cycle_id=batch.batch_id,
                aggregate_batch=batch,
            )
        except Exception:
            await self.coordinator.fail(batch)
            raise
        if result.get("state") == "Ok":
            self._batch_results[batch.batch_id] = result
        else:
            await self.coordinator.fail(batch)
        return {"batchId": batch.batch_id, "state": result.get("state"), "result": result}

    async def retry_communication(self, retry_id: str) -> dict[str, Any]:
        item = self._communication_retry.get(retry_id)
        if item is None:
            raise KeyError(retry_id)
        if self.tcp is None:
            raise ConnectionError("TCP server is unavailable")
        source_client = item.get("sourceClientId")
        payload = item.get("text", "")
        wire_payload: str | bytes = payload if isinstance(payload, (str, bytes)) else str(payload)
        text_repr = wire_payload.decode("utf-8", errors="replace") if isinstance(wire_payload, bytes) else wire_payload
        if isinstance(source_client, str) and source_client:
            if not await self.tcp.send_to(source_client, wire_payload):
                raise ConnectionError("source client disconnected")
        elif not await self.tcp.broadcast(wire_payload):
            raise ConnectionError("no connected TCP client accepted the reply")
        self._communication_retry.pop(retry_id, None)
        await self._publish(
            {"type": "communication.retry", "flowId": item["flowId"], "retryId": retry_id, "state": "resent"}
        )
        await self.record_communication_event(
            direction="send",
            outcome="resent",
            text=text_repr,
            flow_id=str(item["flowId"]),
            extra={"retryId": retry_id, "state": "resent"},
        )
        return {"retryId": retry_id, "state": "resent"}
