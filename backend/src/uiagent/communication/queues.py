"""跨流程数据队列：按配方声明的缓存行数做环形缓冲，支持带超时的取行、整轮预留与入队回调。

整轮预留（``try_reserve``）是"汇总流程不撕裂"的底层保证：一次运行在取锁期间一次性
从所有关联队列各原子取出所需行数，任何一个队列行数不足就整体放弃且不消耗任何行；
运行结束时 ``release`` 把没被消费的预留行原样放回队列头部，``taken`` 只统计真正被
``take`` 取走的行。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..recipe.models import DataQueue


@dataclass
class QueueState:
    id: str
    name: str
    cache_rows: int
    async_trigger: bool
    trigger_flow_ids: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    rows: deque = field(default_factory=deque)
    pushed: int = 0
    taken: int = 0
    dropped: int = 0


class DataQueueManager:
    """线程安全的数据队列管理器；``on_push`` 在入队后同步回调（需自行保证线程安全）。"""

    def __init__(self, on_push: Callable[[QueueState, Any], None] | None = None) -> None:
        self._queues: dict[str, QueueState] = {}
        self._by_ref: dict[str, str] = {}
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._on_push = on_push
        self._reservations: dict[str, dict[tuple[str, str], list[Any]]] = {}

    def configure(self, queues: list[DataQueue]) -> None:
        with self._lock:
            self._queues.clear()
            self._by_ref.clear()
            self._reservations.clear()
            for queue in queues:
                state = QueueState(
                    id=queue.id,
                    name=queue.name or queue.id,
                    cache_rows=max(1, int(queue.cacheRows or 256)),
                    async_trigger=bool(queue.asyncTrigger),
                    trigger_flow_ids=list(queue.triggerFlowIds),
                    columns=[c.name for c in queue.columns],
                )
                state.rows = deque(maxlen=state.cache_rows)
                self._queues[state.id] = state
                self._by_ref[state.id] = state.id
                self._by_ref[state.name] = state.id

    def clear(self) -> None:
        with self._lock:
            for state in self._queues.values():
                state.rows.clear()
                state.pushed = state.taken = state.dropped = 0
            self._reservations.clear()
            self._cond.notify_all()

    def _resolve(self, queue_ref: str) -> QueueState | None:
        key = self._by_ref.get(queue_ref)
        return self._queues.get(key) if key else None

    def push(self, queue_ref: str, payload: Any) -> dict[str, Any]:
        with self._lock:
            state = self._resolve(queue_ref)
            if state is None:
                raise KeyError(f"数据队列不存在：{queue_ref}")
            if len(state.rows) == state.rows.maxlen:
                state.dropped += 1
            state.rows.append(payload)
            state.pushed += 1
            depth = len(state.rows)
            info = {
                "queueId": state.id,
                "queueName": state.name,
                "depth": depth,
                "asyncTrigger": state.async_trigger,
            }
            self._cond.notify_all()
        if self._on_push is not None:
            self._on_push(state, payload)
        return info

    def info(self, queue_ref: str) -> dict[str, Any]:
        with self._lock:
            state = self._resolve(queue_ref)
            if state is None:
                raise KeyError(f"数据队列不存在：{queue_ref}")
            return {
                "queueId": state.id,
                "queueName": state.name,
                "depth": len(state.rows),
                "asyncTrigger": state.async_trigger,
            }

    def take(
        self,
        queue_ref: str,
        rows: int,
        timeout_ms: int,
        *,
        run_id: str | None = None,
        node_id: str | None = None,
    ) -> tuple[list[Any], bool]:
        """取行。带 ``run_id``/``node_id`` 时优先消费该运行预留的行，预留耗尽才回落到实时队列。

        等待条件与 ``rows`` 一致：行数不足时最多等到 ``timeout_ms``，超时后有多少取多少，
        队列完全没有数据才返回 ``([], False)``。取走的行数永远等于 ``taken`` 的增量。
        """
        count = max(1, int(rows))
        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
        with self._lock:
            state = self._resolve(queue_ref)
            if state is None:
                raise KeyError(f"数据队列不存在：{queue_ref}")
            if run_id and node_id:
                bucket = self._reservations.get(run_id, {}).get((state.id, node_id))
                if bucket:
                    taken = bucket[:count]
                    del bucket[:count]
                    state.taken += len(taken)
                    if not bucket:
                        self._reservations[run_id].pop((state.id, node_id), None)
                        if not self._reservations[run_id]:
                            self._reservations.pop(run_id, None)
                    return taken, True
            while len(state.rows) < count:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
            if not state.rows:
                return [], False
            taken = []
            for _ in range(min(count, len(state.rows))):
                taken.append(state.rows.popleft())
                state.taken += 1
            return taken, True

    # ------------------------------------------------------------------ 整轮预留

    def missing_for(self, requests: list[tuple[str, str, int]]) -> list[str]:
        """只读预检：按 ``(队列引用, 节点 id, 行数)`` 返回行数不足的队列 id，不消耗任何行。"""
        with self._lock:
            need: dict[str, int] = {}
            for queue_ref, _node_id, count in requests:
                state = self._resolve(queue_ref)
                if state is None:
                    raise KeyError(f"数据队列不存在：{queue_ref}")
                need[state.id] = need.get(state.id, 0) + max(1, int(count))
            return sorted(queue_id for queue_id, amount in need.items() if len(self._queues[queue_id].rows) < amount)

    def try_reserve(self, run_id: str, requests: list[tuple[str, str, int]]) -> tuple[bool, list[str]]:
        """一次性为 ``run_id`` 预留 ``(队列引用, 节点 id, 行数)``。

        全部队列行数都够才预留成功；否则不消耗任何行并返回缺失的队列 id 列表。
        """
        with self._lock:
            need: dict[str, int] = {}
            resolved: list[tuple[QueueState, str, int]] = []
            for queue_ref, node_id, count in requests:
                state = self._resolve(queue_ref)
                if state is None:
                    raise KeyError(f"数据队列不存在：{queue_ref}")
                amount = max(1, int(count))
                need[state.id] = need.get(state.id, 0) + amount
                resolved.append((state, node_id, amount))
            missing = sorted(queue_id for queue_id, amount in need.items() if len(self._queues[queue_id].rows) < amount)
            if missing:
                return False, missing
            bucket: dict[tuple[str, str], list[Any]] = {}
            for state, node_id, amount in resolved:
                rows = [state.rows.popleft() for _ in range(amount)]
                bucket.setdefault((state.id, node_id), []).extend(rows)
            self._reservations[run_id] = bucket
            return True, []

    def remaining_reserved(self, run_id: str) -> dict[str, int]:
        with self._lock:
            bucket = self._reservations.get(run_id) or {}
            out: dict[str, int] = {}
            for (queue_id, _node_id), rows in bucket.items():
                out[queue_id] = out.get(queue_id, 0) + len(rows)
            return out

    def release(self, run_id: str) -> int:
        """归还 ``run_id`` 未被消费的预留行（放回队列头部以保持先后顺序）。"""
        with self._lock:
            bucket = self._reservations.pop(run_id, None)
            if not bucket:
                return 0
            restored = 0
            for (queue_id, _node_id), rows in bucket.items():
                state = self._queues.get(queue_id)
                if state is None:
                    continue
                for row in reversed(rows):
                    if len(state.rows) >= (state.rows.maxlen or 0):
                        state.dropped += 1
                        continue
                    state.rows.appendleft(row)
                    restored += 1
            self._cond.notify_all()
            return restored

    def total_taken(self) -> int:
        with self._lock:
            return sum(state.taken for state in self._queues.values())

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            reserved: dict[str, int] = {}
            for bucket in self._reservations.values():
                for (queue_id, _node_id), rows in bucket.items():
                    reserved[queue_id] = reserved.get(queue_id, 0) + len(rows)
            return [
                {
                    "id": state.id,
                    "name": state.name,
                    "depth": len(state.rows),
                    "cacheRows": state.cache_rows,
                    "asyncTrigger": state.async_trigger,
                    "triggerFlowIds": list(state.trigger_flow_ids),
                    "columns": list(state.columns),
                    "pushed": state.pushed,
                    "taken": state.taken,
                    "dropped": state.dropped,
                    "reserved": reserved.get(state.id, 0),
                    "lastRow": state.rows[-1] if state.rows else None,
                }
                for state in self._queues.values()
            ]

    def depth(self, queue_ref: str) -> int:
        with self._lock:
            state = self._resolve(queue_ref)
            return len(state.rows) if state else 0
