"""运行时：方案状态、算子服务、流程调度（手动/连续/队列/TCP 触发）、统计与 WS 事件聚合。"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Iterable
from typing import Any

from ..assets.browse import resolve_within_roots
from ..assets.path_mapping import PathMapping, resolve_source_path
from ..communication.queues import DataQueueManager, QueueState
from ..communication.rules import match_events
from ..communication.tcp_server import TcpServer
from ..config import Settings
from ..operators.base import OperatorError, OperatorServices, port_lookup
from ..recipe.manifest import build_manifest, node_display_name
from ..recipe.models import Flow, Node, ParsedRecipe
from ..recipe.parser import RecipeParseError, parse_improject
from ..storage.db import Storage
from .dag import build_graph
from .frames import FrameStore
from .runner import FlowRunner, RunContext

logger = logging.getLogger(__name__)

MAX_WS_MESSAGE_BYTES = 512 * 1024
TREND_POINTS = 100
MAX_QUEUE_DRAIN_ROUNDS = 64
STAT_GLOBALS = ("ProductTotal", "ProductOK", "ProductNG", "ProductRate")
RECEIVE_DATA_OP = "indusmind.receive-data"


# --------------------------------------------------------------------------- 运行期事务


class _RunTransaction:
    """把一次运行的外部副作用（全局变量 / TCP 广播 / 队列写入）暂存起来。

    只有整轮运行没有出现 ``empty`` 或 ``error`` 节点时才 ``commit``；否则 ``discard``，
    由此保证"数据不完整的一轮绝不写出半套统计、绝不发出半条 TCP 汇总"。
    """

    def __init__(self, runtime: Runtime, enabled: bool) -> None:
        self.runtime = runtime
        self.enabled = enabled
        self.globals: dict[str, Any] = {}
        self.tcp: list[bytes | str] = []
        self.queues: list[tuple[str, Any]] = []

    def commit(self) -> None:
        for name, value in self.globals.items():
            self.runtime.set_global(name, value)
        for queue_ref, payload in self.queues:
            try:
                self.runtime.queues.push(queue_ref, payload)
            except KeyError:  # pragma: no cover - 提交期队列被重配
                logger.error("提交队列写入失败，队列不存在：%s", queue_ref)
        for payload in self.tcp:
            self.runtime.tcp.broadcast(payload)

    def discard(self) -> None:
        self.globals.clear()
        self.tcp.clear()
        self.queues.clear()


class _TxQueueService:
    def __init__(self, runtime: Runtime, tx: _RunTransaction) -> None:
        self._runtime = runtime
        self._tx = tx

    def push(self, queue_ref: str, payload: Any) -> dict[str, Any]:
        if self._tx.enabled:
            try:
                info = self._runtime.queues.info(queue_ref)
            except KeyError as exc:
                raise OperatorError("QUEUE_NOT_FOUND", f"数据队列不存在：{queue_ref}", {"queue": queue_ref}) from exc
            self._tx.queues.append((queue_ref, payload))
            return info
        try:
            return self._runtime.queues.push(queue_ref, payload)
        except KeyError as exc:
            raise OperatorError("QUEUE_NOT_FOUND", f"数据队列不存在：{queue_ref}", {"queue": queue_ref}) from exc

    def take(
        self,
        queue_ref: str,
        rows: int,
        timeout_ms: int,
        *,
        run_id: str | None = None,
        node_id: str | None = None,
    ) -> tuple[list[Any], bool]:
        try:
            return self._runtime.queues.take(queue_ref, rows, timeout_ms, run_id=run_id, node_id=node_id)
        except KeyError as exc:
            raise OperatorError("QUEUE_NOT_FOUND", f"数据队列不存在：{queue_ref}", {"queue": queue_ref}) from exc


class _TxGlobalService:
    def __init__(self, runtime: Runtime, tx: _RunTransaction) -> None:
        self._runtime = runtime
        self._tx = tx

    def get(self, name: str, default: Any = None) -> Any:
        if self._tx.enabled and name in self._tx.globals:
            return self._tx.globals[name]
        return self._runtime.get_global(name, default)

    def set(self, name: str, value: Any) -> None:
        if self._tx.enabled:
            self._tx.globals[name] = value
            return
        self._runtime.set_global(name, value)


class _TxTcpService:
    def __init__(self, runtime: Runtime, tx: _RunTransaction) -> None:
        self._runtime = runtime
        self._tx = tx

    def broadcast(self, payload: bytes | str) -> int:
        if self._tx.enabled:
            self._tx.tcp.append(payload)
            return self._runtime.tcp.connection_count()
        return self._runtime.tcp.broadcast(payload)

    def last_received(self) -> str | None:
        return self._runtime.tcp.last_received()


class _CursorService:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime

    def next_index(self, key: str, total: int, loop: bool) -> int:
        with self._runtime.cursor_lock:
            current = self._runtime.cursors.get(key, 0)
            if total <= 0:
                raise IndexError("没有可读取的条目")
            if current >= total:
                if not loop:
                    raise IndexError("已读完且未开启循环")
                current = 0
            self._runtime.cursors[key] = current + 1
            return current


class _SourceService:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime

    def resolve(self, node_id: str, recipe_path: str) -> dict[str, Any]:
        runtime = self._runtime
        override = runtime.source_overrides.get(node_id)
        if override:
            try:
                path = resolve_within_roots(override, runtime.settings.image_allowed_roots)
            except Exception as exc:
                return {"path": None, "origin": "override-invalid", "note": f"在线来源覆盖无效：{exc}"}
            return {"path": path, "origin": "override", "note": f"使用在线来源覆盖：{override}"}
        roots = tuple(runtime.settings.image_allowed_roots)
        from pathlib import Path

        from ..assets.browse import PathSecurityError

        try:
            return resolve_source_path(recipe_path, tuple(Path(r) for r in roots), runtime.path_mapping)
        except PathSecurityError as exc:
            raise OperatorError(
                "PATH_FORBIDDEN",
                f"图像来源路径越界，拒绝读取：{exc.message}",
                {"nodeId": node_id, "recipePath": recipe_path},
            ) from exc


class Runtime:
    def __init__(self, settings: Settings, storage: Storage | None = None) -> None:
        self.settings = settings
        self.storage = storage or Storage(settings.db_path)
        self.frames = FrameStore(settings.frame_max_count, settings.frame_max_bytes)
        self.path_mapping = PathMapping.from_env()

        self.scheme_id: str | None = None
        self.scheme_name: str = ""
        self.scheme_epoch = 0
        self.parsed: ParsedRecipe | None = None
        self.param_overrides: dict[str, dict[str, Any]] = {}
        self.source_overrides: dict[str, str] = {}
        self.node_results: dict[str, dict[str, Any]] = {}
        self.globals: dict[str, Any] = {}
        self.globals_lock = threading.RLock()
        self.cursors: dict[str, int] = {}
        self.cursor_lock = threading.RLock()
        self.stats: dict[str, dict[str, Any]] = {}
        self.trends: dict[str, deque] = {}
        self.trend_points: dict[str, deque] = {}
        self.last_run: dict[str, Any] | None = None
        self.runs_total = 0
        self.tcp_bind_error: str | None = None
        self._raw_outputs: dict[str, dict[str, dict[str, Any]]] = {}

        self.queues = DataQueueManager(on_push=self._on_queue_push)
        self.tcp = TcpServer(
            settings.tcp_bind_host,
            settings.tcp_port,
            max_connections=settings.tcp_max_connections,
            idle_timeout_s=settings.tcp_idle_timeout_s,
            max_line_bytes=settings.tcp_max_line_bytes,
            on_line=self._on_line,
        )
        self._cursor_service = _CursorService(self)
        self._source_service = _SourceService(self)
        self.services = self._services_for(_RunTransaction(self, enabled=False))

        self._loop: asyncio.AbstractEventLoop | None = None
        self._flow_locks: dict[str, asyncio.Lock] = {}
        self._semaphore = asyncio.Semaphore(max(1, settings.max_workers))
        self._planned: set[str] = set()
        self._drain_task: asyncio.Task | None = None
        self._continuous_task: asyncio.Task | None = None
        self._continuous_flows: list[str] = []
        self._continuous_interval_ms: int = settings.continuous_min_interval_ms
        self._continuous_stop = asyncio.Event()
        self._subscribers: set[asyncio.Queue] = set()
        self._pending: list[dict[str, Any]] = []
        self._flush_task: asyncio.Task | None = None
        self._seq = 0
        self._state_lock = threading.RLock()
        self._closing = False

    def _services_for(self, tx: _RunTransaction) -> OperatorServices:
        return OperatorServices(
            queues=_TxQueueService(self, tx),
            globals=_TxGlobalService(self, tx),
            tcp=_TxTcpService(self, tx),
            cursors=self._cursor_service,
            sources=self._source_service,
            settings=self.settings,
        )

    # ------------------------------------------------------------------ 生命周期

    async def startup(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.settings.ensure_dirs()
        scheme = self.storage.load_active_scheme()
        if scheme is not None:
            try:
                self._apply_scheme(scheme["raw"], scheme["sourceName"], scheme_id=scheme["id"], persist=False)
                logger.info("已从持久化恢复方案 %s", scheme["id"])
            except RecipeParseError as exc:  # pragma: no cover - 持久化数据损坏
                logger.error("持久化方案无法解析：%s", exc.message)
        if self.settings.tcp_port > 0:
            try:
                await self.tcp.start()
                self.tcp_bind_error = None
            except OSError as exc:  # pragma: no cover - 端口被占用
                self.tcp_bind_error = str(exc)
                logger.error("TCP 服务端启动失败：%s", exc)

    async def shutdown(self) -> None:
        self._closing = True
        await self.stop_continuous()
        tasks = [task for task in (self._drain_task, self._flush_task) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._drain_task = None
        self._flush_task = None
        await self.tcp.stop()
        self.storage.close()

    # ------------------------------------------------------------------ 方案管理

    def import_scheme(self, payload: bytes | str | dict[str, Any], source_name: str) -> dict[str, Any]:
        parsed = parse_improject(payload, source_name=source_name, port_lookup=port_lookup)
        _reject_error_diagnostics(parsed)
        raw = parsed.raw
        scheme_id = str(raw.get("project", {}).get("id") or uuid.uuid4().hex)
        self._apply_scheme(raw, source_name, scheme_id=scheme_id, persist=True, parsed=parsed)
        return {
            "schemeId": scheme_id,
            "name": self.scheme_name,
            "sourceName": source_name,
            "flows": len(parsed.project.flows),
            "nodes": sum(len(f.nodes) for f in parsed.project.flows),
            "epoch": self.scheme_epoch,
            "diagnostics": [d.model_dump() for d in parsed.diagnostics],
        }

    def _apply_scheme(
        self,
        raw: dict[str, Any],
        source_name: str,
        *,
        scheme_id: str,
        persist: bool,
        parsed: ParsedRecipe | None = None,
    ) -> None:
        parsed = parsed or parse_improject(raw, source_name=source_name, port_lookup=port_lookup)
        _reject_error_diagnostics(parsed)
        self.parsed = parsed
        self.scheme_id = scheme_id
        self.scheme_name = source_name or scheme_id
        self.param_overrides = self.storage.get_param_overrides(scheme_id)
        self.source_overrides = self.storage.get_source_overrides(scheme_id)
        self.node_results = self.storage.latest_node_results(scheme_id)
        self.queues.configure(parsed.project.dataQueues)
        self._init_globals(persisted=self.storage.get_globals(scheme_id))
        self._init_stats()
        self.cursors.clear()
        self.frames.clear()
        self._planned.clear()
        self._raw_outputs.clear()
        if persist:
            self.storage.save_scheme(
                scheme_id=scheme_id,
                name=self.scheme_name,
                source_name=source_name,
                imported_at=time.time(),
                size_bytes=parsed.size_bytes,
                raw=parsed.raw,
                diagnostics=[d.model_dump() for d in parsed.diagnostics],
                activate=True,
            )
        self._announce_scheme_change()

    def _announce_scheme_change(self) -> None:
        """方案代次加一并广播：帧缓存已被清空，前端必须丢弃切换前取到的图像 URL。"""
        self.scheme_epoch += 1
        self.publish({"type": "scheme.changed", "schemeId": self.scheme_id, "epoch": self.scheme_epoch})

    def export_scheme(self, *, original: bool = False) -> dict[str, Any]:
        """导出配方；默认把当前在线参数覆盖写回 ``parameters[k].value``（保留 type）。"""
        if self.parsed is None:
            raise RecipeParseError("尚未导入方案")
        if original or not self.param_overrides:
            return self.parsed.raw
        raw = copy.deepcopy(self.parsed.raw)
        for flow in raw.get("project", {}).get("flows", []):
            for node in flow.get("nodes", []):
                overrides = self.param_overrides.get(node.get("id"))
                if not overrides:
                    continue
                parameters = node.setdefault("parameters", {})
                for key, value in overrides.items():
                    entry = parameters.get(key)
                    if isinstance(entry, dict):
                        entry["value"] = value
                    else:
                        parameters[key] = {"type": None, "value": value}
        return raw

    def restore_scheme(self) -> dict[str, Any]:
        """还原为导入时的配方：清空在线覆盖、队列、全局变量、节点结果与统计。"""
        if self.parsed is None or self.scheme_id is None:
            raise RecipeParseError("尚未导入方案")
        self.storage.clear_param_overrides(self.scheme_id)
        self.storage.clear_source_overrides(self.scheme_id)
        self.storage.clear_globals(self.scheme_id)
        self.storage.clear_node_results(self.scheme_id)
        self.param_overrides = {}
        self.source_overrides = {}
        self.node_results = {}
        self.queues.clear()
        self._init_globals(persisted={})
        self._init_stats()
        self.cursors.clear()
        self.frames.clear()
        self.last_run = None
        self.runs_total = 0
        self._raw_outputs.clear()
        self._announce_scheme_change()
        return {"schemeId": self.scheme_id, "restored": True, "epoch": self.scheme_epoch}

    def manifest(self) -> dict[str, Any]:
        if self.parsed is None:
            raise RecipeParseError("尚未导入方案")
        return build_manifest(self.parsed, param_overrides=self.param_overrides, source_overrides=self.source_overrides)

    def _init_globals(self, *, persisted: dict[str, Any]) -> None:
        values: dict[str, Any] = {}
        if self.parsed is not None:
            for item in self.parsed.project.globalVariables:
                values[item.name] = _coerce_global(item.type, item.initialValue)
        values.update(persisted)
        with self.globals_lock:
            self.globals = values

    def get_global(self, name: str, default: Any = None) -> Any:
        with self.globals_lock:
            return self.globals.get(name, default)

    def set_global(self, name: str, value: Any) -> None:
        with self.globals_lock:
            self.globals[name] = value
        if self.scheme_id:
            self.storage.set_global(self.scheme_id, name, value)

    def _init_stats(self) -> None:
        self.stats = {}
        self.trends = {}
        self.trend_points = {}
        if self.parsed is None:
            return
        for flow in self.parsed.project.flows:
            self.stats[flow.id] = _empty_stats(flow.id, flow.name)

    # ------------------------------------------------------------------ 参数与来源覆盖

    def node_params(self, node_id: str) -> dict[str, Any]:
        node = self._require_node(node_id)
        definition = _definition_for(node)
        raw = {key: value.model_dump() for key, value in node.parameters.items()}
        overrides = self.param_overrides.get(node_id, {})
        return {
            "nodeId": node_id,
            "opId": node.operator.id,
            "displayName": node_display_name(node),
            "recipeParams": raw,
            "overrides": overrides,
            "schema": [spec.to_dict() for spec in definition.params_schema] if definition else [],
        }

    def set_node_params(self, node_id: str, values: dict[str, Any]) -> dict[str, Any]:
        node = self._require_node(node_id)
        definition = _definition_for(node)
        if definition is None:
            raise OperatorError("UNSUPPORTED_OPERATOR", f"算子未注册：{node.operator.id}", {"nodeId": node_id})
        from ..operators.params import ParamValidationError, validate_overrides

        try:
            coerced = validate_overrides(definition, values)
        except ParamValidationError as exc:
            raise OperatorError("PARAM_INVALID", "参数校验失败", {"errors": exc.errors}) from exc
        current = dict(self.param_overrides.get(node_id, {}))
        current.update(coerced)
        self.param_overrides[node_id] = current
        if self.scheme_id:
            self.storage.set_param_overrides(self.scheme_id, node_id, coerced)
        self.publish({"type": "params.changed", "nodeId": node_id, "overrides": current})
        return {"nodeId": node_id, "overrides": current}

    def reset_node_params(self, node_id: str, keys: list[str] | None = None) -> dict[str, Any]:
        self._require_node(node_id)
        current = dict(self.param_overrides.get(node_id, {}))
        if keys:
            for key in keys:
                current.pop(key, None)
        else:
            current = {}
        if current:
            self.param_overrides[node_id] = current
        else:
            self.param_overrides.pop(node_id, None)
        if self.scheme_id:
            self.storage.delete_param_overrides(self.scheme_id, node_id, keys)
        self.publish({"type": "params.changed", "nodeId": node_id, "overrides": current})
        return {"nodeId": node_id, "overrides": current}

    def set_source_override(self, node_id: str, source_path: str) -> dict[str, Any]:
        self._require_node(node_id)
        resolved = resolve_within_roots(source_path, self.settings.image_allowed_roots)
        self.source_overrides[node_id] = str(resolved)
        if self.scheme_id:
            self.storage.set_source_override(self.scheme_id, node_id, str(resolved))
        self.publish({"type": "source.changed", "nodeId": node_id, "sourcePath": str(resolved)})
        return {"nodeId": node_id, "sourcePath": str(resolved)}

    def clear_source_override(self, node_id: str) -> dict[str, Any]:
        self._require_node(node_id)
        self.source_overrides.pop(node_id, None)
        if self.scheme_id:
            self.storage.delete_source_override(self.scheme_id, node_id)
        self.publish({"type": "source.changed", "nodeId": node_id, "sourcePath": None})
        return {"nodeId": node_id, "sourcePath": None}

    # ------------------------------------------------------------------ 队列完整性

    def _node_param(self, node: Node, key: str, default: Any) -> Any:
        override = self.param_overrides.get(node.id, {})
        if key in override:
            return override[key]
        entry = node.parameters.get(key)
        if entry is None or entry.value is None:
            return default
        return entry.value

    def _node_int_param(self, node: Node, key: str, default: int) -> int:
        raw = self._node_param(node, key, default)
        try:
            return max(1, int(str(raw)))
        except (TypeError, ValueError):
            return default

    def queue_requests(self, flow: Flow) -> list[tuple[str, str, int]]:
        """流程的"数据完整性栅栏"：触发该流程的队列中，被其 receive-data 节点消费的那些。

        返回 ``(队列 id, 节点 id, 行数)``；空列表表示该流程没有跨流程数据依赖。
        """
        if self.parsed is None:
            return []
        by_ref: dict[str, Any] = {}
        for queue in self.parsed.project.dataQueues:
            by_ref[queue.id] = queue
            if queue.name:
                by_ref[queue.name] = queue
        requests: list[tuple[str, str, int]] = []
        for node in flow.nodes:
            if node.operator.id != RECEIVE_DATA_OP:
                continue
            if str(self._node_param(node, "source", "data-queue")) != "data-queue":
                continue
            ref = str(self._node_param(node, "data_queue", "")).strip()
            found = by_ref.get(ref)
            if found is None or flow.id not in found.triggerFlowIds:
                continue
            requests.append((found.id, node.id, self._node_int_param(node, "row_num", 1)))
        return requests

    # ------------------------------------------------------------------ 流程执行

    def resolve_flow(self, flow_ref: str) -> Flow | None:
        if self.parsed is None:
            return None
        for flow in self.parsed.project.flows:
            if flow.id == flow_ref or flow.name == flow_ref:
                return flow
        return None

    def triggerable_flows(self) -> list[Flow]:
        """可被外部事件触发的流程：排除仅由数据队列异步触发的流程。"""
        if self.parsed is None:
            return []
        queue_triggered: set[str] = set()
        for queue in self.parsed.project.dataQueues:
            queue_triggered.update(queue.triggerFlowIds)
        return [flow for flow in self.parsed.project.flows if flow.id not in queue_triggered]

    async def run_flow(
        self,
        flow_ref: str,
        trigger: dict[str, Any] | None = None,
        *,
        queue_requests: list[tuple[str, str, int]] | None = None,
    ) -> dict[str, Any]:
        """运行一个流程。

        有跨流程队列依赖（``queue_requests`` 非空）时：
        1. 先在同一把锁里为所有关联队列原子预留所需行；任何一队不足就整体放弃，
           返回 ``status="incomplete"`` + ``reason="queue_data_incomplete"``，不执行任何节点、
           不写全局变量、不发 TCP；
        2. 运行期间全局变量 / TCP 广播 / 队列写入全部进事务暂存；
        3. 出现 ``empty`` 或 ``error`` 节点就整体丢弃暂存并标记 ``incomplete``，
           预留但未被消费的行原样放回队列。
        """
        if self.parsed is None:
            raise RecipeParseError("尚未导入方案")
        flow = self.resolve_flow(flow_ref)
        if flow is None:
            raise KeyError(f"流程不存在：{flow_ref}")
        trigger = trigger or {"kind": "manual"}
        requests = self.queue_requests(flow) if queue_requests is None else list(queue_requests)
        run_id = f"run_{uuid.uuid4().hex[:12]}"

        if requests:
            reserved, missing = self.queues.try_reserve(run_id, requests)
            if not reserved:
                record = self._incomplete_record(flow, run_id, trigger, missing)
                self._after_run(record)
                return record

        tx = _RunTransaction(self, enabled=bool(requests))
        ctx = RunContext(
            scheme_id=self.scheme_id or "",
            run_id=run_id,
            services=self._services_for(tx),
            frames=self.frames,
            settings=self.settings,
            param_overrides=self.param_overrides,
            node_results=self.node_results,
            emit=self.publish,
        )
        lock = self._flow_locks.setdefault(flow.id, asyncio.Lock())
        try:
            async with lock:
                async with self._semaphore:
                    record = await FlowRunner(ctx).run(flow, trigger=trigger)
        finally:
            remaining = self.queues.remaining_reserved(run_id) if requests else {}
            self.queues.release(run_id)
        self._remember_raw_outputs(flow.id, ctx.raw_outputs)

        if requests:
            summary = record["summary"]
            barrier_ids = sorted({queue_id for queue_id, _node_id, _count in requests})
            if summary.get("empty"):
                tx.discard()
                record["status"] = "incomplete"
                record["incomplete"] = {
                    "reason": "queue_data_incomplete",
                    "missing": sorted(remaining) or barrier_ids,
                }
            elif summary.get("error"):
                tx.discard()
                record["status"] = "incomplete"
                record["incomplete"] = {"reason": "run_failed", "missing": []}
            else:
                tx.commit()
        self._after_run(record)
        return record

    def _incomplete_record(
        self, flow: Flow, run_id: str, trigger: dict[str, Any], missing: list[str]
    ) -> dict[str, Any]:
        now = time.time()
        return {
            "runId": run_id,
            "schemeId": self.scheme_id or "",
            "flowId": flow.id,
            "flowName": flow.name,
            "trigger": trigger,
            "status": "incomplete",
            "startedAt": now,
            "finishedAt": now,
            "durationMs": 0.0,
            "summary": {"total": 0, "ok": 0, "ng": 0, "error": 0, "skipped": 0, "empty": 0, "unsupported": 0},
            "nodes": [],
            "diagnostics": [],
            "incomplete": {"reason": "queue_data_incomplete", "missing": list(missing)},
        }

    async def run_flows(self, flow_refs: list[str], trigger: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """按给定顺序串行运行多个流程；任一流程不存在则整体拒绝，不产生部分运行。"""
        if self.parsed is None:
            raise RecipeParseError("尚未导入方案")
        flows: list[Flow] = []
        for ref in flow_refs:
            flow = self.resolve_flow(ref)
            if flow is None:
                raise KeyError(f"流程不存在：{ref}")
            flows.append(flow)
        return [await self.run_flow(flow.id, trigger) for flow in flows]

    def _remember_raw_outputs(self, flow_id: str, raw_outputs: dict[str, dict[str, Any]]) -> None:
        """缓存某流程最近一次运行里各节点的原始输出，供单节点重跑复用上游。

        含数组（图像）的节点整节点不缓存：这类上游缺失时单节点重跑会明确回退为整流程重跑，
        绝不拿缺胳膊少腿的输入去跑一个节点。
        """
        kept: dict[str, dict[str, Any]] = {}
        for node_id, ports in raw_outputs.items():
            if not ports or any(_contains_array(value) for value in ports.values()):
                continue
            kept[node_id] = dict(ports)
        self._raw_outputs[flow_id] = kept

    async def run_node(
        self, node_id: str, trigger: dict[str, Any] | None = None, *, reuse_upstream: bool = True
    ) -> dict[str, Any]:
        """只重跑一个节点。

        上游原始输出齐全且 ``reuse_upstream`` 为真时直接复用缓存；否则明确回退为整流程重跑，
        并在返回里写明 ``fallback``/``missingUpstream``。
        """
        if self.parsed is None:
            raise RecipeParseError("尚未导入方案")
        self._require_node(node_id)
        flow_id = self.flow_id_of_node(node_id)
        flow = self.resolve_flow(flow_id)
        if flow is None:  # pragma: no cover - 节点必然属于某个流程
            raise KeyError(f"流程不存在：{flow_id}")
        graph = build_graph(flow)
        deps = sorted(graph.dependencies.get(node_id, set()))
        cached = self._raw_outputs.get(flow.id, {})
        missing = [dep for dep in deps if dep not in cached]
        base_trigger = trigger or {"kind": "manual", "source": "node-rerun"}
        if not reuse_upstream or missing:
            record = await self.run_flow(flow.id, base_trigger)
            record["scope"] = "node"
            record["nodeId"] = node_id
            record["fallback"] = "upstream-rerun"
            record["reusedUpstream"] = []
            record["missingUpstream"] = missing
            return record

        run_id = f"run_{uuid.uuid4().hex[:12]}"
        ctx = RunContext(
            scheme_id=self.scheme_id or "",
            run_id=run_id,
            services=self.services,
            frames=self.frames,
            settings=self.settings,
            param_overrides=self.param_overrides,
            node_results=self.node_results,
            emit=self.publish,
            cached_outputs=cached,
        )
        record = await FlowRunner(ctx).run(flow, trigger=base_trigger, only={node_id})
        self._remember_raw_outputs(flow.id, {**cached, **ctx.raw_outputs})
        for outcome in record["nodes"]:
            self.node_results[outcome["nodeId"]] = outcome
            if self.scheme_id:
                self.storage.save_node_result(self.scheme_id, outcome["nodeId"], run_id, outcome)
        record["scope"] = "node"
        record["nodeId"] = node_id
        record["fallback"] = None
        record["reusedUpstream"] = deps
        record["missingUpstream"] = []
        return record

    def _after_run(self, record: dict[str, Any]) -> None:
        flow_id = record["flowId"]
        stats = self.stats.setdefault(flow_id, _empty_stats(flow_id, record.get("flowName", "")))
        stats["runs"] += 1
        stats[f"count_{record['status']}"] = stats.get(f"count_{record['status']}", 0) + 1
        stats["lastStatus"] = record["status"]
        stats["lastRunAt"] = record["finishedAt"]
        stats["lastDurationMs"] = record["durationMs"]
        self.runs_total += 1
        self.last_run = {
            "runId": record["runId"],
            "flowId": flow_id,
            "flowName": record["flowName"],
            "status": record["status"],
            "finishedAt": record["finishedAt"],
            "durationMs": record["durationMs"],
            "summary": record["summary"],
        }
        trend = self.trends.setdefault(f"duration:{flow_id}", deque(maxlen=TREND_POINTS))
        trend.append(record["durationMs"])
        verdict = {"ok": 1, "ng": 0}.get(record["status"], -1)
        self.trends.setdefault(f"verdict:{flow_id}", deque(maxlen=TREND_POINTS)).append(verdict)
        points = self.trend_points.setdefault(flow_id, deque(maxlen=TREND_POINTS))
        points.append(
            {
                "at": record["finishedAt"],
                "status": record["status"],
                "durationMs": record["durationMs"],
                "ok": record["summary"]["ok"],
                "ng": record["summary"]["ng"],
                "error": record["summary"]["error"],
                "unsupported": record["summary"].get("unsupported", 0),
            }
        )
        if self.scheme_id:
            self.storage.save_run(
                run_id=record["runId"],
                scheme_id=self.scheme_id,
                flow_id=flow_id,
                status=record["status"],
                trigger=record["trigger"],
                started_at=record["startedAt"],
                finished_at=record["finishedAt"],
                summary=record["summary"],
            )
            for node in record["nodes"]:
                self.storage.save_node_result(self.scheme_id, node["nodeId"], record["runId"], node)

    # ------------------------------------------------------------------ 连续运行

    async def start_continuous(
        self, flow_refs: list[str] | None = None, interval_ms: int | None = None
    ) -> dict[str, Any]:
        if self.parsed is None:
            raise RecipeParseError("尚未导入方案")
        if self._continuous_task is not None and not self._continuous_task.done():
            return {"running": True, "flows": self._continuous_flows}
        resolved = [self.resolve_flow(ref) for ref in (flow_refs or [])]
        flows = [flow for flow in resolved if flow is not None]
        if not flows:
            flows = self.triggerable_flows()
        if not flows:
            raise KeyError("没有可连续运行的流程")
        minimum = self.settings.continuous_min_interval_ms
        if interval_ms is not None and interval_ms < minimum:
            raise ValueError(f"连续运行间隔 {interval_ms}ms 小于最小间隔 {minimum}ms")
        self._continuous_flows = [flow.id for flow in flows]
        self._continuous_interval_ms = interval_ms if interval_ms is not None else minimum
        self._continuous_stop = asyncio.Event()
        self._continuous_task = asyncio.create_task(self._continuous_loop(flows, self._continuous_interval_ms))
        self.publish({"type": "continuous.started", "flows": self._continuous_flows})
        return {"running": True, "flows": self._continuous_flows, "intervalMs": self._continuous_interval_ms}

    async def stop_continuous(self) -> dict[str, Any]:
        if self._continuous_task is None:
            return {"running": False, "flows": []}
        self._continuous_stop.set()
        try:
            await asyncio.wait_for(self._continuous_task, timeout=10)
        except (TimeoutError, asyncio.CancelledError):  # pragma: no cover - 强制停止
            self._continuous_task.cancel()
        self._continuous_task = None
        flows = self._continuous_flows
        self._continuous_flows = []
        self.publish({"type": "continuous.stopped", "flows": flows})
        return {"running": False, "flows": flows}

    async def _continuous_loop(self, flows: list[Flow], interval_ms: int) -> None:
        interval = max(0.05, interval_ms / 1000.0)
        while not self._continuous_stop.is_set():
            for flow in flows:
                if self._continuous_stop.is_set():
                    break
                try:
                    await self.run_flow(flow.id, {"kind": "continuous"})
                except Exception:  # pragma: no cover - 单次运行失败不终止连续运行
                    logger.exception("连续运行流程 %s 失败", flow.id)
            try:
                await asyncio.wait_for(self._continuous_stop.wait(), timeout=interval)
            except TimeoutError:
                continue

    # ------------------------------------------------------------------ 队列触发

    def _on_queue_push(self, state: QueueState, payload: Any) -> None:
        if not state.async_trigger or not state.trigger_flow_ids:
            return
        loop = self._loop
        if loop is None:  # pragma: no cover - 未启动
            return
        loop.call_soon_threadsafe(self._mark_planned, list(state.trigger_flow_ids))

    def _mark_planned(self, flow_ids: Iterable[str]) -> None:
        if self._closing:
            return
        self._planned.update(flow_ids)
        if self._drain_task is None or self._drain_task.done():
            self._drain_task = asyncio.create_task(self._drain_planned())

    async def _drain_planned(self) -> None:
        """去抖窗口只用于合并极短间隔的重复信号；窗口结束后仍要检查数据完整性。"""
        try:
            await asyncio.sleep(max(0, self.settings.queue_trigger_debounce_ms) / 1000.0)
            flow_ids = sorted(self._planned)
            self._planned.clear()
            for flow_id in flow_ids:
                try:
                    await self._drain_flow(flow_id)
                except Exception:  # pragma: no cover - 队列触发失败
                    logger.exception("队列触发流程 %s 失败", flow_id)
        finally:
            self._drain_task = None
            if self._planned and not self._closing:
                self._drain_task = asyncio.create_task(self._drain_planned())

    async def _drain_flow(self, flow_id: str) -> None:
        flow = self.resolve_flow(flow_id)
        if flow is None:
            return
        requests = self.queue_requests(flow)
        if not requests:
            await self.run_flow(flow_id, {"kind": "queue"}, queue_requests=[])
            return
        rounds = 0
        while rounds < MAX_QUEUE_DRAIN_ROUNDS:
            missing = self.queues.missing_for(requests)
            if missing:
                if rounds == 0:
                    self.publish(
                        {
                            "type": "queue.incomplete",
                            "flowId": flow_id,
                            "reason": "queue_data_incomplete",
                            "missing": missing,
                        }
                    )
                return
            rounds += 1
            before = self.queues.total_taken()
            record = await self.run_flow(flow_id, {"kind": "queue"}, queue_requests=requests)
            if record.get("incomplete"):
                self.publish(
                    {
                        "type": "queue.incomplete",
                        "flowId": flow_id,
                        "reason": record["incomplete"]["reason"],
                        "missing": record["incomplete"]["missing"],
                    }
                )
                return
            if self.queues.total_taken() == before:
                return

    # ------------------------------------------------------------------ TCP 触发

    async def _on_line(self, text: str) -> None:
        if self.parsed is None:
            return
        events = match_events(text, list(self.parsed.project.communicationReceiveEvents))
        if not events:
            self.publish({"type": "tcp.unmatched", "text": text})
            return
        event_ids = {event.id for event in events}
        triggers = [
            trigger
            for trigger in self.parsed.project.communicationTriggers
            if trigger.eventId in event_ids and trigger.command == "run-flow"
        ]
        triggers.sort(key=lambda item: item.priority)
        for trigger in triggers:
            targets = [trigger.targetId] if trigger.targetId else [flow.id for flow in self.triggerable_flows()]
            for target in targets:
                asyncio.create_task(self._run_triggered(target, trigger.id, text))

    async def _run_triggered(self, flow_ref: str, trigger_id: str, text: str) -> None:
        try:
            await self.run_flow(flow_ref, {"kind": "tcp", "triggerId": trigger_id, "text": text})
        except Exception:  # pragma: no cover - 触发失败
            logger.exception("TCP 触发流程 %s 失败", flow_ref)

    # ------------------------------------------------------------------ 统计与状态

    def stats_snapshot(self) -> dict[str, Any]:
        return {
            "flows": {flow_id: dict(value) for flow_id, value in self.stats.items()},
            "runsTotal": self.runs_total,
            "frames": self.frames.stats(),
            "lastRun": self.last_run,
        }

    def _reset_stat_globals(self) -> dict[str, Any]:
        """把配方声明的统计类全局变量恢复到配方初始值（未声明的取 0）。"""
        declared: dict[str, Any] = {}
        if self.parsed is not None:
            for item in self.parsed.project.globalVariables:
                declared[item.name] = _coerce_global(item.type, item.initialValue)
        values = {name: declared.get(name, 0) for name in STAT_GLOBALS}
        with self.globals_lock:
            for name, value in values.items():
                self.globals[name] = value
        if self.scheme_id:
            for name, value in values.items():
                self.storage.set_global(self.scheme_id, name, value)
        return values

    def reset_stats(self) -> dict[str, Any]:
        self._init_stats()
        self.runs_total = 0
        self.last_run = None
        reset_globals = self._reset_stat_globals()
        self.publish({"type": "stats.reset", "globals": reset_globals})
        return self.stats_snapshot()

    def state(self) -> dict[str, Any]:
        nodes: dict[str, Any] = {}
        if self.parsed is not None:
            for flow in self.parsed.project.flows:
                for node in flow.nodes:
                    result = self.node_results.get(node.id)
                    nodes[node.id] = _node_state(node, flow, result, self.frames)
        queues = {item["id"]: item for item in self.queues.snapshot()}
        with self.globals_lock:
            globals_snapshot = dict(self.globals)
        return {
            "live": {
                "scheme": {
                    "id": self.scheme_id,
                    "name": self.scheme_name,
                    "epoch": self.scheme_epoch,
                    "flows": len(self.parsed.project.flows) if self.parsed else 0,
                    "nodes": sum(len(f.nodes) for f in self.parsed.project.flows) if self.parsed else 0,
                },
                "nodes": nodes,
                "queues": queues,
                "globals": globals_snapshot,
                "stats": self.stats_snapshot(),
                "trends": {key: list(value) for key, value in self.trends.items()},
                "trendPoints": {key: list(value) for key, value in self.trend_points.items()},
                "communication": self.tcp.status(),
                "continuous": {
                    "running": self._continuous_task is not None and not self._continuous_task.done(),
                    "flows": list(self._continuous_flows),
                },
            }
        }

    def node_result(self, node_id: str) -> dict[str, Any]:
        """节点最近一次结果；与 ``/state`` 用同一套帧过期过滤，绝不返回已淘汰帧的旧 URL。"""
        self._require_node(node_id)
        result = self.node_results.get(node_id)
        if result is None:
            raise KeyError(f"节点尚无运行结果：{node_id}")
        return _expire_missing_frames(result, self.frames)

    # ------------------------------------------------------------------ WS 事件

    @property
    def continuous_running(self) -> bool:
        return self._continuous_task is not None and not self._continuous_task.done()

    @property
    def continuous_flows(self) -> list[str]:
        return list(self._continuous_flows)

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def publish(self, event: dict[str, Any]) -> None:
        with self._state_lock:
            self._pending.append(event)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is loop:
            self._schedule_flush()
        else:
            loop.call_soon_threadsafe(self._schedule_flush)

    def _schedule_flush(self) -> None:
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.create_task(self._flush_events())

    async def _flush_events(self) -> None:
        await asyncio.sleep(0.02)
        with self._state_lock:
            events = self._pending[:]
            self._pending.clear()
        if not events or not self._subscribers:
            return
        message: dict[str, Any] = {
            "type": "batch",
            "at": time.time(),
            "events": [_trim_event(e) for e in events],
        }
        payload = json.dumps(message, ensure_ascii=False, default=str)
        if len(payload.encode("utf-8")) > MAX_WS_MESSAGE_BYTES:
            message["events"] = [_minimal_event(e) for e in events]
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:  # pragma: no cover
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:  # pragma: no cover
                pass

    def next_seq(self) -> int:
        """发送时取号：每个客户端收到的消息 seq 严格单调递增（hello < snapshot < batch）。"""
        with self._state_lock:
            self._seq += 1
            return self._seq

    # ------------------------------------------------------------------ 内部工具

    def _require_node(self, node_id: str) -> Any:
        if self.parsed is None:
            raise RecipeParseError("尚未导入方案")
        for flow in self.parsed.project.flows:
            for node in flow.nodes:
                if node.id == node_id:
                    return node
        raise KeyError(f"节点不存在：{node_id}")

    def flow_id_of_node(self, node_id: str) -> str:
        """返回节点所属流程 id（在线改参后重跑用）。"""
        if self.parsed is None:
            raise RecipeParseError("尚未导入方案")
        for flow in self.parsed.project.flows:
            for node in flow.nodes:
                if node.id == node_id:
                    return flow.id
        raise KeyError(f"节点不存在：{node_id}")


_STATUS_PRIORITY = {"error": 4, "incomplete": 3, "partial": 2, "ng": 1, "ok": 0}


def _contains_array(value: Any) -> bool:
    import numpy as np

    if isinstance(value, np.ndarray):
        return True
    if isinstance(value, dict):
        return any(_contains_array(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_array(item) for item in value)
    return False


def aggregate_runs(records: list[dict[str, Any]]) -> dict[str, Any]:
    """把多条运行记录聚合成一次批量运行结果。"""
    summary = {"total": 0, "ok": 0, "ng": 0, "error": 0, "skipped": 0, "empty": 0, "unsupported": 0}
    status = "ok"
    for record in records:
        for key in summary:
            summary[key] += int(record.get("summary", {}).get(key, 0))
        current = str(record.get("status", "ok"))
        if _STATUS_PRIORITY.get(current, 0) > _STATUS_PRIORITY.get(status, 0):
            status = current
    return {"status": status, "summary": summary}


def _reject_error_diagnostics(parsed: ParsedRecipe) -> None:
    """引用完整性存在 error 级诊断时拒绝导入，避免把坏配方放进运行时。"""
    errors = [item for item in parsed.diagnostics if item.severity == "error"]
    if errors:
        raise RecipeParseError("配方引用校验未通过", errors)


def _definition_for(node: Any) -> Any:
    from ..operators.base import get_operator

    return get_operator(node.operator.id)


def _coerce_global(kind: str, value: Any) -> Any:
    text = "" if value is None else str(value)
    lowered = (kind or "").lower()
    try:
        if lowered in ("int", "integer", "long"):
            return int(text or 0)
        if lowered in ("float", "double", "number"):
            return float(text or 0)
        if lowered in ("bool", "boolean"):
            return text.strip().lower() in ("true", "1", "yes", "on")
    except ValueError:
        return text
    return text


def _empty_stats(flow_id: str, flow_name: str) -> dict[str, Any]:
    return {
        "flowId": flow_id,
        "flowName": flow_name,
        "runs": 0,
        "count_ok": 0,
        "count_ng": 0,
        "count_error": 0,
        "count_partial": 0,
        "count_incomplete": 0,
        "lastStatus": None,
        "lastRunAt": None,
        "lastDurationMs": None,
    }


def _expire_missing_frames(value: Any, frames: FrameStore) -> Any:
    """帧缓存里已经没有的图像引用不再给出 URL，避免前端去请求必然 404 的地址。"""
    if isinstance(value, dict):
        image_id = value.get("imageId")
        if value.get("kind") == "image" and isinstance(image_id, str) and frames.get(image_id) is None:
            expired = dict(value)
            expired["imageUrl"] = None
            expired["expired"] = True
            return expired
        return {key: _expire_missing_frames(item, frames) for key, item in value.items()}
    if isinstance(value, list):
        return [_expire_missing_frames(item, frames) for item in value]
    return value


def _node_state(node: Any, flow: Flow, result: dict[str, Any] | None, frames: FrameStore) -> dict[str, Any]:
    error = result.get("error") if result else None
    meta = {
        "nodeId": node.id,
        "flowId": flow.id,
        "flowName": flow.name,
        "opId": node.operator.id,
        "displayName": node_display_name(node),
        "status": result["status"] if result else "idle",
        "okNg": result.get("okNg") if result else None,
        "durationMs": result.get("durationMs") if result else None,
        "updatedAt": result.get("finishedAt") if result else None,
        "warnings": result.get("warnings", []) if result else [],
        "error": error,
        "errorCode": error.get("code") if isinstance(error, dict) else None,
        "runId": result.get("runId") if result else None,
    }
    return {
        "meta": meta,
        "inputs": _expire_missing_frames(result.get("inputs", {}), frames) if result else {},
        "outputs": _expire_missing_frames(result.get("outputs", {}), frames) if result else {},
        "intermediates": _expire_missing_frames(result.get("intermediates", {}), frames) if result else {},
    }


def _trim_event(event: dict[str, Any]) -> dict[str, Any]:
    node = event.get("node")
    if not isinstance(node, dict):
        return event
    trimmed = dict(event)
    trimmed["node"] = {key: value for key, value in node.items() if key != "params"}
    return trimmed


def _minimal_event(event: dict[str, Any]) -> dict[str, Any]:
    node = event.get("node")
    if not isinstance(node, dict):
        # epoch 必须保留：方案切换后前端靠它丢弃旧代次的帧 URL。
        keep = ("type", "runId", "flowId", "status", "text", "epoch")
        return {key: value for key, value in event.items() if key in keep}
    return {
        "type": event.get("type"),
        "runId": event.get("runId"),
        "flowId": event.get("flowId"),
        "node": {
            "nodeId": node.get("nodeId"),
            "opId": node.get("opId"),
            "displayName": node.get("displayName"),
            "status": node.get("status"),
            "okNg": node.get("okNg"),
            "durationMs": node.get("durationMs"),
            "error": node.get("error"),
        },
    }
