from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Any, NoReturn, cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4, uuid5

os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", "16777216")

from fastapi import FastAPI, File, Request, Response, UploadFile, WebSocket
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from .a2ui.validator import DocumentInvalid
from .assets.security import PathMapper, validate_image_bytes
from .assets.uploads import decode_upload
from .communication.tcp_server import TcpServer
from .documents.routes import router as document_router
from .documents.store import StoreError
from .engine.frames import FrameStore
from .engine.operators import registry
from .engine.queues import DataQueue
from .engine.service import EngineService
from .engine.variables import VariableStore
from .schemes import Scheme, SchemeError, import_scheme

STARTED = monotonic()
scheme: Scheme | None = None
queues: dict[str, DataQueue] = {}
variables = VariableStore()
frame_store = FrameStore()
engine: EngineService | None = None
tcp_server: TcpServer | None = None
path_mapper: PathMapper | None = None
events: list[dict[str, Any]] = []
_subscribers: set[asyncio.Queue[dict[str, Any]]] = set()


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def _error_response(request: Request, status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    request_id = request.headers.get("x-request-id") or str(uuid4())
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "requestId": request_id, **extra}}, headers={"X-Request-ID": request_id})


class TriggerBody(BaseModel):
    scope: str = "station"
    inputs: dict[str, dict[str, object]] = Field(default_factory=dict)
    variant: str = "ok"
    cycleId: str | None = None
    preview: bool = False


def _raise(status: int, code: str, message: str, **extra: Any) -> NoReturn:
    raise APIError(status, code, message, **extra)


def _current(scheme_id: str) -> Scheme:
    current = scheme
    if current is None or current.scheme_id != scheme_id:
        _raise(404, "SCHEME_NOT_FOUND", "scheme not found")
    return current


async def _broadcast(event: dict[str, Any]) -> None:
    published = {**event, "seq": len(events) + 1}
    events.append(published)
    for subscriber in tuple(_subscribers):
        try:
            subscriber.put_nowait(published)
        except asyncio.QueueFull:
            _subscribers.discard(subscriber)


async def _tcp_trigger(trigger: dict[str, Any], text: str) -> str | bytes | None:
    current_scheme = scheme
    current_engine = engine
    if current_engine is None or current_scheme is None:
        return None
    event: dict[str, Any] = next((item for item in current_scheme.project.get("communicationReceiveEvents", []) if item.get("id") == trigger.get("eventId")), {})
    fields: dict[str, str] = {}
    values = text.removesuffix("\n").removesuffix("\r").split(str(event.get("separator", ",")))
    for index, item in enumerate(event.get("fields", [])):
        if index < len(values):
            fields[str(item.get("name", f"in{index}"))] = values[index]
    target = str(trigger.get("targetId", ""))
    aggregate_ids = {flow_id for queue in current_scheme.project.get("dataQueues", []) for flow_id in queue.get("triggerFlowIds", [])}
    target_flows = [
        flow
        for flow in current_scheme.flows
        if (not target and flow.get("id") not in aggregate_ids)
        or (target and (str(flow.get("id", "")).casefold() == target.casefold() or str(flow.get("name", "")).casefold() == target.casefold()))
    ]
    cycle_id = str(uuid4()) if not target else None
    for flow in target_flows:
        await current_engine.trigger(str(flow["id"]), trigger_origin="tcp", payload={"communication_fields": fields, "communication_text": text, "source_client_id": trigger.get("_clientId"), "path_mapper": path_mapper, "variant": "ok"}, cycle_id=cycle_id)
    await current_engine.record_communication_event(
        direction="receive",
        outcome="matched",
        text=text,
        extra={"eventId": str(trigger.get("eventId", "")), "triggerIds": [str(trigger.get("id", ""))]},
    )
    await _maybe_aggregate()
    return None


