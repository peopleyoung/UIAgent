from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from uuid import uuid4

from ..values import ImageValue, PortPayload


class QueueFullError(RuntimeError):
    code = "QUEUE_FULL"

    def __init__(self, queue_id: str) -> None:
        super().__init__(f"queue {queue_id} is full")
        self.queue_id = queue_id


@dataclass(frozen=True, slots=True)
class QueueRow:
    value: PortPayload
    batch_id: str | None = None
    image: ImageValue | None = None
    created: float = 0.0
    row_id: str = ""
    queue_uuid: str = ""
    stats_epoch: int = 0
    source_client_id: str | None = None


@dataclass(frozen=True, slots=True)
class AggregateBatch:
    batch_id: str
    rows: tuple[QueueRow, ...]
    queue_ids: tuple[str, ...]
    stats_epoch: int
    reserved_at: float


class DataQueue:
    def __init__(self, queue_id: str, cache_rows: int = 256, image_rows: int = 10, queue_uuid: str | None = None) -> None:
        if cache_rows <= 0 or image_rows < 0:
            raise ValueError("queue capacities must be positive")
        self.queue_id = queue_id
        self.source_id = queue_id
        self.queue_uuid = queue_uuid or queue_id
        self.cache_rows = cache_rows
        self.image_rows = image_rows
        self._rows: deque[QueueRow] = deque()
        self._images: deque[QueueRow] = deque()
        self._condition = asyncio.Condition()

    async def put(
        self,
        value: PortPayload,
        batch_id: str | None = None,
        image: ImageValue | None = None,
        stats_epoch: int = 0,
        source_client_id: str | None = None,
    ) -> QueueRow:
        row = QueueRow(value, batch_id, image, monotonic(), str(uuid4()), self.queue_uuid, stats_epoch, source_client_id)
        async with self._condition:
            if len(self._rows) >= self.cache_rows:
                raise QueueFullError(self.queue_id)
            self._rows.append(row)
            if image is not None:
                self._images.append(row)
                while len(self._images) > self.image_rows:
                    self._images.popleft()
            self._condition.notify_all()
        return row

    async def get(self, timeout: float | None = None) -> QueueRow:
        async def wait() -> QueueRow:
            async with self._condition:
                while not self._rows:
                    await self._condition.wait()
                return self._rows.popleft()
        if timeout is None:
            return await wait()
        return await asyncio.wait_for(wait(), timeout)

    async def peek(self) -> QueueRow | None:
        async with self._condition:
            return self._rows[0] if self._rows else None

    async def prepend(self, row: QueueRow) -> None:
        async with self._condition:
            if len(self._rows) >= self.cache_rows:
                raise QueueFullError(self.queue_id)
            self._rows.appendleft(row)
            self._condition.notify_all()

    def depth(self) -> int:
        return len(self._rows)

    def snapshot(self) -> list[QueueRow]:
        return list(self._rows)

    def clear(self) -> int:
        count = len(self._rows)
        self._rows.clear()
        self._images.clear()
        return count


class QueueCoordinator:
    """A single-lock FIFO reservation coordinator.

    Reservation and completion are separate so a failed aggregate can restore
    the exact three head rows before being isolated from automatic retries.
    """

    def __init__(self, queues: dict[str, DataQueue], required: tuple[str, ...], stats_epoch: int = 0) -> None:
        self.queues = queues
        self.required = required
        self.stats_epoch = stats_epoch
        self.failed_batches: set[str] = set()
        self._failed: dict[str, AggregateBatch] = {}
        self.consumed_batch_ids: set[str] = set()
        self.consumed_batches = 0
        self._reserved: dict[str, AggregateBatch] = {}
        self._lock = asyncio.Lock()

    async def add(self, queue_id: str, value: PortPayload, batch_id: str, image: ImageValue | None = None) -> bool:
        await self.queues[queue_id].put(value, batch_id, image, self.stats_epoch)
        batch = await self.reserve_ready()
        if batch is None:
            return False
        await self.complete(batch)
        return True

    async def reserve_ready(self) -> AggregateBatch | None:
        async with self._lock:
            if not all(self.queues[key].depth() for key in self.required):
                return None
            rows = tuple([await self.queues[key].get() for key in self.required])
            candidate_ids = [row.batch_id for row in rows if row.batch_id]
            if candidate_ids and len(set(candidate_ids)) == 1:
                batch_id = candidate_ids[0]
            else:
                fingerprint = "\x1f".join(row.row_id for row in rows)
                batch_id = "aggregate:" + sha256(fingerprint.encode("utf-8")).hexdigest()
            if batch_id in self.failed_batches or batch_id in self.consumed_batch_ids:
                for key, row in reversed(tuple(zip(self.required, rows, strict=True))):
                    await self.queues[key].prepend(row)
                return None
            batch = AggregateBatch(batch_id, rows, self.required, self.stats_epoch, monotonic())
            self._reserved[batch.batch_id] = batch
            return batch

    async def complete(self, batch: AggregateBatch) -> bool:
        async with self._lock:
            if batch.batch_id not in self._reserved or batch.stats_epoch != self.stats_epoch:
                return False
            self._reserved.pop(batch.batch_id, None)
            if batch.batch_id in self.consumed_batch_ids:
                return False
            self.consumed_batch_ids.add(batch.batch_id)
            self.consumed_batches += 1
            self._failed.pop(batch.batch_id, None)
            self.failed_batches.discard(batch.batch_id)
            return True

    async def complete_with(self, batch: AggregateBatch, commit: Callable[[], Awaitable[bool]]) -> bool:
        async with self._lock:
            if self._reserved.get(batch.batch_id) != batch or batch.stats_epoch != self.stats_epoch:
                return False
            if batch.batch_id in self.consumed_batch_ids or not await commit():
                return False
            self._reserved.pop(batch.batch_id, None)
            self.consumed_batch_ids.add(batch.batch_id)
            self.consumed_batches += 1
            self._failed.pop(batch.batch_id, None)
            self.failed_batches.discard(batch.batch_id)
            return True

    async def fail(self, batch: AggregateBatch) -> None:
        async with self._lock:
            reserved = self._reserved.pop(batch.batch_id, None)
            if reserved is None:
                return
            self._failed[batch.batch_id] = reserved
            self.failed_batches.add(batch.batch_id)

    def fail_batch(self, batch_id: str) -> None:
        self.failed_batches.add(batch_id)

    async def retry(self, batch_id: str) -> AggregateBatch | None:
        async with self._lock:
            batch = self._failed.pop(batch_id, None)
            if batch is None:
                return None
            self.failed_batches.discard(batch_id)
            self._reserved[batch.batch_id] = batch
            return batch

    async def clear(self, stats_epoch: int) -> int:
        async with self._lock:
            self.stats_epoch = stats_epoch
            self._reserved.clear()
            self.failed_batches.clear()
            self._failed.clear()
            self.consumed_batch_ids.clear()
            total = sum(queue.clear() for queue in self.queues.values())
            return total
