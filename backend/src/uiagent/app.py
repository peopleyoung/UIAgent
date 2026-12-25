from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import sqlite3
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, NoReturn, cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4, uuid5

os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", "16777216")

from fastapi import FastAPI, File, Form, Request, Response, UploadFile, WebSocket
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from .a2ui.validator import DocumentInvalid
from .agent.chat import ChatError
from .agent.chat import chat as run_agent_chat
from .agent.gateway import (
    GATEWAY_SECURITY_ERROR_CODES,
    GatewayError,
    GatewaySettings,
    parse_settings,
    test_connection,
    validate_destination,
)
from .assets.security import PathMapper, validate_image_bytes
from .assets.uploads import decode_upload
from .communication.tcp_server import TcpServer
from .documents.routes import default_data_dir
from .documents.routes import router as document_router
from .documents.routes import store as document_store
from .documents.store import StoreError
from .engine.frames import FrameStore
from .engine.operators import registry
from .engine.operators.logic import SafeExpression
from .engine.queues import DataQueue
from .engine.service import EngineService
from .engine.variables import VariableStore
from .schemes import Scheme, SchemeError, import_scheme
from .schemes.store import SchemeRegistryStore
from .session import SESSION_COOKIE, Session, SessionManager
from .values import ImageValue
from .ws_hub import WSClientQueue, event_byte_size

_LOGGER = logging.getLogger(__name__)

STARTED = monotonic()
MAX_IDEMPOTENCY_ENTRIES = 1024
scheme: Scheme | None = None
scheme_registry: SchemeRegistryStore | None = None
queues: dict[str, DataQueue] = {}
variables = VariableStore()
frame_store = FrameStore()
engine: EngineService | None = None
tcp_server: TcpServer | None = None
path_mapper: PathMapper | None = None
path_mapper_mappings: dict[str, list[dict[str, str]]] = {}
sessions = SessionManager()
gateway_settings: GatewaySettings | None = None
gateway_revision = 0
gateway_source = "none"
gateway_metadata: dict[str, Any] = {}
gateway_config_error: dict[str, str] | None = None
stats_clear_results: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
trigger_idempotency_results: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
scheme_settings: dict[str, dict[str, Any]] = {}
tcp_overrides: dict[str, dict[str, Any]] = {}
asset_sets: dict[str, dict[str, Any]] = {}
asset_set_assignments: dict[str, dict[str, Any]] = {}
asset_membership: dict[str, str] = {}
asset_owners: dict[str, str] = {}
events: deque[dict[str, Any]] = deque(maxlen=1000)
_event_seq = 0
_subscribers: set[WSClientQueue] = set()
_subscriber_sessions: dict[WSClientQueue, str] = {}
_session_websockets: dict[str, set[WebSocket]] = {}


class LoginRateLimiter:
    def __init__(self, *, username_limit: int = 10, ip_limit: int = 60, window_seconds: float = 60.0) -> None:
        self.username_limit = username_limit
        self.ip_limit = ip_limit
        self.window_seconds = window_seconds
        self._attempts: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = Lock()

    def check(self, client_ip: str, username: str, now: float | None = None) -> int | None:
        current = monotonic() if now is None else now
        keys = ((f"ip:{client_ip}", self.ip_limit), (f"username:{username.strip().casefold()[:64]}", self.username_limit))
        with self._lock:
            self._prune(keys, current)
            for key, limit in keys:
                entries = self._attempts.get(key)
                if entries is not None and len(entries) >= limit:
                    return max(1, int(self.window_seconds - (current - entries[0]) + 0.999))

        return None

    def record_failure(self, client_ip: str, username: str, now: float | None = None) -> None:
        current = monotonic() if now is None else now
        keys = (f"ip:{client_ip}", f"username:{username.strip().casefold()[:64]}")
        with self._lock:
            self._prune(tuple((key, 0) for key in keys), current)
            for key in keys:
                entries = self._attempts.setdefault(key, deque())
                entries.append(current)
                self._attempts.move_to_end(key)
            while len(self._attempts) > 8192:
                self._attempts.popitem(last=False)

    def record_success(self, username: str) -> None:
        key = f"username:{username.strip().casefold()[:64]}"
        with self._lock:
            self._attempts.pop(key, None)

    def _prune(self, keys: tuple[tuple[str, int], ...], current: float) -> None:
        for key, _ in keys:
            entries = self._attempts.get(key)
            if entries is not None:
                while entries and current - entries[0] >= self.window_seconds:
                    entries.popleft()
                if not entries:
                    self._attempts.pop(key, None)


login_rate_limiter = LoginRateLimiter()


def _login_client_ip(request: Request) -> str:
    peer = request.client.host if request.client is not None else "unknown"
    try:
        peer_address = ipaddress.ip_address(peer)
    except ValueError:
        return peer

    trusted_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw_network in os.getenv("UIAGENT_TRUSTED_PROXY_CIDRS", "").split(","):
        value = raw_network.strip()
        if not value:
            continue
        try:
            trusted_networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            _LOGGER.error("invalid UIAGENT_TRUSTED_PROXY_CIDRS entry ignored")
    if not any(peer_address in network for network in trusted_networks):
        return peer_address.compressed

    forwarded = request.headers.get("x-real-ip", "").strip()
    try:
        return ipaddress.ip_address(forwarded).compressed
    except ValueError:
        return peer_address.compressed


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


def _remember_bounded(cache: OrderedDict[tuple[str, str], dict[str, Any]], key: tuple[str, str], value: dict[str, Any]) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > MAX_IDEMPOTENCY_ENTRIES:
        cache.popitem(last=False)


async def _close_session_websockets(session_id: str, code: int = 4401) -> None:
    sockets = tuple(_session_websockets.pop(session_id, set()))
    for ws in sockets:
        try:
            await ws.close(code=code)
        except (RuntimeError, WebSocketDisconnect):
            continue


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().lower().rstrip(".")
    if normalized in {"localhost", "localhost.localdomain"}:
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _role_satisfies(actual: str, required: str) -> bool:
    return actual in {"admin", "operator"} and required == "operator" and actual == "operator"


def _require_scheme_if_match(request: Request) -> int:
    raw = request.headers.get("if-match", "").strip().strip('"')
    if not raw.isdigit():
        _raise(409, "IF_MATCH_REQUIRED", "If-Match scheme revision header is required")
    expected = int(raw)
    if engine is None or expected != engine.scheme_revision:
        _raise(409, "SCHEME_REVISION_CONFLICT", "scheme revision changed")
    return expected


def _runtime_manifest(scheme_id: str) -> dict[str, Any]:
    result = _current(scheme_id).manifest()
    if engine is not None:
        result["schemeRevision"] = engine.scheme_revision
        result["parameterRevision"] = engine.parameter_revision
        result["statsEpoch"] = engine.stats_epoch
        for node in result.get("nodes", []):
            node_uuid = str(node["uuid"])
            for parameter in node.get("parameters", []):
                parameter["current"] = engine.committed_typed_parameter(node_uuid, str(parameter["key"]), parameter["current"])
    return result


async def _broadcast(event: dict[str, Any]) -> None:
    global _event_seq
    _event_seq += 1
    published = {**event, "seq": _event_seq}
    events.append(published)
    if not _subscribers:
        return
    size = event_byte_size(published)
    for subscriber in tuple(_subscribers):
        if not subscriber.enqueue(published, size):
            _subscribers.discard(subscriber)


def _bearer(request: Request) -> str | None:
    value = request.headers.get("authorization", "")
    if value.startswith("Bearer "):
        return value[7:].strip()
    return None


def _request_session(request: Request) -> Session | None:
    cookie_token = request.cookies.get(SESSION_COOKIE)
    cookie = sessions.get(cookie_token)
    bearer = sessions.by_bearer(_bearer(request))
    if cookie_token is not None and request.headers.get("authorization") is not None:
        _raise(401, "AUTH_SCHEME_MIXED", "use either session cookie or bearer authentication")
    return cookie or bearer


def _require_session(request: Request, *, roles: set[str] | None = None, csrf: bool = False) -> Session:
    session = _request_session(request)
    if session is None:
        _raise(401, "UNAUTHENTICATED", "authentication required")
    if roles is not None and session.role not in roles:
        _raise(403, "FORBIDDEN", "role is not allowed")
    if csrf and request.headers.get("authorization") is None and not hmac.compare_digest(request.headers.get("x-csrf-token", ""), session.csrf_token):
        _raise(403, "CSRF_INVALID", "csrf token is invalid")
    return session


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


def _activate_scheme(current: Scheme) -> None:
    global scheme, queues, variables, engine, frame_store
    scheme_uuid = UUID(current.scheme_id)
    previous_engine = engine
    frame_seq = previous_engine.frame_seq if previous_engine is not None and previous_engine.scheme.scheme_id == current.scheme_id else 0
    if previous_engine is not None:
        previous_engine.close()
    scheme = current
    queues = {}
    max_image_rows = 10
    for item in current.project.get("dataQueues", []):
        queue_uuid = str(uuid5(scheme_uuid, "queue/" + str(item["id"])))
        image_rows = int(item.get("imageRows", 10))
        max_image_rows = max(max_image_rows, image_rows)
        queues[str(item["id"])] = DataQueue(str(item["id"]), int(item.get("cacheRows", 256)), image_rows, queue_uuid)
    frame_store = FrameStore(image_rows=max_image_rows)
    events.clear()
    variables = VariableStore({
        str(item["name"]): int(item.get("initialValue", 0)) if item.get("type") == "int" else item.get("initialValue")
        for item in current.project.get("globalVariables", [])
    })
    engine = EngineService(current, variables, queues, frame_store, _broadcast, tcp_server, frame_seq=frame_seq)
    if tcp_server:
        tcp_server.events = current.project.get("communicationReceiveEvents", [])
        tcp_server.triggers = current.project.get("communicationTriggers", [])


def _find_legacy_scheme_source(scheme_id: str) -> tuple[Scheme, str] | None:
    roots = (Path(__file__).resolve().parents[3] / "examples", Path("/app/examples"))
    visited: set[Path] = set()
    for root in roots:
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if resolved in visited or not resolved.is_dir():
            continue
        visited.add(resolved)
        for candidate in sorted(resolved.glob("*.improject")):
            try:
                restored = import_scheme(candidate)
            except (OSError, SchemeError, ValueError):
                continue
            if restored.scheme_id == scheme_id:
                return restored, candidate.name
    return None


def _restore_registered_scheme(registry: SchemeRegistryStore) -> Scheme | None:
    documents = document_store()
    record = registry.active()
    if record is not None:
        try:
            restored = import_scheme(record["source"])
            if restored.scheme_id != record["schemeId"] or restored.source_sha256 != record["sourceSha256"]:
                raise SchemeError("stored scheme identity or checksum mismatch")
        except (SchemeError, ValueError, TypeError) as exc:
            _LOGGER.error("stored scheme registry entry is invalid code=SCHEME_REGISTRY_INVALID detail=%s", str(exc)[:160])
            registry.delete(str(record["schemeId"]))
            return None
        document_id = record["documentId"]
        existing_documents: list[dict[str, Any]] = []
        if document_id:
            try:
                bound_document = documents.get(document_id)
            except StoreError:
                bound_document = None
            if bound_document is not None and bound_document.get("schemeId") == restored.scheme_id:
                return restored
            existing_documents = documents.list(restored.scheme_id)
            if not existing_documents:
                _LOGGER.warning("stored scheme registration removed because its bound document is missing scheme_id=%s", restored.scheme_id)
                registry.delete(restored.scheme_id)
                return None
            document_id = existing_documents[0]["documentId"]
            registry.bind_document(restored.scheme_id, document_id)
        else:
            existing_documents = documents.list(restored.scheme_id)
        if not document_id and existing_documents:
            registry.bind_document(restored.scheme_id, existing_documents[0]["documentId"])
        return restored

    for scheme_id in documents.list_scheme_ids():
        source = _find_legacy_scheme_source(scheme_id)
        if source is None:
            continue
        restored, filename = source
        matching_documents = documents.list(scheme_id)
        registry.save_active(
            restored,
            source_filename=filename,
            document_id=matching_documents[0]["documentId"] if matching_documents else None,
        )
        _LOGGER.info("legacy scheme registry recovered from packaged project scheme_id=%s", scheme_id)
        return restored
    if documents.list_scheme_ids():
        _LOGGER.warning("legacy documents exist but no matching packaged project is available for scheme recovery")
    return None