async def _maybe_aggregate() -> None:
    if engine is None or engine.coordinator is None:
        return
    current_scheme = scheme
    if current_scheme is None:
        return
    # The stable triggerFlowIds identify the aggregate flow.  Resolve by UUID
    # and reserve at most one batch per wake-up.
    aggregate_id = next((flow_id for queue in current_scheme.project.get("dataQueues", []) for flow_id in queue.get("triggerFlowIds", [])), None)
    if not aggregate_id:
        return
    async with engine.aggregate_lock:
        while True:
            processed = 0
            for _ in range(32):
                batch = await engine.coordinator.reserve_ready()
                if batch is None:
                    return
                processed += 1
                rows: dict[str, object] = {}
                for queue_id, row in zip(batch.queue_ids, batch.rows, strict=True):
                    rows[queue_id] = row.value
                    source_id = engine.queue_source_ids.get(queue_id)
                    item = next((item for item in current_scheme.project.get("dataQueues", []) if item.get("id") == source_id), None)
                    if item and item.get("name"):
                        rows[str(item["name"])] = row.value
                source_client_id, mixed_origin = engine._aggregate_origin(batch)
                if mixed_origin:
                    await engine.record_communication_event(
                        direction="send",
                        outcome="mixed-origin",
                        text=f"batch:{batch.batch_id[:8]}",
                        extra={
                            "batchId": batch.batch_id,
                            "sourceClientIds": [row.source_client_id for row in batch.rows],
                        },
                    )
                try:
                    result = await engine.trigger(
                        str(aggregate_id),
                        trigger_origin="aggregate",
                        payload={
                            "queue_rows": rows,
                            "variables": await variables.snapshot(),
                            "batch_id": batch.batch_id,
                            "source_client_id": source_client_id,
                            "mixed_origin": mixed_origin,
                        },
                        cycle_id=batch.batch_id,
                        aggregate_batch=batch,
                    )
                    if result.get("state") == "Ok":
                        engine._batch_results[batch.batch_id] = result
                    else:
                        await engine.coordinator.fail(batch)
                        return
                except Exception:  # noqa: BLE001 - failed batches must be restored and isolated
                    await engine.coordinator.fail(batch)
                    return
            if processed < 32:
                return
            await asyncio.sleep(0)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global tcp_server
    host = os.getenv("UIAGENT_TCP_BIND_HOST", "127.0.0.1")
    port = int(os.getenv("UIAGENT_TCP_BIND_PORT", "15088"))
    tcp_server = TcpServer([], [], on_trigger=_tcp_trigger, host=host, port=port)
    if os.getenv("UIAGENT_START_TCP", "1") == "1":
        await tcp_server.start()
    try:
        yield
    finally:
        if tcp_server:
            await tcp_server.stop()


app = FastAPI(title="UIAgent", version="1.0.0", lifespan=lifespan)
app.include_router(document_router(lambda sid: _current(sid).manifest(), _broadcast))


@app.exception_handler(DocumentInvalid)
async def document_invalid_handler(request: Request, exc: DocumentInvalid) -> JSONResponse:
    return _error_response(request, 422, exc.code, exc.message, details=[{"code": exc.code, "path": exc.path, "message": exc.message}])


@app.exception_handler(StoreError)
async def document_store_error_handler(request: Request, exc: StoreError) -> JSONResponse:
    return _error_response(request, exc.status, exc.code, exc.message)


@app.exception_handler(APIError)
async def api_error_handler(request: Request, exc: APIError) -> JSONResponse:
    return _error_response(request, exc.status, exc.code, exc.message, **exc.extra)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return _error_response(request, 422, "VALIDATION_ERROR", "request validation failed", details=exc.errors())


@app.exception_handler(SchemeError)
async def scheme_error_handler(request: Request, exc: SchemeError) -> JSONResponse:
    return _error_response(request, 422, "SCHEME_INVALID", str(exc))


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return _error_response(request, 500, "INTERNAL_ERROR", "internal server error")


