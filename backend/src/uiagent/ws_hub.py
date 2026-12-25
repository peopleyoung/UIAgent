"""Bounded per-client WebSocket outbound queue with coalescing and 1013 backpressure."""

from __future__ import annotations

import asyncio
import json
from collections import deque
from typing import Any

MAX_OUTBOUND_MESSAGES = 256
MAX_OUTBOUND_BYTES = 4 * 1024 * 1024  # 4 MiB


def event_byte_size(event: dict[str, Any]) -> int:
    return len(json.dumps(event, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _coalesce_key(event: dict[str, Any]) -> tuple[str, ...] | None:
    ev_type = str(event.get("type") or "")
    if ev_type == "statistics.updated":
        return ("statistics.updated",)
    if ev_type == "queue.updated":
        return ("queue.updated", str(event.get("queueUuid") or ""), str(event.get("flowId") or ""))
    return None


class WSClientQueue:
    """Per-client bounded outbound queue enforcing 256-message and 4 MiB limits."""

    def __init__(
        self,
        *,
        max_messages: int = MAX_OUTBOUND_MESSAGES,
        max_bytes: int = MAX_OUTBOUND_BYTES,
    ) -> None:
        self.max_messages = max_messages
        self.max_bytes = max_bytes
        self._items: deque[tuple[dict[str, Any], int]] = deque()
        self._total_bytes = 0
        self._not_empty = asyncio.Event()
        self.overflowed = False
        self.overflow_gap: dict[str, Any] | None = None

    @property
    def size(self) -> int:
        return len(self._items)

    @property
    def total_bytes(self) -> int:
        return self._total_bytes

    def _try_coalesce(self, event: dict[str, Any], byte_size: int) -> bool:
        key = _coalesce_key(event)
        if key is None:
            return False
        for idx, (existing, existing_size) in enumerate(self._items):
            if _coalesce_key(existing) == key:
                new_total = self._total_bytes - existing_size + byte_size
                if new_total <= self.max_bytes:
                    self._items[idx] = (event, byte_size)
                    self._total_bytes = new_total
                    self._not_empty.set()
                    return True
                return False
        return False

    def enqueue(self, event: dict[str, Any], byte_size: int | None = None) -> bool:
        """Non-blocking enqueue. Returns False if slow-consumer overflow occurred."""
        if self.overflowed:
            return False
        size = byte_size if byte_size is not None else event_byte_size(event)
        would_exceed_msgs = len(self._items) >= self.max_messages
        would_exceed_bytes = self._total_bytes + size > self.max_bytes
        if would_exceed_msgs or would_exceed_bytes:
            if self._try_coalesce(event, size):
                return True
            reason = "slow_consumer_queue_bytes" if would_exceed_bytes else "slow_consumer_queue_messages"
            from_seq = int(self._items[0][0].get("seq", event.get("seq", 0))) if self._items else int(event.get("seq", 0))
            to_seq = int(event.get("seq", from_seq))
            dropped_count = len(self._items) + 1
            self._items.clear()
            self._total_bytes = 0
            self.overflowed = True
            self.overflow_gap = {
                "type": "stream.gap",
                "fromSeq": from_seq,
                "toSeq": to_seq,
                "droppedCount": dropped_count,
                "reason": reason,
            }
            self._not_empty.set()
            return False
        self._items.append((event, size))
        self._total_bytes += size
        self._not_empty.set()
        return True

    async def get(self, timeout: float | None = None) -> dict[str, Any] | None:
        """Wait for next event or overflow signal. Returns None if overflowed."""
        while not self._items and not self.overflowed:
            self._not_empty.clear()
            if timeout is None:
                await self._not_empty.wait()
            else:
                await asyncio.wait_for(self._not_empty.wait(), timeout)
        if self.overflowed:
            return None
        event, size = self._items.popleft()
        self._total_bytes = max(0, self._total_bytes - size)
        if not self._items and not self.overflowed:
            self._not_empty.clear()
        return event