def _persist_document_binding(document_id: str) -> None:
    if scheme_registry is None:
        return
    try:
        document = document_store().get(document_id)
        document_scheme_id = str(document.get("schemeId", ""))
        if document_scheme_id:
            scheme_registry.bind_document(document_scheme_id, document_id)
    except (StoreError, OSError, sqlite3.Error) as exc:
        _LOGGER.warning("scheme document binding update failed code=SCHEME_BINDING_WRITE detail=%s", str(exc)[:160])


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global tcp_server, gateway_settings, gateway_revision, gateway_source, gateway_metadata, gateway_config_error
    global scheme, scheme_registry, engine, queues, variables, frame_store
    if engine is not None:
        engine.close()
    scheme = None
    engine = None
    queues = {}
    variables = VariableStore()
    frame_store = FrameStore()
    sessions.initialize()
    base_url = os.getenv("UIAGENT_LLM_BASE_URL", "").strip()
    api_key = os.getenv("UIAGENT_LLM_API_KEY", "")
    model = os.getenv("UIAGENT_LLM_MODEL", "").strip()
    gateway_settings = None
    gateway_revision = 0
    gateway_source = "none"
    gateway_metadata = {}
    gateway_config_error = None
    if base_url or api_key or model:
        try:
            if not (base_url and api_key and model):
                raise GatewayError("GATEWAY_CONFIG_INVALID")
            gateway_settings = parse_settings(
                base_url,
                model,
                api_key,
                os.getenv("UIAGENT_LLM_ALLOWED_HOSTS", "").split(","),
                allow_loopback=os.getenv("UIAGENT_LLM_ALLOW_LOOPBACK", "false").casefold() == "true",
                timeout_seconds=float(os.getenv("UIAGENT_LLM_TIMEOUT_SECONDS", "50")),
                max_tokens=int(os.getenv("UIAGENT_LLM_MAX_TOKENS", "2048")),
            )
            gateway_revision = 1
            gateway_source = "environment"
        except (GatewayError, ValueError) as exc:
            gateway_settings = None
            code = getattr(exc, "code", "GATEWAY_CONFIG_INVALID")
            if code == "GATEWAY_SCHEME_DENIED" and base_url.lower().startswith("http://"):
                message = "非回环 HTTP 网关主机需要加入 UIAGENT_LLM_ALLOWED_HOSTS，或将 Base URL 改为 HTTPS。"
            elif code == "GATEWAY_HOST_NOT_ALLOWED":
                message = "网关主机未通过 SSRF 白名单校验，请检查 UIAGENT_LLM_ALLOWED_HOSTS。"
            elif code == "GATEWAY_CONFIG_INVALID":
                message = "网关配置不完整或参数无效，请核对 Base URL、Model、API Key 与超时设置。"
            else:
                message = "网关配置未通过安全校验，请检查 Base URL、允许主机和回环访问设置。"
            gateway_config_error = {"code": code, "message": message}
            _LOGGER.error("environment LLM gateway configuration disabled code=%s message=%s", code, message)
    host = os.getenv("UIAGENT_TCP_BIND_HOST", "127.0.0.1")
    port = int(os.getenv("UIAGENT_TCP_BIND_PORT", "15088"))
    tcp_server = TcpServer([], [], on_trigger=_tcp_trigger, host=host, port=port)
    if os.getenv("UIAGENT_START_TCP", "1") == "1":
        await tcp_server.start()
    scheme_registry = SchemeRegistryStore(default_data_dir() / "schemes.sqlite3")
    restored_scheme = _restore_registered_scheme(scheme_registry)
    if restored_scheme is not None:
        _activate_scheme(restored_scheme)
    try:
        yield
    finally:
        if tcp_server:
            await tcp_server.stop()


app = FastAPI(title="UIAgent", version="1.0.0", lifespan=lifespan)
app.include_router(
    document_router(
        _runtime_manifest,
        _broadcast,
        require_operator=lambda request: _require_session(request, roles={"operator"}, csrf=True),
        on_document_saved=_persist_document_binding,
    )
)


@app.middleware("http")
async def authenticate_mutations(request: Request, call_next: Any) -> Response:
    path = request.url.path
    if path.startswith("/api/v1/") and path not in {"/api/v1/health", "/api/v1/session/login", "/api/v1/session/token", "/api/v1/token"}:
        cookie_token = request.cookies.get(SESSION_COOKIE)
        cookie = sessions.get(cookie_token)
        bearer = sessions.by_bearer(_bearer(request))
        if cookie_token is not None and request.headers.get("authorization") is not None:
            return _error_response(request, 401, "AUTH_SCHEME_MIXED", "use either session cookie or bearer authentication")
        current = cookie or bearer
        if current is None:
            return _error_response(request, 401, "UNAUTHENTICATED", "authentication required")
        if path.startswith(("/api/v1/admin/", "/api/v1/agent/gateway")):
            if current.role != "admin":
                return _error_response(request, 403, "FORBIDDEN", "administrator role required")
        elif not path.startswith("/api/v1/session") and current.role != "operator":
            return _error_response(request, 403, "FORBIDDEN", "operator role required")
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and cookie is not None and not hmac.compare_digest(request.headers.get("x-csrf-token", ""), current.csrf_token):
            return _error_response(request, 403, "CSRF_INVALID", "csrf token is invalid")
    return cast(Response, await call_next(request))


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


@app.get("/api/v1/session")
async def get_session(request: Request, response: Response) -> dict[str, Any]:
    session = _request_session(request)
    if session is None:
        _raise(401, "UNAUTHENTICATED", "authentication required")
    return sessions.public(session)


@app.post("/api/v1/token")
@app.post("/api/v1/session/token")
@app.post("/api/v1/session/login")
async def login(request: Request, response: Response) -> Any:
    client_ip = _login_client_ip(request)
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        _raise(422, "LOGIN_INVALID", "login payload must be valid JSON")
    if not isinstance(payload, dict) or set(payload) - {"username", "password", "role"}:
        _raise(422, "LOGIN_INVALID", "login payload is invalid")
    username = payload.get("username")
    password = payload.get("password")
    requested_role = payload.get("role")
    if not isinstance(username, str) or not isinstance(password, str) or (requested_role is not None and not isinstance(requested_role, str)):
        _raise(422, "LOGIN_INVALID", "login payload is invalid")
    rate_limit = login_rate_limiter.check(client_ip, username)
    if rate_limit is not None:
        limited = _error_response(request, 429, "LOGIN_RATE_LIMITED", "too many login attempts")
        limited.headers["Retry-After"] = str(rate_limit)
        return limited
    previous_session = sessions.get(request.cookies.get(SESSION_COOKIE))
    session = await asyncio.to_thread(sessions.authenticate_login, username, password, requested_role)
    if session is None:
        login_rate_limiter.record_failure(client_ip, username)
        _raise(401, "LOGIN_FAILED", "login failed")
    login_rate_limiter.record_success(username)
    if previous_session is not None:
        sessions.revoke(previous_session)
        await _close_session_websockets(previous_session.session_id, code=4401)
    response.set_cookie(SESSION_COOKIE, session.cookie_token, httponly=True, samesite="strict", secure=os.getenv("UIAGENT_SESSION_SECURE", "false").casefold() == "true")
    return sessions.bearer_response(session)


@app.post("/api/v1/session/logout", status_code=204)
async def logout(request: Request) -> Response:
    session = _require_session(request, csrf=True)
    sessions.revoke(session)
    await _close_session_websockets(session.session_id, code=4401)
    out = Response(status_code=204)
    out.delete_cookie(SESSION_COOKIE)
    return out


def _account_id(value: str) -> int:
    try:
        account_id = int(value)
    except (TypeError, ValueError):
        _raise(422, "ACCOUNT_ID_INVALID", "account id is invalid")
    if account_id < 1:
        _raise(422, "ACCOUNT_ID_INVALID", "account id is invalid")
    return account_id


async def _revoke_account_sessions(account_id: int) -> None:
    for old_session in sessions.revoke_account(account_id):
        await _close_session_websockets(old_session.session_id, code=4401)


@app.get("/api/v1/admin/users")
async def list_admin_users(request: Request) -> dict[str, Any]:
    _require_session(request, roles={"admin"})
    return {"items": [account.public() for account in sessions.accounts.list()]}


@app.post("/api/v1/admin/users", status_code=201)
async def create_admin_user(request: Request) -> dict[str, Any]:
    _require_session(request, roles={"admin"}, csrf=True)
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        _raise(422, "ACCOUNT_INVALID", "account payload must be valid JSON")
    allowed = {"username", "displayName", "role", "password", "initialPassword"}
    if not isinstance(payload, dict) or set(payload) - allowed or not isinstance(payload.get("username"), str):
        _raise(422, "ACCOUNT_INVALID", "account payload is invalid")
    password = payload.get("password", payload.get("initialPassword"))
    if not isinstance(password, str):
        _raise(422, "ACCOUNT_PASSWORD_REQUIRED", "initial password is required")
    display_name = payload.get("displayName", payload["username"])
    role = payload.get("role", "operator")
    if not isinstance(display_name, str) or not isinstance(role, str):
        _raise(422, "ACCOUNT_INVALID", "account fields are invalid")
    try:
        account = sessions.accounts.create(payload["username"], display_name, role, password)
    except ValueError as exc:
        _raise(409 if "exists" in str(exc) else 422, "ACCOUNT_INVALID", str(exc))
    return account.public()


@app.patch("/api/v1/admin/users/{user_id}")
async def update_admin_user(user_id: str, request: Request) -> dict[str, Any]:
    current_session = _require_session(request, roles={"admin"}, csrf=True)
    account_id = _account_id(user_id)
    if current_session.account_id == account_id:
        # A self role change is allowed only when another enabled administrator
        # remains; self disable is always rejected to avoid locking out the UI.
        try:
            raw_self = await request.json()
        except (ValueError, UnicodeDecodeError):
            _raise(422, "ACCOUNT_INVALID", "account payload must be valid JSON")
        if isinstance(raw_self, dict) and raw_self.get("enabled") is False:
            _raise(409, "SELF_DISABLE_FORBIDDEN", "an administrator cannot disable the current account")
    else:
        try:
            raw_self = await request.json()
        except (ValueError, UnicodeDecodeError):
            _raise(422, "ACCOUNT_INVALID", "account payload must be valid JSON")
    payload = raw_self
    allowed = {"displayName", "role", "enabled", "password", "resetPassword"}
    if not isinstance(payload, dict) or not payload or set(payload) - allowed:
        _raise(422, "ACCOUNT_INVALID", "account patch is invalid")
    display_name = payload.get("displayName")
    role = payload.get("role")
    enabled = payload.get("enabled")
    password = payload.get("password", payload.get("resetPassword"))
    if display_name is not None and not isinstance(display_name, str):
        _raise(422, "ACCOUNT_INVALID", "displayName is invalid")
    if role is not None and not isinstance(role, str):
        _raise(422, "ACCOUNT_INVALID", "role is invalid")
    if enabled is not None and not isinstance(enabled, bool):
        _raise(422, "ACCOUNT_INVALID", "enabled is invalid")
    if password is not None and not isinstance(password, str):
        _raise(422, "ACCOUNT_INVALID", "password is invalid")
    try:
        account, revoke = sessions.accounts.update(
            account_id,
            display_name=display_name,
            role=role,
            enabled=enabled,
            password=password,
        )
    except KeyError:
        _raise(404, "ACCOUNT_NOT_FOUND", "account not found")
    except ValueError as exc:
        _raise(409 if "last enabled" in str(exc) else 422, "ACCOUNT_INVALID", str(exc))
    if revoke:
        await _revoke_account_sessions(account_id)
    return account.public()


@app.delete("/api/v1/admin/users/{user_id}", status_code=204)
async def delete_admin_user(user_id: str, request: Request) -> Response:
    current_session = _require_session(request, roles={"admin"}, csrf=True)
    account_id = _account_id(user_id)
    if current_session.account_id == account_id:
        _raise(409, "SELF_DELETE_FORBIDDEN", "an administrator cannot delete the current account")
    try:
        sessions.accounts.delete(account_id)
    except KeyError:
        _raise(404, "ACCOUNT_NOT_FOUND", "account not found")
    except ValueError as exc:
        _raise(409, "ACCOUNT_INVALID", str(exc))
    await _revoke_account_sessions(account_id)
    return Response(status_code=204)


@app.get("/api/v1/roles")
async def roles(request: Request) -> dict[str, Any]:
    session = _require_session(request)
    return {"role": session.role, "schemes": [] if scheme is None else [scheme.scheme_id], "flows": [] if scheme is None else [str(flow["id"]) for flow in scheme.flows]}