@app.get("/api/v1/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "service": "uiagent", "version": app.version, "uptimeSeconds": monotonic() - STARTED}


@app.get("/api/v1/ready")
async def ready() -> dict[str, Any]:
    if scheme is None:
        _raise(503, "NOT_READY", "no scheme has been imported")
    return {"status": "ready", "schemeImported": True, "operators": len(registry.ids()), "schemeId": scheme.scheme_id}


@app.post("/api/v1/schemes/import")
async def import_route(request: Request, response: Response) -> dict[str, Any]:
    global scheme, queues, variables, engine, frame_store
    content_type = request.headers.get("content-type", "")
    multipart = content_type.startswith("multipart/")
    try:
        if multipart:
            form = await request.form()
            upload = form.get("file")
            if not isinstance(upload, (UploadFile, StarletteUploadFile)):
                _raise(422, "FILE_REQUIRED", "multipart field 'file' is required")
            try:
                data = await upload.read(10 * 1024 * 1024 + 1)
            finally:
                await upload.close()
        else:
            payload = await request.json()
            data = base64.b64decode(payload.get("content", ""), validate=True)
        if len(data) > 10 * 1024 * 1024:
            _raise(413, "SCHEME_TOO_LARGE", "scheme exceeds 10 MiB")
        imported = import_scheme(data)
        diagnostics = imported.validate()
        if any(item.get("severity") == "error" for item in diagnostics):
            _raise(422, "SCHEME_INVALID", "scheme has blocking diagnostics", diagnostics=diagnostics)
        scheme = imported
        scheme_uuid = UUID(scheme.scheme_id)
        queues = {}
        max_image_rows = 10
        for item in scheme.project.get("dataQueues", []):
            queue_uuid = str(uuid5(scheme_uuid, "queue/" + str(item["id"])))
            image_rows = int(item.get("imageRows", 10))
            max_image_rows = max(max_image_rows, image_rows)
            queues[str(item["id"])] = DataQueue(str(item["id"]), int(item.get("cacheRows", 256)), image_rows, queue_uuid)
        frame_store = FrameStore(image_rows=max_image_rows)
        events.clear()
        variables = VariableStore({str(item["name"]): int(item.get("initialValue", 0)) if item.get("type") == "int" else item.get("initialValue") for item in scheme.project.get("globalVariables", [])})
        previous_engine = engine
        frame_seq = previous_engine.frame_seq if previous_engine is not None and previous_engine.scheme.scheme_id == scheme.scheme_id else 0
        engine = EngineService(scheme, variables, queues, frame_store, _broadcast, tcp_server, frame_seq=frame_seq)
        if previous_engine is not None:
            previous_engine.close()
        if tcp_server:
            tcp_server.events = scheme.project.get("communicationReceiveEvents", [])
            tcp_server.triggers = scheme.project.get("communicationTriggers", [])
        response.status_code = 201 if multipart else 200
        return {"schemeId": scheme.scheme_id, "revision": 1, "counts": scheme.counts(), "manifest": scheme.manifest(), "diagnostics": diagnostics}
    except APIError:
        raise
    except (SchemeError, ValueError, json.JSONDecodeError) as exc:
        _raise(422, "SCHEME_INVALID", str(exc))


@app.get("/api/v1/schemes")
async def schemes() -> dict[str, Any]:
    return {"schemes": [] if scheme is None else [{"schemeId": scheme.scheme_id, "revision": 1, "counts": scheme.counts()}]}


@app.get("/api/v1/schemes/{scheme_id}")
async def scheme_summary(scheme_id: str) -> dict[str, Any]:
    current = _current(scheme_id)
    return {"scheme": {"schemeId": current.scheme_id, "counts": current.counts()}, "sourceRevision": 1}


@app.get("/api/v1/schemes/{scheme_id}/manifest")
async def manifest(scheme_id: str) -> dict[str, Any]:
    return _current(scheme_id).manifest()


@app.get("/api/v1/schemes/{scheme_id}/export")
async def export(scheme_id: str) -> Response:
    current = _current(scheme_id)
    data = current.export()
    return Response(data, media_type="application/json", headers={"Content-Disposition": "attachment; filename=scheme.improject", "X-Scheme-SHA256": hashlib.sha256(data).hexdigest()})


@app.post("/api/v1/schemes/{scheme_id}/flows/{flow_id}/trigger", status_code=202)
async def trigger(scheme_id: str, flow_id: str, body: TriggerBody | None = None) -> dict[str, Any]:
    current = _current(scheme_id)
    current_engine = engine
    if current_engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    request_body = body or TriggerBody()
    aggregate_ids = {flow_id_value for queue in current.project.get("dataQueues", []) for flow_id_value in queue.get("triggerFlowIds", [])}
    flow_ids = [str(flow["id"]) for flow in current.flows if (request_body.scope == "all" or flow_id == "all") and flow.get("id") not in aggregate_ids or (request_body.scope != "all" and flow_id != "all" and (str(flow["id"]).lower() == flow_id.lower() or str(flow.get("name", "")).casefold() == flow_id.casefold()))]
    if not flow_ids:
        _raise(404, "FLOW_NOT_FOUND", "flow not found")
    cycle_id = request_body.cycleId or (str(uuid4()) if len(flow_ids) > 1 else None)
    results = await asyncio.gather(*(current_engine.trigger(item, request_body.inputs, payload={"variant": request_body.variant, "sample_index": 0, "path_mapper": path_mapper}, cycle_id=cycle_id, preview=request_body.preview) for item in flow_ids), return_exceptions=True)
    for result in results:
        if isinstance(result, RuntimeError) and str(result) == "BUSY":
            _raise(429, "BUSY", "trigger capacity is full")
        if isinstance(result, RuntimeError) and str(result) == "UNKNOWN_OPERATOR":
            _raise(422, "UNKNOWN_OPERATOR", "flow contains an unsupported operator")
        if isinstance(result, RuntimeError) and str(result) == "ENGINE_REPLACED":
            _raise(409, "ENGINE_REPLACED", "scheme engine was replaced during the request")
        if isinstance(result, Exception):
            _raise(500, "ENGINE_ERROR", str(result))
    await _maybe_aggregate()
    first = results[0]
    first_result = cast(dict[str, Any], first)
    return {"runId": first_result["runId"], "flowId": first_result["flowId"] if len(results) == 1 else "all", "state": first_result["state"], "acceptedAt": datetime.now(UTC).isoformat(), "schemeRevision": 1, "parameterRevision": 1, "statsEpoch": current_engine.stats_epoch, "frameId": first_result.get("frameId"), "results": results if len(results) > 1 else None}


async def _control(scheme_id: str, flow_id: str, operation: str) -> dict[str, Any]:
    _current(scheme_id)
    current_engine = engine
    if current_engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    try:
        if operation == "stop":
            await current_engine.stop(flow_id)
            return {"state": current_engine.engine_state.value, "flowId": flow_id}
        return cast(dict[str, Any], await getattr(current_engine, operation)(flow_id))
    except KeyError:
        _raise(404, "FLOW_NOT_FOUND", "flow not found")


@app.post("/api/v1/schemes/{scheme_id}/triggers/{trigger_id}/execute", status_code=202)
async def execute_trigger(scheme_id: str, trigger_id: str, body: TriggerBody | None = None) -> dict[str, Any]:
    current = _current(scheme_id)
    current_engine = engine
    if current_engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    manifest_triggers = current.manifest().get("triggers", [])
    matched = next(
        (
            item
            for item in manifest_triggers
            if str(item.get("uuid", "")).lower() == trigger_id.lower()
            or str(item.get("sourceId", "")).lower() == trigger_id.lower()
        ),
        None,
    )
    if matched is None:
        _raise(404, "TRIGGER_NOT_FOUND", "trigger not found")
    flow_ids = [str(fid) for fid in matched.get("targetFlowIds", [])]
    if not flow_ids:
        _raise(404, "FLOW_NOT_FOUND", "trigger has no target flows")
    request_body = body or TriggerBody()
    cycle_id = request_body.cycleId or (str(uuid4()) if len(flow_ids) > 1 else None)
    results = await asyncio.gather(
        *(
            current_engine.trigger(
                item,
                request_body.inputs,
                trigger_origin="manual",
                payload={"variant": request_body.variant, "sample_index": 0, "path_mapper": path_mapper},
                cycle_id=cycle_id,
                preview=request_body.preview,
            )
            for item in flow_ids
        ),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, RuntimeError) and str(result) == "BUSY":
            _raise(429, "BUSY", "trigger capacity is full")
        if isinstance(result, RuntimeError) and str(result) == "UNKNOWN_OPERATOR":
            _raise(422, "UNKNOWN_OPERATOR", "flow contains an unsupported operator")
        if isinstance(result, Exception):
            _raise(500, "ENGINE_ERROR", str(result))
    await _maybe_aggregate()
    first_result = cast(dict[str, Any], results[0])
    return {
        "triggerId": str(matched["uuid"]),
        "runId": first_result["runId"],
        "flowId": first_result["flowId"] if len(results) == 1 else "all",
        "flowIds": flow_ids,
        "state": first_result["state"],
        "acceptedAt": datetime.now(UTC).isoformat(),
        "schemeRevision": 1,
        "parameterRevision": 1,
        "statsEpoch": current_engine.stats_epoch,
        "frameId": first_result.get("frameId"),
        "results": results if len(results) > 1 else None,
    }


@app.post("/api/v1/schemes/{scheme_id}/engine/stop")
async def engine_stop(scheme_id: str) -> dict[str, Any]:
    return await _control(scheme_id, "all", "stop")


@app.post("/api/v1/schemes/{scheme_id}/flows/{flow_id}/stop")
async def stop(scheme_id: str, flow_id: str) -> dict[str, Any]:
    return await _control(scheme_id, flow_id, "stop")


@app.post("/api/v1/schemes/{scheme_id}/flows/{flow_id}/step")
async def step(scheme_id: str, flow_id: str) -> dict[str, Any]:
    return await _control(scheme_id, flow_id, "step")


@app.post("/api/v1/schemes/{scheme_id}/flows/{flow_id}/resume")
async def resume(scheme_id: str, flow_id: str) -> dict[str, Any]:
    return await _control(scheme_id, flow_id, "resume")


@app.post("/api/v1/schemes/{scheme_id}/flows/{flow_id}/reset-error")
async def reset_error(scheme_id: str, flow_id: str) -> dict[str, Any]:
    return await _control(scheme_id, flow_id, "reset_error")


@app.post("/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview", status_code=202)
async def preview(scheme_id: str, flow_id: str, body: TriggerBody | None = None) -> dict[str, Any]:
    _current(scheme_id)
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    try:
        flow, _ = engine._flow(flow_id)
    except KeyError:
        _raise(404, "FLOW_NOT_FOUND", "flow not found")
    session_id = str(uuid4())
    result = await engine.trigger(str(flow["id"]), payload={"variant": (body.variant if body else "ok"), "path_mapper": path_mapper}, preview=True)
    return {"previewRunId": result["runId"], "previewSessionId": session_id, "schemeRevision": 1, "preview": True}


@app.post("/api/v1/schemes/{scheme_id}/stats/clear")
async def clear_stats(scheme_id: str) -> dict[str, Any]:
    _current(scheme_id)
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    return await engine.clear_stats()


@app.post("/api/v1/schemes/{scheme_id}/batches/{batch_id}/retry", status_code=202)
async def retry_batch(scheme_id: str, batch_id: str) -> dict[str, Any]:
    _current(scheme_id)
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    try:
        return await engine.retry_batch(batch_id)
    except KeyError:
        _raise(404, "BATCH_NOT_FOUND", "batch not found")


@app.post("/api/v1/schemes/{scheme_id}/communication/retry", status_code=202)
async def retry_communication(scheme_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    _current(scheme_id)
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    retry_id = str(payload.get("retryId", payload.get("payloadRef", "")))
    try:
        return await engine.retry_communication(retry_id)
    except KeyError:
        _raise(404, "RETRY_NOT_FOUND", "communication retry record not found")
    except (ConnectionError, RuntimeError) as exc:
        _raise(503, "COMMUNICATION_UNAVAILABLE", str(exc))


@app.get("/api/v1/variables")
async def get_variables() -> dict[str, Any]:
    return {"statsEpoch": engine.stats_epoch if engine else variables.epoch, "variables": await variables.snapshot()}


@app.post("/api/v1/variables/reset")
async def reset_variables() -> dict[str, Any]:
    return {"epoch": await variables.reset(), "variables": await variables.snapshot()}


@app.get("/api/v1/queues")
async def get_queues() -> dict[str, Any]:
    current_queues = {queue_id: {"queueUuid": queue.queue_uuid, "depth": queue.depth(), "capacity": queue.cache_rows, "rows": [row.value for row in queue.snapshot()]} for queue_id, queue in queues.items()}
    failed = [] if engine is None or engine.coordinator is None else [{"batchId": batch_id} for batch_id in sorted(engine.coordinator.failed_batches)]
    return {"queues": current_queues, "failedBatches": failed}


@app.post("/api/v1/queues/reset")
async def reset_queues() -> dict[str, str]:
    for queue in queues.values():
        queue.clear()
    return {"status": "ok"}


async def _asset_response(data: bytes) -> dict[str, Any]:
    try:
        width, height, image_format = validate_image_bytes(data)
        image = decode_upload(data)
    except (ValueError, TypeError) as exc:
        _raise(422, "INVALID_IMAGE", str(exc))
    try:
        frame = frame_store.add(image, source="upload")
    except ValueError as exc:
        _raise(413, "FRAME_TOO_LARGE", str(exc))
    return {"assetId": frame.frame_id, "width": width, "height": height, "channels": 1 if image.ndim == 2 else int(image.shape[2]), "format": image_format}


@app.post("/api/v1/schemes/{scheme_id}/assets", status_code=201)
async def upload_scheme_asset(scheme_id: str, file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
    _current(scheme_id)
    try:
        data = await file.read(20 * 1024 * 1024 + 1)
    finally:
        await file.close()
    return await _asset_response(data)


@app.post("/api/v1/assets/upload", status_code=201)
async def upload_asset(file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
    try:
        data = await file.read(20 * 1024 * 1024 + 1)
    finally:
        await file.close()
    return await _asset_response(data)


@app.get("/api/v1/frames/{frame_id}")
async def get_frame(frame_id: str, request: Request) -> Response:
    try:
        frame = frame_store.get(frame_id)
    except KeyError as exc:
        if str(exc).strip("'") == "FRAME_EVICTED":
            _raise(410, "FRAME_EVICTED", "frame was evicted")
        _raise(404, "FRAME_NOT_FOUND", "frame not found")
    extension = ".webp" if "webp" in request.headers.get("accept", "") else ".jpg"
    data = frame_store.encode(frame_id, extension)
    etag = '"' + hashlib.sha256(data).hexdigest() + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(data, media_type="image/webp" if extension == ".webp" else "image/jpeg", headers={"ETag": etag, "Cache-Control": "private, max-age=5", "X-Frame-Id": frame_id, "X-Source": frame.source})


def _origin_allowed(origin: str | None) -> bool:
    if not origin:
        return False
    try:
        parsed = urlsplit(origin)
        hostname = parsed.hostname
    except ValueError:
        return False
    if parsed.scheme in {"http", "https"} and hostname in {"127.0.0.1", "localhost"} and not parsed.username and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment:
        return True
    allowed = {item.strip() for item in os.getenv("UIAGENT_WS_ORIGINS", "").split(",") if item.strip()}
    return origin in allowed


def _event_topic(event_type: str) -> str:
    if event_type.startswith("frame."):
        return "frames"
    if event_type.startswith(("statistics.", "stats.")):
        return "statistics"
    if event_type.startswith("queue."):
        return "queues"
    if event_type.startswith("communication."):
        return "communication"
    if event_type.startswith("document."):
        return "documents"
    return "engine"


async def _websocket_loop(websocket: WebSocket, scheme_id: str | None = None) -> None:
    if not _origin_allowed(websocket.headers.get("origin")):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    if scheme_id is not None and (scheme is None or scheme.scheme_id != scheme_id):
        await websocket.close(code=4404)
        return
    subscriber: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
    _subscribers.add(subscriber)
    try:
        await websocket.send_json({"type": "welcome", "connectionId": str(uuid4()), "sessionId": str(uuid4()), "seq": len(events), "schemeRevision": 1, "parameterRevision": 1, "statsEpoch": engine.stats_epoch if engine else 0, "serverTime": datetime.now(UTC).isoformat().replace("+00:00", "Z")})
        try:
            message = await asyncio.wait_for(websocket.receive_json(), 5.0)
            if message.get("type") not in {"subscribe", "heartbeat"}:
                await websocket.close(code=1008)
                return
        except TimeoutError:
            await websocket.close(code=1008)
            return
        raw_topics = message.get("topics")
        subscribed_topics: set[str] | None = (
            {str(t) for t in raw_topics if isinstance(t, str)}
            if isinstance(raw_topics, list) and raw_topics
            else None
        )
        since_seq = message.get("sinceSeq", 0)
        if not isinstance(since_seq, int) or isinstance(since_seq, bool) or since_seq < 0:
            since_seq = 0
        recent = [ev for ev in events[-1000:] if int(ev.get("seq", 0)) > since_seq]
        latest_valid_frame_seq: dict[str, int] = {}
        for ev in recent:
            if ev.get("type") == "frame.updated":
                fid = str(ev.get("frameId") or "")
                flow_key = str(ev.get("flowId") or "")
                if fid and frame_store.has(fid):
                    latest_valid_frame_seq[flow_key] = int(ev.get("seq", 0))
        for event in recent:
            ev_type = str(event.get("type") or "")
            if subscribed_topics is not None and _event_topic(ev_type) not in subscribed_topics:
                continue
            if ev_type == "frame.updated":
                flow_key = str(event.get("flowId") or "")
                if int(event.get("seq", -1)) != latest_valid_frame_seq.get(flow_key):
                    continue
            await websocket.send_json(event)
        while True:
            try:
                event = await asyncio.wait_for(subscriber.get(), 30.0)
                ev_type = str(event.get("type") or "")
                if subscribed_topics is not None and _event_topic(ev_type) not in subscribed_topics:
                    continue
                if scheme_id is None or event.get("flowId") in {None, scheme_id} or scheme_id == (scheme.scheme_id if scheme else None):
                    await websocket.send_json(event)
            except TimeoutError:
                await websocket.send_json({"type": "heartbeat", "seq": len(events)})
    except (WebSocketDisconnect, RuntimeError, ValueError, TypeError):
        return
    finally:
        _subscribers.discard(subscriber)


@app.websocket("/ws/v1/events")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await _websocket_loop(websocket)


@app.websocket("/ws/v1/schemes/{scheme_id}")
async def websocket_scheme_endpoint(websocket: WebSocket, scheme_id: str) -> None:
    await _websocket_loop(websocket, scheme_id)


@app.put("/api/v1/schemes/{scheme_id}/path-mapper")
async def put_path_mapper(scheme_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    _current(scheme_id)
    global path_mapper
    roots = payload.get("roots", payload.get("mappings", []))
    try:
        mapped = PathMapper(roots)
        configured_roots = [Path(item).expanduser().resolve() for item in os.getenv("UIAGENT_ALLOWED_IMAGE_ROOTS", "").split(os.pathsep) if item.strip()]
        configured_root = os.getenv("UIAGENT_IMAGE_ROOT", "").strip()
        if configured_root:
            configured_roots.append(Path(configured_root).expanduser().resolve())
        configured_roots.extend((Path("/mnt/uiagent-images").resolve(), Path("/app/examples").resolve()))
        if not all(any(root == allowed or allowed in root.parents for allowed in configured_roots) for root in mapped.roots):
            raise PermissionError("requested image root is outside the server allowlist")
        path_mapper = mapped
    except (TypeError, ValueError, PermissionError) as exc:
        _raise(422, "INVALID_PATH_MAPPER", str(exc))
    return {"roots": [str(root) for root in mapped.roots]}


@app.delete("/api/v1/schemes/{scheme_id}/path-mapper")
async def delete_path_mapper(scheme_id: str) -> dict[str, str]:
    _current(scheme_id)
    global path_mapper
    path_mapper = None
    return {"status": "ok"}
