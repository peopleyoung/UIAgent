"""真实 asyncio TCP 服务端：行协议（\\n 结尾，兼容 \\r\\n），带连接数、空闲超时与行长上限。

发送侧不再"每条消息直接往 socket 里塞"：每个连接有一个有界发送缓冲，由一个后台
``_drain_task`` 统一写出。写入前先看 ``writer.is_closing()``，写失败或缓冲/传输层
堆积超限的连接会被立刻摘掉并关闭，慢消费者不会让连接无限堆积，也不会把内存撑爆。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

LineHandler = Callable[[str], Awaitable[None] | None]

DEFAULT_OUTBOX_MAX_ITEMS = 256
DEFAULT_MAX_WRITE_BUFFER_BYTES = 1 * 1024 * 1024


class _Connection:
    """一条客户端连接：写出缓冲与对端信息。"""

    __slots__ = ("writer", "peer", "outbox", "key")

    def __init__(self, writer: asyncio.StreamWriter, peer: Any) -> None:
        self.writer = writer
        self.peer = peer
        self.key = id(writer)
        self.outbox: deque[bytes] = deque()


class TcpServer:
    def __init__(
        self,
        host: str,
        port: int,
        *,
        max_connections: int = 16,
        idle_timeout_s: int = 300,
        max_line_bytes: int = 65536,
        ring_size: int = 200,
        on_line: LineHandler | None = None,
        outbox_max_items: int = DEFAULT_OUTBOX_MAX_ITEMS,
        max_write_buffer_bytes: int = DEFAULT_MAX_WRITE_BUFFER_BYTES,
    ) -> None:
        self.host = host
        self.port = port
        self.max_connections = max_connections
        self.idle_timeout_s = idle_timeout_s
        self.max_line_bytes = max_line_bytes
        self.on_line = on_line
        self.outbox_max_items = max(1, int(outbox_max_items))
        self.max_write_buffer_bytes = max(1, int(max_write_buffer_bytes))
        self._server: asyncio.AbstractServer | None = None
        self._bound_port = 0
        self._connections: dict[int, _Connection] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._drain_task: asyncio.Task | None = None
        self._rx: deque[dict[str, Any]] = deque(maxlen=ring_size)
        self._tx: deque[dict[str, Any]] = deque(maxlen=ring_size)
        self._last_received: str | None = None
        self._started_at: float | None = None
        self._rejected = 0
        self._errors = 0
        self._dropped = 0
        self._bind_error: str | None = None

    # ------------------------------------------------------------------ 生命周期

    async def start(self) -> None:
        if self._server is not None:
            return
        self._loop = asyncio.get_running_loop()
        try:
            self._server = await asyncio.start_server(
                self._handle, self.host, self.port, limit=self.max_line_bytes + 4096
            )
        except OSError as exc:
            self._bind_error = str(exc)
            raise
        self._bind_error = None
        sockets = self._server.sockets or ()
        if sockets:
            self._bound_port = int(sockets[0].getsockname()[1])
        self._started_at = time.time()
        self._wake = asyncio.Event()
        self._drain_task = asyncio.create_task(self._drain_loop())
        logger.info("TCP 服务端已启动 %s:%s", self.host, self.bound_port)

    @property
    def bound_port(self) -> int:
        """实际监听端口（配置为 0 时由内核分配）。"""
        return self._bound_port or self.port

    @property
    def bind_error(self) -> str | None:
        """最近一次绑定失败的原因；绑定成功后清空。"""
        return self._bind_error

    def set_bind_error(self, message: str | None) -> None:
        self._bind_error = message

    async def stop(self) -> None:
        drain = self._drain_task
        self._drain_task = None
        if drain is not None:
            drain.cancel()
            await asyncio.gather(drain, return_exceptions=True)
        self._wake = None
        for connection in list(self._connections.values()):
            self._discard(connection)
        self._connections.clear()
        if self._server is None:
            return
        self._server.close()
        await self._server.wait_closed()
        self._server = None
        self._started_at = None

    @property
    def running(self) -> bool:
        return self._server is not None

    def connection_count(self) -> int:
        return len(self._connections)

    # ------------------------------------------------------------------ 连接处理

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        if len(self._connections) >= self.max_connections:
            self._rejected += 1
            writer.close()
            return
        connection = _Connection(writer, peer)
        self._connections[connection.key] = connection
        try:
            while True:
                try:
                    raw = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=self.idle_timeout_s)
                except asyncio.IncompleteReadError:
                    break
                except TimeoutError:
                    logger.info("TCP 连接空闲超时：%s", peer)
                    break
                except asyncio.LimitOverrunError:
                    self._errors += 1
                    logger.warning("TCP 行长度超过上限，断开连接：%s", peer)
                    break
                except (ConnectionError, OSError):  # pragma: no cover - 对端直接断开
                    break
                if len(raw) > self.max_line_bytes:
                    self._errors += 1
                    logger.warning("TCP 行长度 %s 超过上限 %s，断开连接：%s", len(raw), self.max_line_bytes, peer)
                    break
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                await self._dispatch(text, source="socket", peer=peer)
        finally:
            self._discard(connection)

    def _discard(self, connection: _Connection) -> None:
        """把连接从发送表里摘掉并关闭；重复调用无副作用。"""
        self._connections.pop(connection.key, None)
        connection.outbox.clear()
        try:
            connection.writer.close()
        except Exception:  # pragma: no cover - 关闭异常
            pass

    async def _dispatch(self, text: str, *, source: str, peer: Any = None) -> None:
        self._last_received = text
        self._rx.append({"at": time.time(), "text": text, "source": source, "peer": str(peer) if peer else None})
        if self.on_line is None:
            return
        try:
            result = self.on_line(text)
            if asyncio.iscoroutine(result):
                await result
        except Exception:  # pragma: no cover - 处理器异常不应断开连接
            self._errors += 1
            logger.exception("TCP 行处理失败：%r", text[:120])

    async def simulate_receive(self, text: str) -> None:
        """把一段文本当作收到的行注入处理链（用于联调与自测）。"""
        await self._dispatch(text, source="simulated")

    # ------------------------------------------------------------------ 发送

    def broadcast(self, payload: bytes | str) -> int:
        """把一条消息排进所有在线连接的发送缓冲，返回排入的连接数。

        可以在任意线程调用；真正的写出由事件循环里的 ``_drain_task`` 完成。
        """
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        connections = list(self._connections.values())
        loop = self._loop
        if loop is None or loop.is_closed() or not connections:
            self._tx.append({"at": time.time(), "bytes": len(data), "recipients": 0, "text": _preview(data)})
            return 0
        for connection in connections:
            try:
                loop.call_soon_threadsafe(self._enqueue, connection, data)
            except RuntimeError:  # pragma: no cover - 事件循环已关闭
                self._dropped += 1
        self._tx.append({"at": time.time(), "bytes": len(data), "recipients": len(connections), "text": _preview(data)})
        return len(connections)

    def _enqueue(self, connection: _Connection, data: bytes) -> None:
        if connection.key not in self._connections:
            return
        if connection.writer.is_closing():
            self._discard(connection)
            return
        if len(connection.outbox) >= self.outbox_max_items:
            self._dropped += 1
            logger.warning("TCP 连接发送缓冲已满，关闭慢消费者：%s", connection.peer)
            self._discard(connection)
            return
        connection.outbox.append(data)
        if self._wake is not None:
            self._wake.set()

    async def _drain_loop(self) -> None:
        while True:
            wake = self._wake
            if wake is None:
                return
            await wake.wait()
            wake.clear()
            for connection in list(self._connections.values()):
                self._flush(connection)

    def _flush(self, connection: _Connection) -> None:
        while connection.outbox:
            writer = connection.writer
            if writer.is_closing():
                self._discard(connection)
                return
            transport = writer.transport
            if transport is not None and transport.get_write_buffer_size() > self.max_write_buffer_bytes:
                self._dropped += 1
                logger.warning("TCP 连接传输层堆积超限，关闭慢消费者：%s", connection.peer)
                self._discard(connection)
                return
            data = connection.outbox.popleft()
            try:
                writer.write(data)
            except Exception:  # pragma: no cover - 连接已关闭
                self._errors += 1
                logger.warning("TCP 写入失败，移除连接：%s", connection.peer)
                self._discard(connection)
                return

    def last_received(self) -> str | None:
        return self._last_received

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "host": self.host,
            "port": self.bound_port,
            "bindError": self._bind_error,
            "connections": len(self._connections),
            "maxConnections": self.max_connections,
            "rejected": self._rejected,
            "dropped": self._dropped,
            "errors": self._errors,
            "startedAt": self._started_at,
            "lastReceived": self._last_received,
            "rx": list(self._rx)[-20:],
            "tx": list(self._tx)[-20:],
        }


def _preview(data: bytes) -> str:
    text = data.decode("utf-8", errors="replace")
    return text if len(text) <= 200 else text[:197] + "..."