def _resolve_gateway_allowed_hosts(payload: dict[str, Any]) -> list[str]:
    if "allowedHosts" not in payload or payload.get("allowedHosts") is None:
        if gateway_settings is not None and gateway_settings.allowed_hosts:
            return list(gateway_settings.allowed_hosts)
        return [item.strip() for item in os.getenv("UIAGENT_LLM_ALLOWED_HOSTS", "").split(",") if item.strip()]
    hosts = payload.get("allowedHosts")
    if isinstance(hosts, str):
        return [item.strip() for item in hosts.split(",") if item.strip()]
    if not isinstance(hosts, list) or not all(isinstance(item, str) for item in hosts):
        _raise(422, "GATEWAY_CONFIG_INVALID", "allowedHosts is invalid")
    return hosts


@app.get("/api/v1/agent/gateway/status")
@app.get("/api/v1/agent/gateway")
async def gateway_status(request: Request) -> dict[str, Any]:
    _require_session(request, roles={"admin"})
    current = gateway_settings
    return {
        "configured": current is not None,
        "source": gateway_source,
        "baseUrl": current.base_url if current else gateway_metadata.get("baseUrl", ""),
        "baseUrlDisplay": current.display_url if current else gateway_metadata.get("baseUrlDisplay", ""),
        "model": current.model if current else gateway_metadata.get("model", ""),
        "allowedHosts": list(current.allowed_hosts) if current else gateway_metadata.get("allowedHosts", []),
        "apiKeyConfigured": bool(current and current.api_key),
        "revision": gateway_revision,
        "configError": gateway_config_error,
    }


@app.put("/api/v1/agent/gateway")
async def put_gateway(request: Request) -> dict[str, Any]:
    _require_session(request, roles={"admin"}, csrf=True)
    global gateway_settings, gateway_revision, gateway_source, gateway_metadata, gateway_config_error
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        _raise(422, "GATEWAY_CONFIG_INVALID", "gateway configuration must be valid JSON")
    allowed = {"baseUrl", "model", "apiKey", "allowedHosts", "allowLoopback"}
    if not isinstance(payload, dict) or set(payload) - allowed or not isinstance(payload.get("baseUrl"), str) or not isinstance(payload.get("model"), str):
        _raise(422, "GATEWAY_CONFIG_INVALID", "gateway configuration is invalid")
    normalized_base_url = payload["baseUrl"].rstrip("/")
    raw_key = payload.get("apiKey")
    if raw_key is None or raw_key == "":
        if gateway_settings is not None and gateway_settings.base_url == normalized_base_url:
            api_key = gateway_settings.api_key
        elif gateway_settings is not None and gateway_settings.base_url != normalized_base_url:
            _raise(422, "GATEWAY_API_KEY_REQUIRED", "apiKey is required when changing baseUrl")
        else:
            _raise(422, "GATEWAY_CONFIG_INVALID", "gateway apiKey is required")
    elif isinstance(raw_key, str):
        api_key = raw_key
    else:
        _raise(422, "GATEWAY_CONFIG_INVALID", "gateway apiKey is invalid")
    env_allow_loopback = os.getenv("UIAGENT_LLM_ALLOW_LOOPBACK", "false").casefold() == "true"
    req_allow_loopback = payload.get("allowLoopback")
    if req_allow_loopback is not None and not isinstance(req_allow_loopback, bool):
        _raise(422, "GATEWAY_CONFIG_INVALID", "allowLoopback must be boolean")
    if req_allow_loopback is True and not env_allow_loopback:
        _raise(403, "GATEWAY_ADDRESS_DENIED", "loopback gateway is disabled")
    allow_loopback = env_allow_loopback if req_allow_loopback is None else req_allow_loopback
    hosts = _resolve_gateway_allowed_hosts(payload)
    try:
        candidate = parse_settings(
            payload["baseUrl"],
            payload["model"],
            api_key,
            hosts,
            allow_loopback=allow_loopback,
            timeout_seconds=float(os.getenv("UIAGENT_LLM_TIMEOUT_SECONDS", "50")),
            max_tokens=int(os.getenv("UIAGENT_LLM_MAX_TOKENS", "2048")),
        )
        await validate_destination(candidate)
    except (GatewayError, ValueError) as exc:
        code = getattr(exc, "code", "GATEWAY_CONFIG_INVALID")
        status = 403 if code in GATEWAY_SECURITY_ERROR_CODES else 422
        _raise(status, code, "gateway target is denied by security policy" if status == 403 else "gateway configuration is invalid")
    gateway_settings = candidate
    gateway_revision += 1
    gateway_source = "memory"
    gateway_config_error = None
    gateway_metadata = {
        "baseUrl": candidate.base_url,
        "baseUrlDisplay": candidate.display_url,
        "model": candidate.model,
        "allowedHosts": list(candidate.allowed_hosts),
    }
    return {"revision": gateway_revision, "configured": True, "baseUrlDisplay": candidate.display_url, "model": candidate.model}


@app.delete("/api/v1/agent/gateway", status_code=204)
async def delete_gateway(request: Request) -> Response:
    _require_session(request, roles={"admin"}, csrf=True)
    global gateway_settings, gateway_revision, gateway_source, gateway_metadata, gateway_config_error
    gateway_settings = None
    gateway_revision += 1
    gateway_source = "none"
    gateway_metadata = {}
    gateway_config_error = None
    return Response(status_code=204)


@app.post("/api/v1/agent/gateway/test")
async def test_gateway(request: Request) -> dict[str, Any]:
    _require_session(request, roles={"admin"}, csrf=True)
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        _raise(422, "GATEWAY_CONFIG_INVALID", "gateway test payload must be valid JSON")
    if (
        not isinstance(payload, dict)
        or set(payload) - {"baseUrl", "model", "apiKey", "allowedHosts"}
        or not isinstance(payload.get("baseUrl"), str)
        or not isinstance(payload.get("model"), str)
    ):
        _raise(422, "GATEWAY_CONFIG_INVALID", "gateway test payload is invalid")
    raw_key = payload.get("apiKey")
    normalized_base_url = payload["baseUrl"].rstrip("/")
    if raw_key is None or raw_key == "":
        if gateway_settings is not None and gateway_settings.base_url == normalized_base_url:
            api_key = gateway_settings.api_key
        else:
            api_key = ""
    elif isinstance(raw_key, str):
        api_key = raw_key
    else:
        _raise(422, "GATEWAY_CONFIG_INVALID", "gateway apiKey is invalid")
    hosts = _resolve_gateway_allowed_hosts(payload)
    try:
        candidate = parse_settings(
            payload["baseUrl"],
            payload["model"],
            api_key,
            hosts,
            allow_loopback=os.getenv("UIAGENT_LLM_ALLOW_LOOPBACK", "false").casefold() == "true",
            timeout_seconds=float(os.getenv("UIAGENT_LLM_TIMEOUT_SECONDS", "50")),
            max_tokens=int(os.getenv("UIAGENT_LLM_MAX_TOKENS", "2048")),
        )
        return await test_connection(candidate)
    except (GatewayError, ValueError) as exc:
        code = getattr(exc, "code", "GATEWAY_TEST_FAILED")
        if code in GATEWAY_SECURITY_ERROR_CODES:
            _raise(403, code, "gateway target is denied by security policy")
        if code == "GATEWAY_CONFIG_INVALID" and not api_key:
            _raise(422, "GATEWAY_CONFIG_INVALID", "gateway apiKey is required")
        return {"reachable": False, "model": payload["model"][:200], "latencyMs": 0, "errorCode": code}


@app.post("/api/v1/agent/chat")
async def agent_chat(request: Request) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    if scheme is None:
        _raise(503, "NOT_READY", "no scheme has been imported")
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        _raise(422, "CHAT_REQUEST_INVALID", "chat payload must be valid JSON")
    if not isinstance(payload, dict):
        _raise(422, "CHAT_REQUEST_INVALID", "chat payload must be a JSON object")
    try:
        return await run_agent_chat(
            scheme,
            document_store(),
            payload,
            gateway_settings,
            manifest=_runtime_manifest(scheme.scheme_id),
            publish=_broadcast,
            is_disconnected=request.is_disconnected,
        )
    except ChatError as exc:
        status = (
            504
            if exc.code == "GATEWAY_TIMEOUT"
            else 502
            if exc.code in {"GATEWAY_UPSTREAM_ERROR", "GATEWAY_CONNECTION_FAILED"}
            else 409
            if exc.code in {"DOCUMENT_REVISION_CONFLICT", "SCHEME_REVISION_CONFLICT"}
            else 403
            if exc.code in (GATEWAY_SECURITY_ERROR_CODES | {"AGENT_ACTION_FORBIDDEN", "AGENT_ROLE_ESCALATION"})
            else 422
        )
        extra: dict[str, Any] = {}
        if exc.generation_id is not None:
            extra["generationId"] = exc.generation_id
        if exc.repair_rounds is not None:
            extra["repairRounds"] = exc.repair_rounds
        _raise(status, exc.code, exc.message, **extra)


@app.get("/api/v1/ready")
async def ready() -> dict[str, Any]:
    if scheme is None:
        _raise(503, "NOT_READY", "no scheme has been imported")
    sqlite_rw = False
    data_dir_writable = False
    try:
        store = document_store()
        with store.connection() as connection:
            connection.execute("SELECT 1").fetchone()
        db_parent = store.path.parent
        data_dir_writable = db_parent.exists() and os.access(db_parent, os.W_OK)
        sqlite_rw = store.path.exists() and os.access(store.path, os.R_OK | os.W_OK)
        if not data_dir_writable or not sqlite_rw:
            _raise(503, "DEPENDENCY_UNAVAILABLE", "data directory or sqlite database is not writable")
        operators = len(registry.ids())
        if operators != 14:
            _raise(503, "OPERATOR_REGISTRY_UNAVAILABLE", "operator registry is incomplete")
    except (OSError, sqlite3.Error):
        _raise(503, "DEPENDENCY_UNAVAILABLE", "a readiness dependency is unavailable")
    tcp_running = tcp_server is not None and tcp_server.server is not None
    tcp_sockets = cast(Any, tcp_server.server).sockets if tcp_running and tcp_server is not None else []
    return {
        "status": "ready",
        "schemeImported": True,
        "operators": operators,
        "schemeId": scheme.scheme_id,
        "checks": {
            "sqliteReadWrite": sqlite_rw,
            "dataDirWritable": data_dir_writable,
            "operatorRegistry": operators == 14,
            "tcpListener": tcp_running,
        },
        "capabilities": {"http": True, "websocket": True, "tcp": tcp_running, "agent": True, "preview": True},
        "ports": {"http": 8000, "tcp": tcp_sockets[0].getsockname()[1] if tcp_sockets else None},
    }


@app.post("/api/v1/schemes/import")
async def import_route(request: Request, response: Response) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    content_type = request.headers.get("content-type", "")
    multipart = content_type.startswith("multipart/")
    source_filename = "import.improject"
    try:
        if multipart:
            form = await request.form()
            upload = form.get("file")
            if not isinstance(upload, (UploadFile, StarletteUploadFile)):
                _raise(422, "FILE_REQUIRED", "multipart field 'file' is required")
            try:
                data = await upload.read(10 * 1024 * 1024 + 1)
                source_filename = upload.filename or source_filename
            finally:
                await upload.close()
        else:
            payload = await request.json()
            data = base64.b64decode(payload.get("content", ""), validate=True)
            if isinstance(payload.get("filename"), str):
                source_filename = payload["filename"]
        if len(data) > 10 * 1024 * 1024:
            _raise(413, "SCHEME_TOO_LARGE", "scheme exceeds 10 MiB")
        imported = import_scheme(data)
        diagnostics = imported.validate()
        if any(item.get("severity") == "error" for item in diagnostics):
            _raise(422, "SCHEME_INVALID", "scheme has blocking diagnostics", diagnostics=diagnostics)
        existing_documents = document_store().list(imported.scheme_id)
        if scheme_registry is not None:
            scheme_registry.save_active(
                imported,
                source_filename=source_filename,
                document_id=existing_documents[0]["documentId"] if existing_documents else None,
            )
        _activate_scheme(imported)
        for key in tuple(stats_clear_results):
            if key[0] == imported.scheme_id:
                stats_clear_results.pop(key, None)
        for key in tuple(trigger_idempotency_results):
            if key[0] == imported.scheme_id:
                trigger_idempotency_results.pop(key, None)
        path_mapper_mappings.pop(imported.scheme_id, None)
        response.status_code = 201 if multipart else 200
        return {"schemeId": imported.scheme_id, "revision": engine.scheme_revision if engine else 1, "counts": imported.counts(), "manifest": _runtime_manifest(imported.scheme_id), "diagnostics": diagnostics}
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
    return _runtime_manifest(scheme_id)


@app.get("/api/v1/schemes/{scheme_id}/export")
async def export(scheme_id: str, request: Request, format: str = "improject") -> Response:
    _require_session(request)
    current = _current(scheme_id)
    if format != "improject":
        _raise(422, "EXPORT_FORMAT_UNSUPPORTED", "only improject export is supported")
    data = current.export(engine.parameter_values() if engine is not None else None)
    return Response(data, media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{scheme_id}.improject"', "X-Scheme-SHA256": hashlib.sha256(data).hexdigest()})


@app.post("/api/v1/schemes/{scheme_id}/flows/{flow_id}/trigger", status_code=202)
async def trigger(scheme_id: str, flow_id: str, request: Request, body: TriggerBody | None = None) -> dict[str, Any]:
    current = _current(scheme_id)
    current_engine = engine
    if current_engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    request_body = body or TriggerBody()
    if request_body.preview:
        _raise(422, "PREVIEW_ROUTE_REQUIRED", "use POST /api/v1/schemes/{schemeId}/flows/{flowId}/preview for preview runs")
    idempotency_key = request.headers.get("idempotency-key")
    if idempotency_key:
        cached = trigger_idempotency_results.get((scheme_id, idempotency_key))
        if cached is not None:
            return cached
    aggregate_ids = {flow_id_value for queue in current.project.get("dataQueues", []) for flow_id_value in queue.get("triggerFlowIds", [])}
    flow_ids = [str(flow["id"]) for flow in current.flows if (request_body.scope == "all" or flow_id == "all") and flow.get("id") not in aggregate_ids or (request_body.scope != "all" and flow_id != "all" and (str(flow["id"]).lower() == flow_id.lower() or str(flow.get("name", "")).casefold() == flow_id.casefold()))]
    if not flow_ids:
        _raise(404, "FLOW_NOT_FOUND", "flow not found")
    cycle_id = request_body.cycleId or (str(uuid4()) if len(flow_ids) > 1 else None)
    results = await asyncio.gather(*(current_engine.trigger(item, request_body.inputs, payload={"variant": request_body.variant, "sample_index": 0, "path_mapper": path_mapper}, cycle_id=cycle_id, preview=False) for item in flow_ids), return_exceptions=True)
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
    response_body = {"runId": first_result["runId"], "flowId": first_result["flowId"] if len(results) == 1 else "all", "state": first_result["state"], "acceptedAt": datetime.now(UTC).isoformat(), "schemeRevision": current_engine.scheme_revision, "parameterRevision": current_engine.parameter_revision, "statsEpoch": current_engine.stats_epoch, "frameId": first_result.get("frameId"), "results": results if len(results) > 1 else None}
    if idempotency_key:
        _remember_bounded(trigger_idempotency_results, (scheme_id, idempotency_key), response_body)
    return response_body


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
async def execute_trigger(scheme_id: str, trigger_id: str, request: Request, body: TriggerBody | None = None) -> dict[str, Any]:
    _current(scheme_id)
    current_engine = engine
    if current_engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    request_body = body or TriggerBody()
    if request_body.preview:
        _raise(422, "PREVIEW_ROUTE_REQUIRED", "use POST /api/v1/schemes/{schemeId}/flows/{flowId}/preview for preview runs")
    idempotency_key = request.headers.get("idempotency-key")
    if idempotency_key:
        cached = trigger_idempotency_results.get((scheme_id, idempotency_key))
        if cached is not None:
            return cached
    manifest_triggers = _runtime_manifest(scheme_id).get("triggers", [])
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
    cycle_id = request_body.cycleId or (str(uuid4()) if len(flow_ids) > 1 else None)
    results = await asyncio.gather(
        *(
            current_engine.trigger(
                item,
                request_body.inputs,
                trigger_origin="manual",
                payload={"variant": request_body.variant, "sample_index": 0, "path_mapper": path_mapper},
                cycle_id=cycle_id,
                preview=False,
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
        if isinstance(result, RuntimeError) and str(result) == "ENGINE_REPLACED":
            _raise(409, "ENGINE_REPLACED", "scheme engine was replaced during the request")
        if isinstance(result, Exception):
            _raise(500, "ENGINE_ERROR", str(result))
    await _maybe_aggregate()
    first_result = cast(dict[str, Any], results[0])
    response_body = {
        "triggerId": str(matched["uuid"]),
        "runId": first_result["runId"],
        "flowId": first_result["flowId"] if len(results) == 1 else "all",
        "flowIds": flow_ids,
        "state": first_result["state"],
        "acceptedAt": datetime.now(UTC).isoformat(),
        "schemeRevision": current_engine.scheme_revision,
        "parameterRevision": current_engine.parameter_revision,
        "statsEpoch": current_engine.stats_epoch,
        "frameId": first_result.get("frameId"),
        "results": results if len(results) > 1 else None,
    }
    if idempotency_key:
        _remember_bounded(trigger_idempotency_results, (scheme_id, idempotency_key), response_body)
    return response_body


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


_RGB_COLOR_RE = re.compile(r"^\d{1,3},\d{1,3},\d{1,3}$")
_CONDITION_PORT_RE = re.compile(r"^[A-Za-z_]\w*$")


def _validate_conditions_text(text: str) -> None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or len(lines) > 64:
        _raise(422, "PARAMETER_FORMAT_INVALID", "conditions must contain 1 to 64 rules")
    for line in lines:
        if len(line) > 256:
            _raise(422, "PARAMETER_FORMAT_INVALID", "condition line exceeds 256 characters")
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != 3 or not _CONDITION_PORT_RE.fullmatch(parts[0]):
            _raise(422, "PARAMETER_FORMAT_INVALID", "condition line must follow port,min,max format")
        try:
            low, high = float(parts[1]), float(parts[2])
        except ValueError:
            _raise(422, "PARAMETER_FORMAT_INVALID", "condition bounds must be finite numbers")
        if not math.isfinite(low) or not math.isfinite(high) or low > high:
            _raise(422, "PARAMETER_FORMAT_INVALID", "condition bounds must be finite with min <= max")


def _validate_rgb_text(text: str) -> None:
    if not _RGB_COLOR_RE.fullmatch(text):
        _raise(422, "PARAMETER_FORMAT_INVALID", "color must follow R,G,B format")
    parts = [int(part) for part in text.split(",")]
    if any(not 0 <= channel <= 255 for channel in parts):
        _raise(422, "PARAMETER_FORMAT_INVALID", "RGB channels must be between 0 and 255")


def _validate_variable_calculation_param(scheme_obj: Scheme, node: dict[str, Any], key: str, value: str) -> None:
    node_uuid = str(node["uuid"])
    target_flow = next((flow for flow in scheme_obj.flows if str(UUID(str(flow["id"]))) == node["flowId"]), None)
    if key == "expression":
        allowed_names: set[str] = {str(port["portId"]) for port in node.get("inputPorts", []) if isinstance(port, dict) and port.get("portId")}
        if target_flow is not None:
            for sub in target_flow.get("inputSubscriptions", []):
                try:
                    if str(UUID(str(sub.get("targetNodeId", "")))) == node_uuid and sub.get("targetPortId"):
                        allowed_names.add(str(sub["targetPortId"]))
                except ValueError:
                    pass
        try:
            SafeExpression.validate_syntax(value, allowed_names if allowed_names else None)
        except (ValueError, TypeError) as exc:
            _raise(422, "PARAMETER_EXPRESSION_INVALID", str(exc))
    elif key == "output_type":
        expected_port = {"int": "out_int", "float": "out_float", "bool": "out_bool"}.get(value)
        if expected_port is None:
            _raise(422, "PARAMETER_ENUM_INVALID", "unsupported output_type")
        if target_flow is not None:
            for sub in target_flow.get("inputSubscriptions", []):
                try:
                    if str(UUID(str(sub.get("sourceNodeId", "")))) == node_uuid:
                        source_port = str(sub.get("sourcePortId", ""))
                        if source_port not in {expected_port, "value"}:
                            _raise(422, "PARAMETER_PORT_INCOMPATIBLE", f"downstream subscription expects port {source_port}, incompatible with output_type {value}")
                except ValueError:
                    pass


def _validate_parameter_batch(
    scheme_id: str,
    manifest: dict[str, Any],
    raw_changes: list[Any],
    *,
    preview: bool = False,
    expected_flow_uuid: str | None = None,
) -> list[dict[str, Any]]:
    current_scheme = _current(scheme_id)
    node_index = {str(node["uuid"]): node for node in manifest["nodes"]}
    normalized: list[dict[str, Any]] = []
    seen_parameters: set[tuple[str, str]] = set()
    per_node_pending: dict[str, dict[str, Any]] = {}
    required_keys = {"nodeId", "key", "value"} if preview else {"flowId", "nodeId", "key", "value"}
    for change in raw_changes:
        if not isinstance(change, dict) or set(change) != required_keys:
            _raise(422, "PREVIEW_PARAMETERS_INVALID" if preview else "PARAMETER_CHANGE_INVALID", "parameter change is invalid")
        node_id = str(change["nodeId"])
        key = str(change["key"])
        value = change["value"]
        identity = (node_id, key)
        if identity in seen_parameters:
            _raise(422, "PARAMETER_CHANGE_DUPLICATE", "a parameter may be changed only once per request")
        seen_parameters.add(identity)
        node = node_index.get(node_id)
        meta = next((item for item in node["parameters"] if item["key"] == key), None) if node else None
        if node is None or meta is None:
            _raise(422, "PREVIEW_PARAMETER_DENIED" if preview else "PARAMETER_NOT_WRITABLE", "parameter is not writable")
        flow_id = expected_flow_uuid if preview else change["flowId"]
        if node["flowId"] != flow_id or not meta["writable"] or (preview and not meta["previewable"]):
            _raise(422, "PREVIEW_PARAMETER_DENIED" if preview else "PARAMETER_NOT_WRITABLE", "parameter is not writable")
        param_type = meta["type"]
        if param_type == "integer":
            if type(value) is not int:
                _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_TYPE_INVALID", "integer parameter requires an integer")
        elif param_type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_TYPE_INVALID", "numeric parameter requires a finite number")
        elif param_type == "string":
            if not isinstance(value, str) or len(value) > int(meta.get("maxLength", 8192)):
                _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_TYPE_INVALID", "string parameter is invalid")
        elif param_type == "boolean" and not isinstance(value, bool):
            _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_TYPE_INVALID", "boolean parameter requires a boolean")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if ("minimum" in meta and value < meta["minimum"]) or ("maximum" in meta and value > meta["maximum"]):
                _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_RANGE_INVALID", "parameter value is outside the allowed range")
            step = meta.get("step")
            if step is not None:
                base = meta.get("minimum", 0)
                if type(step) is int and type(value) is int:
                    if (value - int(base)) % step != 0:
                        _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_STEP_INVALID", "parameter value violates step constraint")
                elif isinstance(step, (int, float)) and step > 0:
                    steps = (float(value) - float(base)) / float(step)
                    if abs(steps - round(steps)) > 1e-6:
                        _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_STEP_INVALID", "parameter value violates step constraint")
            if key == "block_size" and node.get("operatorId") == "indusmind.binarization" and int(value) % 2 == 0:
                _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_STEP_INVALID", "block_size must be an odd integer")
        if "enum" in meta and not any(type(value) is type(opt) and value == opt for opt in meta["enum"]):
            _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_ENUM_INVALID", "parameter value is not allowed")
        if key == "conditions" and node.get("operatorId") == "indusmind.condition-check" and isinstance(value, str):
            _validate_conditions_text(value)
        if key in {"text_color", "ok_color", "ng_color"} and isinstance(value, str):
            _validate_rgb_text(value)
        if node.get("operatorId") == "indusmind.variable-calculation" and key in {"expression", "output_type"} and isinstance(value, str):
            _validate_variable_calculation_param(current_scheme, node, key, value)
        per_node_pending.setdefault(node_id, {})[key] = value
        normalized.append({"flowId": str(node["flowId"]), "nodeId": node_id, "key": key, "value": value, "applies": str(meta["applies"])})
    for node_id, pending in per_node_pending.items():
        node = node_index[node_id]
        op_id = node.get("operatorId")
        effective = {str(param["key"]): param["current"] for param in node.get("parameters", [])}
        effective.update(pending)
        if op_id == "indusmind.connected-components":
            min_area = effective.get("min_area")
            max_area = effective.get("max_area")
            if isinstance(min_area, (int, float)) and isinstance(max_area, (int, float)) and min_area > max_area:
                _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_RANGE_INVALID", "min_area must be less than or equal to max_area")
        if op_id == "indusmind.select-shape":
            low = effective.get("min")
            high = effective.get("max")
            if isinstance(low, (int, float)) and isinstance(high, (int, float)) and low > high:
                _raise(422, "PREVIEW_PARAMETER_INVALID" if preview else "PARAMETER_RANGE_INVALID", "min must be less than or equal to max")
    return normalized


async def _run_preview(scheme_id: str, flow_id: str, authenticated: Session, payload: dict[str, Any]) -> dict[str, Any]:
    _current(scheme_id)
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    if not isinstance(payload, dict) or set(payload) - {"parameterOverrides", "assetId", "sessionId"}:
        _raise(422, "PREVIEW_PAYLOAD_INVALID", "preview payload contains unknown fields")
    try:
        flow, _ = engine._flow(flow_id)
    except KeyError:
        _raise(404, "FLOW_NOT_FOUND", "flow not found")
    session_id = payload.get("sessionId")
    if not isinstance(session_id, str) or not session_id or len(session_id) > 128:
        _raise(422, "PREVIEW_SESSION_INVALID", "preview session id is invalid")
    if session_id != authenticated.session_id:
        _raise(403, "PREVIEW_SESSION_MISMATCH", "preview results belong to the authenticated session")
    asset_id = payload.get("assetId")
    preview_source_image: ImageValue | None = None
    if asset_id is not None:
        if not isinstance(asset_id, str) or not frame_store.has(asset_id):
            _raise(404, "ASSET_NOT_FOUND", "preview asset not found")
        asset_frame = frame_store.get(asset_id)
        if asset_frame.preview and asset_id not in engine.preview_assets.get(authenticated.session_id, []):
            _raise(403, "PREVIEW_FRAME_FORBIDDEN", "preview asset belongs to another session")
        preview_source_image = ImageValue(asset_frame.image.copy(), source=asset_frame.source)
    else:
        pinned = frame_store.pinned_source(str(flow["id"]))
        if pinned is not None:
            preview_source_image = ImageValue(pinned.image.copy(), source=pinned.source)
    overrides = payload.get("parameterOverrides", [])
    if not isinstance(overrides, list):
        _raise(422, "PREVIEW_PARAMETERS_INVALID", "parameter overrides are invalid")
    manifest = _runtime_manifest(scheme_id)
    flow_uuid = str(UUID(str(flow["id"])))
    validated = _validate_parameter_batch(scheme_id, manifest, overrides, preview=True, expected_flow_uuid=flow_uuid)
    normalized: dict[str, dict[str, Any]] = {}
    for item in validated:
        normalized.setdefault(str(item["nodeId"]), {})[str(item["key"])] = item["value"]
    trigger_payload: dict[str, Any] = {
        "parameter_overrides": normalized,
        "path_mapper": path_mapper,
        "preview_session_id": session_id,
    }
    if preview_source_image is not None:
        trigger_payload["preview_source_image"] = preview_source_image
    result = await engine.trigger(str(flow["id"]), payload=trigger_payload, preview=True)
    if result.get("state") != "Ok":
        _raise(422, str(result.get("errorCode", "PREVIEW_FAILED")), "preview run failed")
    return {
        "previewRunId": result["runId"],
        "previewSessionId": session_id,
        "schemeRevision": engine.scheme_revision,
        "preview": True,
        "state": result["state"],
    }


@app.post("/api/v1/schemes/{scheme_id}/flows/{flow_id}/preview", status_code=202)
async def preview(scheme_id: str, flow_id: str, request: Request) -> dict[str, Any]:
    authenticated = _require_session(request, roles={"operator"}, csrf=True)
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        _raise(422, "PREVIEW_PAYLOAD_INVALID", "preview payload must be valid JSON")
    if not isinstance(payload, dict):
        _raise(422, "PREVIEW_PAYLOAD_INVALID", "preview payload must be a JSON object")
    return await _run_preview(scheme_id, flow_id, authenticated, payload)


@app.post("/api/v1/schemes/{scheme_id}/stats/clear")
async def clear_stats(scheme_id: str, request: Request, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    _current(scheme_id)
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    _require_session(request, roles={"operator"}, csrf=True)
    if request.headers.get("idempotency-key") is None:
        _raise(422, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key is required")
    if not isinstance(payload, dict) or "expectedStatsEpoch" not in payload or type(payload.get("expectedStatsEpoch")) is not int:
        _raise(422, "STATS_EPOCH_REQUIRED", "expectedStatsEpoch integer is required")
    key = request.headers["idempotency-key"]
    previous = stats_clear_results.get((scheme_id, key))
    if previous is not None:
        return previous
    try:
        result = await engine.clear_stats(payload["expectedStatsEpoch"])
    except RuntimeError:
        _raise(409, "STATS_EPOCH_CONFLICT", "statistics revision changed")
    _remember_bounded(stats_clear_results, (scheme_id, key), result)
    return result


@app.patch("/api/v1/schemes/{scheme_id}/parameters")
async def patch_parameters(scheme_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    _current(scheme_id)
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    _require_session(request, roles={"operator"}, csrf=True)
    expected_scheme = payload.get("expectedSchemeRevision")
    expected_param = payload.get("expectedParameterRevision")
    if type(expected_scheme) is not int or type(expected_param) is not int:
        _raise(422, "PARAMETER_REVISION_INVALID", "expected revisions must be integers")
    if expected_scheme != engine.scheme_revision or expected_param != engine.parameter_revision:
        _raise(409, "PARAMETER_REVISION_CONFLICT", "parameter revision changed")
    changes = payload.get("changes")
    if not isinstance(changes, list) or not changes or len(changes) > 64:
        _raise(422, "PARAMETER_CHANGES_INVALID", "changes must contain between one and 64 parameters")
    manifest = _runtime_manifest(scheme_id)
    normalized = _validate_parameter_batch(scheme_id, manifest, changes, preview=False)
    try:
        effective_after_run_id = engine.update_parameters(normalized)
    except RuntimeError:
        _raise(409, "ENGINE_BUSY", "parameter cannot be changed while flow is running")
    accepted = [{"flowId": item["flowId"], "nodeId": item["nodeId"], "key": item["key"], "value": item["value"]} for item in normalized]
    return {"parameterRevision": engine.parameter_revision, "accepted": accepted, "effectiveAfterRunId": effective_after_run_id}


def _resolve_saved_param_binding(scheme_id: str, binding_id: str) -> dict[str, Any] | None:
    try:
        saved_documents, _ = document_store().list_page(scheme_id, limit=200)
        for item in saved_documents:
            candidate = document_store().get(str(item["documentId"]))
            for binding in candidate.get("bindingSpec", {}).get("paramBindings", []):
                if isinstance(binding, dict) and binding.get("id") == binding_id:
                    return binding
    except (StoreError, OSError):
        return None
    return None


@app.post("/api/v1/schemes/{scheme_id}/parameters/reset")
async def reset_parameters(scheme_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    _current(scheme_id)
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    _require_session(request, roles={"operator"}, csrf=True)
    if not isinstance(payload, dict) or set(payload) - {"expectedSchemeRevision", "expectedParameterRevision", "scope", "target", "bindingId"}:
        _raise(422, "PARAMETER_RESET_INVALID", "reset payload contains unknown fields")
    expected_scheme = payload.get("expectedSchemeRevision")
    expected_param = payload.get("expectedParameterRevision")
    if type(expected_scheme) is not int or type(expected_param) is not int:
        _raise(422, "PARAMETER_REVISION_INVALID", "expected revisions must be integers")
    if expected_scheme != engine.scheme_revision or expected_param != engine.parameter_revision:
        _raise(409, "PARAMETER_REVISION_CONFLICT", "parameter revision changed")
    scope, target = payload.get("scope"), payload.get("target", {})
    if not isinstance(target, dict) or set(target) - {"flowId", "nodeId"} or scope not in {"scheme", "flow", "node"}:
        _raise(422, "PARAMETER_RESET_INVALID", "reset scope or target is invalid")
    if (scope == "scheme" and target) or (scope == "flow" and (not target.get("flowId") or target.get("nodeId"))) or (scope == "node" and (not target.get("flowId") or not target.get("nodeId"))):
        _raise(422, "PARAMETER_RESET_INVALID", "reset scope and target do not match")
    manifest = _runtime_manifest(scheme_id)
    binding_id_req = payload.get("bindingId")
    if binding_id_req is not None and not isinstance(binding_id_req, str):
        _raise(422, "PARAMETER_RESET_INVALID", "bindingId must be a string")
    saved_binding = _resolve_saved_param_binding(scheme_id, binding_id_req) if isinstance(binding_id_req, str) else None
    changes = []
    matched_binding = binding_id_req is None
    for node in manifest["nodes"]:
        if target.get("flowId") and node["flowId"] != target["flowId"]:
            continue
        if target.get("nodeId") and node["uuid"] != target["nodeId"]:
            continue
        for parameter in node["parameters"]:
            rules_binding_id = str(uuid5(UUID(scheme_id), f"rules/v1/{node['uuid']}/{parameter['key']}"))
            is_saved_match = (
                saved_binding is not None
                and saved_binding.get("flowId") == node["flowId"]
                and saved_binding.get("nodeId") == node["uuid"]
                and saved_binding.get("parameterKey") == parameter["key"]
            )
            is_rules_match = binding_id_req == rules_binding_id
            if is_saved_match or is_rules_match:
                matched_binding = True
            if parameter["writable"] and (binding_id_req is None or is_saved_match or is_rules_match):
                changes.append({
                    "flowId": node["flowId"],
                    "nodeId": node["uuid"],
                    "key": parameter["key"],
                    "value": engine.initial_parameter(node["uuid"], parameter["key"], parameter["default"]),
                    "applies": str(parameter["applies"]),
                })
    if not matched_binding:
        _raise(404, "PARAMETER_BINDING_NOT_FOUND", "parameter binding was not found")
    if target.get("flowId") and not any(flow["uuid"] == target["flowId"] for flow in manifest["flows"]):
        _raise(404, "FLOW_NOT_FOUND", "reset target flow was not found")
    if target.get("nodeId") and target["nodeId"] not in {node["uuid"] for node in manifest["nodes"]}:
        _raise(404, "NODE_NOT_FOUND", "reset target node was not found")
    if not changes:
        _raise(422, "PARAMETER_RESET_EMPTY", "reset scope has no writable parameters")
    try:
        effective_after_run_id = engine.reset_parameters(changes)
    except RuntimeError:
        _raise(409, "ENGINE_BUSY", "parameter cannot be reset while flow is running")
    accepted = [{"flowId": item["flowId"], "nodeId": item["nodeId"], "key": item["key"], "value": item["value"]} for item in changes]
    return {"parameterRevision": engine.parameter_revision, "accepted": accepted, "effectiveAfterRunId": effective_after_run_id}


@app.post("/api/v1/schemes/{scheme_id}/batches/{batch_id}/retry", status_code=202)
async def retry_batch(scheme_id: str, batch_id: str, request: Request) -> dict[str, Any]:
    if _current(scheme_id).scheme_id != scheme_id:
        _raise(404, "SCHEME_NOT_FOUND", "scheme not found")
    if engine is None:
        _raise(503, "NOT_READY", "engine is not ready")
    _require_session(request, roles={"operator"}, csrf=True)
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        payload = None
    if not isinstance(payload, dict) or type(payload.get("expectedStatsEpoch")) is not int:
        _raise(422, "STATS_EPOCH_REQUIRED", "expectedStatsEpoch integer is required")
    if payload["expectedStatsEpoch"] != engine.stats_epoch:
        _raise(409, "STATS_EPOCH_CONFLICT", "statistics revision changed")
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
async def reset_variables(request: Request) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    return {"epoch": await variables.reset(), "variables": await variables.snapshot()}


@app.get("/api/v1/queues")
async def get_queues() -> dict[str, Any]:
    current_queues = {queue_id: {"queueUuid": queue.queue_uuid, "depth": queue.depth(), "capacity": queue.cache_rows, "rows": [row.value for row in queue.snapshot()]} for queue_id, queue in queues.items()}
    failed = [] if engine is None or engine.coordinator is None else [{"batchId": batch_id} for batch_id in sorted(engine.coordinator.failed_batches)]
    return {"queues": current_queues, "failedBatches": failed}


@app.post("/api/v1/queues/reset")
async def reset_queues(request: Request) -> dict[str, str]:
    _require_session(request, roles={"operator"}, csrf=True)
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
async def upload_scheme_asset(scheme_id: str, request: Request, file: UploadFile = File(...), assetSetId: str | None = Form(default=None)) -> dict[str, Any]:  # noqa: B008
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    form = await request.form()
    if len(form.getlist("assetSetId")) > 1:
        _raise(422, "ASSET_SET_INVALID", "assetSetId may appear only once")
    if assetSetId is not None and (assetSetId not in asset_sets or asset_sets[assetSetId]["schemeId"] != scheme_id):
        _raise(404, "ASSET_SET_NOT_FOUND", "asset set not found")
    try:
        data = await file.read(20 * 1024 * 1024 + 1)
    finally:
        await file.close()
    result = await _asset_response(data)
    asset_owners[str(result["assetId"])] = scheme_id
    if assetSetId is not None:
        asset_membership[str(result["assetId"])] = assetSetId
        result["assetSetId"] = assetSetId
    return result


@app.post("/api/v1/assets/upload", status_code=201)
async def upload_asset(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
    _require_session(request, roles={"operator"}, csrf=True)
    try:
        data = await file.read(20 * 1024 * 1024 + 1)
    finally:
        await file.close()
    return await _asset_response(data)


@app.get("/api/v1/schemes/{scheme_id}/assets")
async def list_scheme_assets(scheme_id: str, request: Request, assetSetId: str | None = None) -> dict[str, Any]:
    _require_session(request)
    _current(scheme_id)
    if assetSetId is not None and (assetSetId not in asset_sets or asset_sets[assetSetId]["schemeId"] != scheme_id):
        _raise(404, "ASSET_SET_NOT_FOUND", "asset set not found")
    items = []
    for asset_id, owner_scheme_id in asset_owners.items():
        if owner_scheme_id != scheme_id:
            continue
        set_id = asset_membership.get(asset_id)
        if assetSetId is not None and set_id != assetSetId:
            continue
        try:
            frame = frame_store.get(asset_id)
        except KeyError:
            continue
        items.append({"assetId": asset_id, "assetSetId": set_id, "source": frame.source})
    return {"assets": items, "assetSets": [item for item in asset_sets.values() if item["schemeId"] == scheme_id]}


@app.delete("/api/v1/schemes/{scheme_id}/assets/{asset_id}", status_code=204)
async def delete_scheme_asset(scheme_id: str, asset_id: str, request: Request) -> Response:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    _require_scheme_if_match(request)
    if asset_owners.get(asset_id) != scheme_id:
        _raise(404, "ASSET_NOT_FOUND", "asset not found")
    if frame_store.has(asset_id) and not frame_store.remove(asset_id):
        _raise(409, "ASSET_IN_USE", "asset is referenced by a running flow")
    asset_owners.pop(asset_id, None)
    asset_membership.pop(asset_id, None)
    if engine is not None:
        engine.scheme_revision += 1
    return Response(status_code=204)


@app.get("/api/v1/frames/{frame_id}")
async def get_frame(frame_id: str, request: Request) -> Response:
    authenticated = _require_session(request)
    try:
        frame = frame_store.get(frame_id)
    except KeyError as exc:
        if str(exc).strip("'") == "FRAME_EVICTED":
            _raise(410, "FRAME_EVICTED", "frame was evicted")
        _raise(404, "FRAME_NOT_FOUND", "frame not found")
    if frame.preview and (engine is None or frame_id not in engine.preview_assets.get(authenticated.session_id, [])):
        _raise(403, "PREVIEW_FRAME_FORBIDDEN", "preview frame belongs to another session")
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


def _heartbeat_frame() -> dict[str, Any]:
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=30)
    return {
        "type": "heartbeat",
        "seq": _event_seq,
        "serverTime": now.isoformat().replace("+00:00", "Z"),
        "deadline": deadline.isoformat().replace("+00:00", "Z"),
    }


async def _build_ws_snapshot() -> dict[str, Any]:
    vars_snapshot = await variables.snapshot()
    queue_summaries = [
        {
            "queueId": queue_id,
            "queueUuid": queue.queue_uuid,
            "depth": queue.depth(),
            "capacity": queue.cache_rows,
        }
        for queue_id, queue in queues.items()
    ]
    flow_states = (
        {flow_id: str(runtime.state) for flow_id, runtime in engine.flows.items()}
        if engine is not None
        else {}
    )
    return {
        "type": "snapshot",
        "seq": _event_seq,
        "schemeRevision": engine.scheme_revision if engine else 1,
        "parameterRevision": engine.parameter_revision if engine else 1,
        "statsEpoch": engine.stats_epoch if engine else 0,
        "dataModel": {"variables": vars_snapshot},
        "queues": queue_summaries,
        "engine": {
            "schemeId": scheme.scheme_id if scheme else None,
            "flows": flow_states,
        },
    }


async def _websocket_loop(websocket: WebSocket, scheme_id: str | None = None) -> None:
    if not _origin_allowed(websocket.headers.get("origin")):
        await websocket.close(code=1008)
        return
    cookie_token = websocket.cookies.get(SESSION_COOKIE)
    cookie_session = sessions.get(cookie_token)
    bearer_value = websocket.headers.get("authorization", "")
    bearer_session = sessions.by_bearer(bearer_value[7:].strip() if bearer_value.startswith("Bearer ") else None)
    if (cookie_session is None and bearer_session is None) or (cookie_token is not None and websocket.headers.get("authorization") is not None):
        await websocket.close(code=4401)
        return
    auth_session = cookie_session or bearer_session
    if auth_session is None:
        await websocket.close(code=4401)
        return
    if auth_session.role != "operator":
        await websocket.close(code=4403)
        return
    await websocket.accept()
    if scheme_id is not None and (scheme is None or scheme.scheme_id != scheme_id):
        await websocket.close(code=4404)
        return
    raw_after = websocket.query_params.get("after")
    after_param: int | None = None
    if raw_after is not None and raw_after.isdigit():
        after_param = int(raw_after)

    subscriber = WSClientQueue()
    _subscribers.add(subscriber)
    _subscriber_sessions[subscriber] = auth_session.session_id
    _session_websockets.setdefault(auth_session.session_id, set()).add(websocket)
    send_lock = asyncio.Lock()

    async def safe_send(payload: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_json(payload)

    try:
        await safe_send({
            "type": "welcome",
            "connectionId": str(uuid4()),
            "sessionId": auth_session.session_id,
            "seq": _event_seq,
            "schemeRevision": engine.scheme_revision if engine else 1,
            "manifestRevision": scheme.manifest_revision if scheme else 1,
            "parameterRevision": engine.parameter_revision if engine else 1,
            "statsEpoch": engine.stats_epoch if engine else 0,
            "serverTime": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        })
        try:
            message = await asyncio.wait_for(websocket.receive_json(), 5.0)
            if not isinstance(message, dict) or message.get("type") not in {"subscribe", "heartbeat"}:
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
        raw_flow_ids = message.get("flowIds")
        subscribed_flow_ids: set[str] | None = (
            {str(fid) for fid in raw_flow_ids if isinstance(fid, str)}
            if isinstance(raw_flow_ids, list) and raw_flow_ids
            else None
        )
        since_seq = message.get("sinceSeq", 0)
        if type(since_seq) is not int or since_seq < 0:
            since_seq = 0
        effective_after = after_param if after_param is not None else since_seq
        has_explicit_after = after_param is not None or ("sinceSeq" in message and type(message.get("sinceSeq")) is int)

        ring_snapshot = list(events)
        oldest_seq = int(ring_snapshot[0].get("seq", 0)) if ring_snapshot else 0
        gap_resynced = False
        if has_explicit_after and ring_snapshot and oldest_seq > 1 and effective_after < oldest_seq:
            from_seq = effective_after + 1
            to_seq = max(from_seq, oldest_seq - 1)
            dropped_count = max(1, oldest_seq - effective_after - 1) if effective_after < oldest_seq - 1 else 1
            await safe_send({
                "type": "stream.gap",
                "fromSeq": from_seq,
                "toSeq": to_seq,
                "droppedCount": dropped_count,
                "reason": "ring_buffer_evicted",
            })
            snapshot_msg = await _build_ws_snapshot()
            await safe_send(snapshot_msg)
            gap_resynced = True

        if not gap_resynced:
            recent = [ev for ev in ring_snapshot if int(ev.get("seq", 0)) > effective_after]
            latest_valid_frame_seq: dict[str, int] = {}
            latest_valid_preview_seq: dict[str, int] = {}
            for ev in recent:
                if ev.get("type") != "frame.updated":
                    continue
                fid = str(ev.get("frameId") or "")
                flow_key = str(ev.get("flowId") or "")
                if not fid or not frame_store.has(fid):
                    continue
                if ev.get("preview") is True:
                    if ev.get("previewSessionId") == auth_session.session_id:
                        latest_valid_preview_seq[flow_key] = int(ev.get("seq", 0))
                else:
                    latest_valid_frame_seq[flow_key] = int(ev.get("seq", 0))
            for event in recent:
                ev_type = str(event.get("type") or "")
                if event.get("preview") is True and event.get("previewSessionId") != auth_session.session_id:
                    continue
                if subscribed_topics is not None and _event_topic(ev_type) not in subscribed_topics:
                    continue
                if subscribed_flow_ids is not None and event.get("flowId") is not None and str(event.get("flowId")) not in subscribed_flow_ids:
                    continue
                if ev_type == "frame.updated":
                    flow_key = str(event.get("flowId") or "")
                    expected_seq = latest_valid_preview_seq.get(flow_key) if event.get("preview") is True else latest_valid_frame_seq.get(flow_key)
                    if int(event.get("seq", -1)) != expected_seq:
                        continue
                await safe_send(event)

        if message.get("type") == "heartbeat":
            await safe_send(_heartbeat_frame())

        async def receiver() -> None:
            nonlocal subscribed_topics, subscribed_flow_ids
            try:
                while True:
                    incoming = await websocket.receive_json()
                    if not sessions.has(auth_session.session_id):
                        await websocket.close(code=4401)
                        return
                    if not isinstance(incoming, dict):
                        continue
                    msg_type = incoming.get("type")
                    if msg_type == "subscribe":
                        inc_topics = incoming.get("topics")
                        if isinstance(inc_topics, list):
                            if subscribed_topics is None:
                                subscribed_topics = {str(t) for t in inc_topics if isinstance(t, str)}
                            else:
                                subscribed_topics.update(str(t) for t in inc_topics if isinstance(t, str))
                        inc_flows = incoming.get("flowIds")
                        if isinstance(inc_flows, list):
                            subscribed_flow_ids = {str(f) for f in inc_flows if isinstance(f, str)}
                        client_seq = incoming.get("clientSeq", _event_seq)
                        await safe_send({"type": "ack", "seq": _event_seq, "clientSeq": client_seq if type(client_seq) is int else _event_seq})
                    elif msg_type == "unsubscribe":
                        inc_topics = incoming.get("topics")
                        if isinstance(inc_topics, list) and subscribed_topics is not None:
                            subscribed_topics.difference_update(str(t) for t in inc_topics if isinstance(t, str))
                        inc_flows = incoming.get("flowIds")
                        if isinstance(inc_flows, list) and subscribed_flow_ids is not None:
                            subscribed_flow_ids.difference_update(str(f) for f in inc_flows if isinstance(f, str))
                        client_seq = incoming.get("clientSeq", _event_seq)
                        await safe_send({"type": "ack", "seq": _event_seq, "clientSeq": client_seq if type(client_seq) is int else _event_seq})
                    elif msg_type == "ack":
                        client_seq = incoming.get("clientSeq", incoming.get("seq", _event_seq))
                        await safe_send({"type": "ack", "seq": _event_seq, "clientSeq": client_seq if type(client_seq) is int else _event_seq})
                    elif msg_type == "heartbeat":
                        await safe_send(_heartbeat_frame())
            except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
                return

        async def sender() -> None:
            try:
                while True:
                    if not sessions.has(auth_session.session_id):
                        await websocket.close(code=4401)
                        return
                    if subscriber.overflowed and subscriber.overflow_gap is not None:
                        await safe_send(subscriber.overflow_gap)
                        await websocket.close(code=1013)
                        return
                    try:
                        event = await subscriber.get(timeout=30.0)
                        if not sessions.has(auth_session.session_id):
                            await websocket.close(code=4401)
                            return
                        if event is None:
                            if subscriber.overflow_gap is not None:
                                await safe_send(subscriber.overflow_gap)
                            await websocket.close(code=1013)
                            return
                        ev_type = str(event.get("type") or "")
                        if event.get("preview") is True and event.get("previewSessionId") != auth_session.session_id:
                            continue
                        if subscribed_topics is not None and _event_topic(ev_type) not in subscribed_topics:
                            continue
                        if subscribed_flow_ids is not None and event.get("flowId") is not None and str(event.get("flowId")) not in subscribed_flow_ids:
                            continue
                        if scheme_id is None or event.get("flowId") in {None, scheme_id} or scheme_id == (scheme.scheme_id if scheme else None):
                            await safe_send(event)
                    except TimeoutError:
                        if not sessions.has(auth_session.session_id):
                            await websocket.close(code=4401)
                            return
                        await safe_send(_heartbeat_frame())
            except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
                return

        recv_task = asyncio.create_task(receiver())
        send_task = asyncio.create_task(sender())
        try:
            done, pending = await asyncio.wait({recv_task, send_task}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc is not None and not isinstance(exc, (WebSocketDisconnect, RuntimeError, ValueError, TypeError, asyncio.CancelledError)):
                    raise exc
        finally:
            if not recv_task.done():
                recv_task.cancel()
            if not send_task.done():
                send_task.cancel()
    except (WebSocketDisconnect, RuntimeError, ValueError, TypeError):
        return
    finally:
        _subscribers.discard(subscriber)
        _subscriber_sessions.pop(subscriber, None)
        sockets = _session_websockets.get(auth_session.session_id)
        if sockets is not None:
            sockets.discard(websocket)
            if not sockets:
                _session_websockets.pop(auth_session.session_id, None)


@app.websocket("/ws/v1/events")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await _websocket_loop(websocket)


@app.websocket("/ws/v1/schemes/{scheme_id}")
async def websocket_scheme_endpoint(websocket: WebSocket, scheme_id: str) -> None:
    await _websocket_loop(websocket, scheme_id)


def _validate_tcp_override(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        _raise(422, "TCP_OVERRIDE_INVALID", "tcp override must be an object")
    host = raw.get("host")
    port = raw.get("port")
    if not isinstance(host, str) or not host.strip() or type(port) is not int or not 1 <= port <= 65535:
        _raise(422, "TCP_OVERRIDE_INVALID", "tcp override is invalid")
    if not _is_loopback_host(host):
        _raise(403, "TCP_BINDING_DENIED", "non-loopback TCP bindings are not permitted in operator runtime settings")
    return {
        "host": host,
        "port": port,
        "framing": raw.get("framing", "newline"),
        "allowBroadcast": bool(raw.get("allowBroadcast", False)),
    }


def _apply_path_mapper_payload(scheme_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    global path_mapper
    raw_mappings = payload.get("mappings")
    if isinstance(raw_mappings, list) and all(isinstance(item, dict) for item in raw_mappings) and ("roots" not in payload):
        normalized_mappings: list[dict[str, str]] = []
        for item in raw_mappings:
            if set(item) - {"id", "sourcePrefix", "assetSetId"}:
                _raise(422, "INVALID_PATH_MAPPER", "mapping contains unknown fields")
            prefix = item.get("sourcePrefix")
            asset_set_id = item.get("assetSetId")
            if not isinstance(prefix, str) or not prefix.strip() or not isinstance(asset_set_id, str):
                _raise(422, "INVALID_PATH_MAPPER", "mapping requires sourcePrefix and assetSetId")
            if asset_set_id not in asset_sets or asset_sets[asset_set_id]["schemeId"] != scheme_id:
                _raise(404, "ASSET_SET_NOT_FOUND", "referenced asset set not found")
            mapping_id = str(item.get("id") or uuid5(UUID(scheme_id), f"path-mapping/{prefix.strip()}"))
            normalized_mappings.append({"id": mapping_id, "sourcePrefix": prefix.strip(), "assetSetId": asset_set_id})
        normalized_mappings.sort(key=lambda entry: len(entry["sourcePrefix"]), reverse=True)
        path_mapper_mappings[scheme_id] = normalized_mappings
        return {"mappings": normalized_mappings, "roots": [str(root) for root in path_mapper.roots] if path_mapper else []}
    roots = payload.get("roots", raw_mappings if isinstance(raw_mappings, list) else None)
    if roots is None:
        _raise(422, "INVALID_PATH_MAPPER", "path mapper requires roots or mappings")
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
    return {"roots": [str(root) for root in mapped.roots], "mappings": path_mapper_mappings.get(scheme_id, [])}


@app.get("/api/v1/schemes/{scheme_id}/settings")
async def get_settings(scheme_id: str, request: Request) -> dict[str, Any]:
    _require_session(request)
    _current(scheme_id)
    return {"schemeRevision": engine.scheme_revision if engine else 1, "runtime": scheme_settings.get(scheme_id, {}).get("runtime", {}), "tcpOverride": tcp_overrides.get(scheme_id), "broadcastPolicy": scheme_settings.get(scheme_id, {}).get("broadcastPolicy", {}), "pathMapper": scheme_settings.get(scheme_id, {}).get("pathMapper", {})}


@app.put("/api/v1/schemes/{scheme_id}/settings")
async def put_settings(scheme_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    global path_mapper
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    expected = payload.get("expectedSchemeRevision")
    if type(expected) is not int:
        _raise(422, "SCHEME_REVISION_REQUIRED", "expectedSchemeRevision integer is required")
    if engine is None or expected != engine.scheme_revision:
        _raise(409, "SCHEME_REVISION_CONFLICT", "scheme revision changed")
    old_settings = scheme_settings.get(scheme_id, {})
    old_values = {key: old_settings.get(key, {}) for key in ("runtime", "broadcastPolicy", "pathMapper")}
    incoming_values = {
        key: ({} if payload.get(key) is None else payload[key])
        for key in ("runtime", "broadcastPolicy", "pathMapper")
    }
    if engine.engine_state.value in {"Running", "SingleStep"} and (
        any(incoming_values[key] != old_values[key] for key in old_values)
        or (not incoming_values["pathMapper"] and (path_mapper is not None or bool(path_mapper_mappings.get(scheme_id))))
    ):
        _raise(409, "ENGINE_BUSY", "runtime settings cannot change while running")
    allowed = {"expectedSchemeRevision", "runtime", "tcpOverride", "broadcastPolicy", "pathMapper"}
    if set(payload) - allowed:
        _raise(422, "SETTINGS_INVALID", "unknown settings field")
    validated_tcp: dict[str, Any] | None = None
    if payload.get("tcpOverride") is not None:
        validated_tcp = _validate_tcp_override(payload["tcpOverride"])
    raw_path_mapper = payload.get("pathMapper")
    stored_path_mapper: dict[str, Any] = {}
    if raw_path_mapper is not None:
        if not isinstance(raw_path_mapper, dict):
            _raise(422, "INVALID_PATH_MAPPER", "pathMapper must be an object")
        if raw_path_mapper:
            stored_path_mapper = _apply_path_mapper_payload(scheme_id, raw_path_mapper)
        else:
            path_mapper = None
            path_mapper_mappings.pop(scheme_id, None)
    else:
        path_mapper = None
        path_mapper_mappings.pop(scheme_id, None)
    scheme_settings[scheme_id] = {
        "runtime": incoming_values["runtime"],
        "broadcastPolicy": incoming_values["broadcastPolicy"],
        "pathMapper": stored_path_mapper,
    }
    if validated_tcp is not None:
        tcp_overrides[scheme_id] = validated_tcp
    engine.scheme_revision += 1
    return {"schemeRevision": engine.scheme_revision, **scheme_settings[scheme_id], "tcpOverride": tcp_overrides.get(scheme_id)}


@app.put("/api/v1/schemes/{scheme_id}/tcp/override")
async def put_tcp_override(scheme_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    validated_tcp = _validate_tcp_override(payload)
    expected = payload.get("expectedSchemeRevision")
    if type(expected) is not int:
        _raise(422, "SCHEME_REVISION_REQUIRED", "expectedSchemeRevision integer is required")
    if engine is None or expected != engine.scheme_revision:
        _raise(409, "SCHEME_REVISION_CONFLICT", "scheme revision changed")
    tcp_overrides[scheme_id] = validated_tcp
    engine.scheme_revision += 1
    return {"schemeRevision": engine.scheme_revision, "tcpOverride": tcp_overrides[scheme_id]}


@app.delete("/api/v1/schemes/{scheme_id}/tcp/override", status_code=204)
async def delete_tcp_override(scheme_id: str, request: Request) -> Response:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    _require_scheme_if_match(request)
    tcp_overrides.pop(scheme_id, None)
    if engine is not None:
        engine.scheme_revision += 1
    return Response(status_code=204)


@app.post("/api/v1/surfaces/{surface_id}/actions", status_code=202)
async def surface_action(surface_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    session = _require_session(request, roles={"operator"}, csrf=True)
    allowed = {"trigger.run", "stats.clear", "engine.stop", "param.propose", "param.reset", "param.preview"}
    action_name = payload.get("actionName")
    component_id = payload.get("componentId")
    allowed_fields = {
        "actionName",
        "componentId",
        "bindingId",
        "value",
        "expectedStatsEpoch",
        "expectedSchemeRevision",
        "expectedParameterRevision",
        "scope",
        "target",
        "triggerId",
        "flowId",
        "parameterOverrides",
        "assetId",
        "sessionId",
        "variant",
    }
    if action_name not in allowed or not isinstance(component_id, str) or set(payload) - allowed_fields:
        _raise(403, "ACTION_NOT_ALLOWED", "surface action is not registered")
    if action_name in {"param.propose", "param.reset", "param.preview"} and session.role not in {"operator"}:
        _raise(403, "FORBIDDEN", "operator role required")
    if scheme is None:
        _raise(503, "NOT_READY", "no scheme has been imported")
    registered: dict[str, Any] | None = None
    try:
        saved_documents, _ = document_store().list_page(scheme.scheme_id, limit=200)
        for item in saved_documents:
            candidate = document_store().get(str(item["documentId"]))
            surface = candidate.get("a2uiDocument", {}).get("createSurface", {})
            if surface.get("surfaceId") == surface_id:
                registered = candidate
                break
    except (StoreError, OSError):
        registered = None
    if registered is None:
        _raise(404, "SURFACE_NOT_FOUND", "surface is not registered")
    components = registered.get("a2uiDocument", {}).get("createSurface", {}).get("components", [])
    component = next((item for item in components if isinstance(item, dict) and item.get("id") == component_id), None)
    if component is None:
        _raise(403, "ACTION_NOT_ALLOWED", "component is not registered on this surface")
    actions = registered.get("bindingSpec", {}).get("actions", [])
    action_binding = next(
        (
            item
            for item in actions
            if isinstance(item, dict) and item.get("componentId") == component_id and item.get("actionName") == action_name
        ),
        None,
    )
    bound = action_binding is not None
    declared = component.get("onPropose", {}).get("event", {}).get("name") == action_name if isinstance(component.get("onPropose"), dict) and isinstance(component["onPropose"].get("event"), dict) else False
    declared = declared or (action_name == "param.preview" and component.get("component") == "ParamControlPanel" and component.get("previewEnabled") is True)
    if not bound and not declared:
        _raise(403, "ACTION_NOT_ALLOWED", "action is not registered on this component")
    if action_binding is not None and isinstance(action_binding.get("scope"), dict):
        required_role = action_binding["scope"].get("role")
        if isinstance(required_role, str) and not _role_satisfies(session.role, required_role):
            _raise(403, "FORBIDDEN", "role does not satisfy action binding scope")
    if action_name == "stats.clear":
        if engine is None:
            _raise(503, "NOT_READY", "engine is not ready")
        key = request.headers.get("idempotency-key", "")
        if not key:
            _raise(422, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key is required")
        expected_epoch = payload.get("expectedStatsEpoch")
        if type(expected_epoch) is not int:
            _raise(422, "STATS_EPOCH_REQUIRED", "expectedStatsEpoch integer is required")
        result = stats_clear_results.get((scheme.scheme_id, key))
        if result is None:
            try:
                result = await engine.clear_stats(expected_epoch)
            except RuntimeError:
                _raise(409, "STATS_EPOCH_CONFLICT", "statistics revision changed")
            _remember_bounded(stats_clear_results, (scheme.scheme_id, key), result)
        return {"accepted": True, "schemeRevision": engine.scheme_revision, **result}
    if action_name == "engine.stop":
        result = await _control(scheme.scheme_id, "all", "stop")
        return {"accepted": True, "schemeRevision": engine.scheme_revision if engine else 1, **result}
    if action_name == "trigger.run":
        if action_binding is None:
            _raise(403, "ACTION_NOT_ALLOWED", "trigger action is not bound")
        trigger_id = payload.get("triggerId")
        if not isinstance(trigger_id, str):
            _raise(422, "TRIGGER_ID_INVALID", "trigger id is required")
        declared_trigger_id = (
            component.get("action", {}).get("event", {}).get("context", {}).get("triggerId")
            if isinstance(component.get("action"), dict)
            else None
        )
        if isinstance(declared_trigger_id, str) and trigger_id.lower() != declared_trigger_id.lower():
            _raise(403, "ACTION_NOT_ALLOWED", "triggerId does not match component binding")
        manifest_triggers = _runtime_manifest(scheme.scheme_id).get("triggers", [])
        matched_trigger = next(
            (
                item
                for item in manifest_triggers
                if str(item.get("uuid", "")).lower() == trigger_id.lower()
                or str(item.get("sourceId", "")).lower() == trigger_id.lower()
            ),
            None,
        )
        if matched_trigger is None:
            _raise(404, "TRIGGER_NOT_FOUND", "trigger not found")
        allowed_flows = action_binding.get("scope", {}).get("flowIds") if isinstance(action_binding.get("scope"), dict) else None
        if isinstance(allowed_flows, list) and {str(fid) for fid in matched_trigger.get("targetFlowIds", [])} != {str(fid) for fid in allowed_flows}:
            _raise(403, "ACTION_NOT_ALLOWED", "trigger target flows exceed component binding scope")
        result = await execute_trigger(scheme.scheme_id, trigger_id, request, TriggerBody(variant=str(payload.get("variant", "ok"))))
        return {"accepted": True, **result}
    if action_name in {"param.propose", "param.reset"}:
        binding_id = payload.get("bindingId")
        binding = next((item for item in registered.get("bindingSpec", {}).get("paramBindings", []) if isinstance(item, dict) and item.get("id") == binding_id and item.get("componentId") == component_id), None)
        if action_name == "param.propose":
            if binding is None or binding.get("apply") == "idle-only":
                _raise(403, "PARAMETER_NOT_WRITABLE", "parameter is not registered for online updates")
            result = await patch_parameters(scheme.scheme_id, request, {"expectedSchemeRevision": payload.get("expectedSchemeRevision"), "expectedParameterRevision": payload.get("expectedParameterRevision"), "changes": [{"flowId": binding["flowId"], "nodeId": binding["nodeId"], "key": binding["parameterKey"], "value": payload.get("value")}]})
        else:
            if action_binding is None:
                _raise(403, "ACTION_NOT_ALLOWED", "reset action is not bound on this component")
            bound_scope = action_binding.get("scope")
            bound_target = {k: v for k, v in (action_binding.get("target") or {}).items() if v is not None} if isinstance(action_binding.get("target"), dict) else {}
            requested_scope = payload.get("scope", bound_scope)
            requested_target_raw = payload.get("target", bound_target)
            if not isinstance(requested_target_raw, dict):
                _raise(422, "PARAMETER_RESET_INVALID", "reset target must be an object")
            requested_target = {k: v for k, v in requested_target_raw.items() if v is not None}
            if requested_scope != bound_scope or requested_target != bound_target:
                _raise(403, "ACTION_NOT_ALLOWED", "reset scope or target does not match component binding")
            if action_binding.get("bindingId") is not None and binding_id != action_binding.get("bindingId"):
                _raise(403, "ACTION_NOT_ALLOWED", "reset bindingId does not match component binding")
            reset_payload: dict[str, Any] = {
                "scope": requested_scope,
                "target": requested_target,
                "expectedSchemeRevision": payload.get("expectedSchemeRevision"),
                "expectedParameterRevision": payload.get("expectedParameterRevision"),
            }
            if binding_id is not None:
                reset_payload["bindingId"] = binding_id
            result = await reset_parameters(scheme.scheme_id, request, reset_payload)
        return {"accepted": True, "schemeRevision": engine.scheme_revision if engine else 1, **result}
    if action_name == "param.preview":
        flow_id = payload.get("flowId")
        if not isinstance(flow_id, str):
            _raise(422, "PREVIEW_FLOW_REQUIRED", "preview flow is required")
        previewable_flows = {
            str(item.get("flowId"))
            for item in registered.get("bindingSpec", {}).get("paramBindings", [])
            if isinstance(item, dict) and item.get("componentId") == component_id and item.get("previewable") is True
        }
        if flow_id not in previewable_flows:
            _raise(403, "ACTION_NOT_ALLOWED", "preview flow is outside component binding scope")
        preview_payload: dict[str, Any] = {"sessionId": session.session_id}
        for key in ("parameterOverrides", "assetId", "sessionId"):
            if key in payload:
                preview_payload[key] = payload[key]
        result = await _run_preview(scheme.scheme_id, flow_id, session, preview_payload)
        return {"accepted": True, **result}
    return {"accepted": True, "surfaceId": surface_id, "actionName": action_name, "schemeRevision": engine.scheme_revision if engine else 1}


@app.post("/api/v1/schemes/{scheme_id}/assets/sets", status_code=201)
async def create_asset_set(scheme_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    expected = payload.get("expectedSchemeRevision")
    if type(expected) is not int:
        _raise(422, "SCHEME_REVISION_REQUIRED", "expectedSchemeRevision integer is required")
    if engine is None or expected != engine.scheme_revision:
        _raise(409, "SCHEME_REVISION_CONFLICT", "scheme revision changed")
    if not isinstance(payload.get("name"), str) or not payload["name"].strip():
        _raise(422, "ASSET_SET_INVALID", "asset set name is required")
    asset_set_id = str(uuid4())
    asset_sets[asset_set_id] = {"assetSetId": asset_set_id, "schemeId": scheme_id, "name": payload["name"].strip()}
    engine.scheme_revision += 1
    return {"assetSetId": asset_set_id, "name": asset_sets[asset_set_id]["name"], "schemeRevision": engine.scheme_revision}


@app.put("/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}")
async def put_asset_set(scheme_id: str, asset_set_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    expected = payload.get("expectedSchemeRevision")
    if type(expected) is not int:
        _raise(422, "SCHEME_REVISION_REQUIRED", "expectedSchemeRevision integer is required")
    if engine is None or expected != engine.scheme_revision:
        _raise(409, "SCHEME_REVISION_CONFLICT", "scheme revision changed")
    item = asset_sets.get(asset_set_id)
    if item is None or item["schemeId"] != scheme_id:
        _raise(404, "ASSET_SET_NOT_FOUND", "asset set not found")
    if not isinstance(payload.get("name"), str) or not payload["name"].strip():
        _raise(422, "ASSET_SET_INVALID", "asset set name is required")
    item["name"] = payload["name"].strip()
    engine.scheme_revision += 1
    return {"assetSetId": asset_set_id, "name": item["name"], "schemeRevision": engine.scheme_revision}


@app.delete("/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}", status_code=204)
async def delete_asset_set(scheme_id: str, asset_set_id: str, request: Request) -> Response:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    _require_scheme_if_match(request)
    item = asset_sets.get(asset_set_id)
    if item is None or item["schemeId"] != scheme_id:
        _raise(404, "ASSET_SET_NOT_FOUND", "asset set not found")
    if any(value == asset_set_id for value in asset_membership.values()) or asset_set_id in asset_set_assignments:
        _raise(409, "ASSET_SET_IN_USE", "asset set is referenced")
    asset_sets.pop(asset_set_id, None)
    if engine is not None:
        engine.scheme_revision += 1
    return Response(status_code=204)


@app.put("/api/v1/schemes/{scheme_id}/assets/sets/{asset_set_id}/assignment")
async def assign_asset_set(scheme_id: str, asset_set_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    if asset_set_id not in asset_sets or asset_sets[asset_set_id]["schemeId"] != scheme_id:
        _raise(404, "ASSET_SET_NOT_FOUND", "asset set not found")
    if engine is not None and engine.engine_state.value in {"Running", "SingleStep"}:
        _raise(409, "ENGINE_BUSY", "asset assignment is idle-only")
    flow_id = payload.get("flowId")
    if flow_id is None:
        asset_set_assignments.pop(asset_set_id, None)
        return {"assetSetId": asset_set_id, "flowId": None, "loop": False}
    if not isinstance(flow_id, str) or not isinstance(payload.get("loop"), bool):
        _raise(422, "ASSET_ASSIGNMENT_INVALID", "asset assignment is invalid")
    if not any(str(flow.get("id")) == flow_id for flow in _current(scheme_id).flows):
        _raise(404, "FLOW_NOT_FOUND", "flow not found")
    asset_set_assignments[asset_set_id] = {"flowId": flow_id, "loop": payload["loop"]}
    return {"assetSetId": asset_set_id, **asset_set_assignments[asset_set_id]}


@app.put("/api/v1/schemes/{scheme_id}/path-mapper")
async def put_path_mapper(scheme_id: str, request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    if engine is not None and engine.engine_state.value in {"Running", "SingleStep"}:
        _raise(409, "ENGINE_BUSY", "path mapper is referenced by an active run")
    raw_mappings = payload.get("mappings")
    is_mapping_spec = isinstance(raw_mappings, list) and all(isinstance(item, dict) for item in raw_mappings) and ("roots" not in payload)
    expected_present = "expectedSchemeRevision" in payload
    if is_mapping_spec or expected_present:
        expected = payload.get("expectedSchemeRevision")
        if type(expected) is not int:
            _raise(422, "SCHEME_REVISION_REQUIRED", "expectedSchemeRevision integer is required")
        if engine is None or expected != engine.scheme_revision:
            _raise(409, "SCHEME_REVISION_CONFLICT", "scheme revision changed")
    result = _apply_path_mapper_payload(scheme_id, payload)
    if engine is not None:
        if is_mapping_spec or expected_present:
            engine.scheme_revision += 1
        result["schemeRevision"] = engine.scheme_revision
    return result


@app.delete("/api/v1/schemes/{scheme_id}/path-mapper")
async def delete_path_mapper(scheme_id: str, request: Request) -> dict[str, Any]:
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    _require_scheme_if_match(request)
    if engine is not None and engine.engine_state.value in {"Running", "SingleStep"}:
        _raise(409, "ENGINE_BUSY", "path mapper is referenced by an active run")
    global path_mapper
    path_mapper = None
    path_mapper_mappings.pop(scheme_id, None)
    if scheme_id in scheme_settings:
        scheme_settings[scheme_id]["pathMapper"] = {}
    if engine is not None:
        engine.scheme_revision += 1
    return {"status": "ok", "schemeRevision": engine.scheme_revision if engine is not None else 1}


@app.delete("/api/v1/schemes/{scheme_id}/path-mapper/{mapping_id}", status_code=204)
async def delete_path_mapping(scheme_id: str, mapping_id: str, request: Request) -> Response:
    global path_mapper
    _require_session(request, roles={"operator"}, csrf=True)
    _current(scheme_id)
    _require_scheme_if_match(request)
    if engine is not None and engine.engine_state.value in {"Running", "SingleStep"}:
        _raise(409, "ENGINE_BUSY", "path mapper is referenced by an active run")
    scheme_mappings = path_mapper_mappings.get(scheme_id, [])
    remaining_mappings = [
        item
        for idx, item in enumerate(scheme_mappings)
        if item.get("id") != mapping_id and item.get("sourcePrefix") != mapping_id and str(idx) != mapping_id
    ]
    if len(remaining_mappings) != len(scheme_mappings):
        path_mapper_mappings[scheme_id] = remaining_mappings
        if engine is not None:
            engine.scheme_revision += 1
        return Response(status_code=204)
    if path_mapper is None:
        _raise(404, "PATH_MAPPING_NOT_FOUND", "path mapping not found")
    matches = [index for index, root in enumerate(path_mapper.roots) if str(index) == mapping_id or str(root) == mapping_id]
    if not matches:
        _raise(404, "PATH_MAPPING_NOT_FOUND", "path mapping not found")
    path_mapper = PathMapper([str(root) for index, root in enumerate(path_mapper.roots) if index not in matches]) if len(path_mapper.roots) > len(matches) else None
    if engine is not None:
        engine.scheme_revision += 1
    return Response(status_code=204)
