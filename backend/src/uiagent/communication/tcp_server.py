from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

MAX_LINE = 64 * 1024
MAX_CLIENTS = 8
MAX_SEND_BUFFER = 256 * 1024
MAX_QUEUED_MESSAGES = 4096


def decode_line(data: bytes) -> str:
    if len(data) > MAX_LINE:
        raise ValueError("line exceeds 64 KiB")
    return data.decode("utf-8")


def _strip_frame(text: str) -> str:
    if text.endswith("\n"):
        text = text[:-1]
        text = text.removesuffix("\r")
    return text


def route_message(text: str, events: list[dict[str, Any]], triggers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    body = _strip_frame(text)
    matches: list[dict[str, Any]] = []
    for event in events:
        fields = event.get("fields", [])
        separator = str(event.get("separator", ","))
        values = body.split(separator)
        if len(values) != len(fields):
            continue
        valid_fields = True
        named: dict[str, str] = {}
        for index, field_spec in enumerate(fields):
            start, length = int(field_spec.get("start", 0)), int(field_spec.get("length", 0))
            if start != 0 or length != 0:
                valid_fields = False
                break
            named[str(field_spec.get("name", f"in{index}"))] = values[index]
        if not valid_fields:
            continue
        if not all(rule.get("op") == "equal" and named.get(str(rule.get("field"))) == str(rule.get("value", "")) for rule in event.get("rules", [])):
            continue
        event_id = event.get("id")
        matches.extend(trigger for trigger in triggers if trigger.get("eventId") == event_id and str(trigger.get("command", "run-flow")) == "run-flow" and not trigger.get("action") and not trigger.get("parameter"))
    unique: dict[str, dict[str, Any]] = {}
    for trigger in matches:
        key = str(trigger.get("id"))
        unique[key] = trigger
    return sorted(unique.values(), key=lambda item: (int(item.get("priority", 0)), str(item.get("id", ""))))


@dataclass(slots=True)
class _ClientSession:
    writer: asyncio.StreamWriter
    outbound: asyncio.Queue[bytes] = field(default_factory=lambda: asyncio.Queue(maxsize=MAX_QUEUED_MESSAGES))
    pending_bytes: int = 0
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    sender_task: asyncio.Task[None] | None = None


@dataclass(slots=True)
class TcpServer:
    events: list[dict[str, Any]]
    triggers: list[dict[str, Any]]
    on_trigger: Callable[[dict[str, Any], str], Awaitable[str | bytes | None]] | None = None
    host: str = "127.0.0.1"
    port: int = 15088
    server: asyncio.AbstractServer | None = None
    max_clients: int = MAX_CLIENTS
    idle_timeout: float = 300.0
    communication_log: deque[dict[str, object]] = field(default_factory=lambda: deque(maxlen=1000))
    _clients: set[asyncio.StreamWriter] = field(default_factory=set, init=False)
    _clients_by_id: dict[str, asyncio.StreamWriter] = field(default_factory=dict, init=False)
    _sessions: dict[asyncio.StreamWriter, _ClientSession] = field(default_factory=dict, init=False)

    async def start(self) -> asyncio.AbstractServer:
        self.server = await asyncio.start_server(self._client, self.host, self.port, limit=MAX_LINE + 1)
        return self.server

    async def stop(self) -> None:
        await asyncio.gather(*(self._close_session(session) for session in tuple(self._sessions.values())), return_exceptions=True)
        self._clients.clear()
        self._clients_by_id.clear()
        self._sessions.clear()
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    def _log(self, **entry: object) -> None:
        entry.setdefault("timestamp", monotonic())
        self.communication_log.append(entry)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(self._clients) >= self.max_clients:
            writer.close()
            await writer.wait_closed()
            return
        self._clients.add(writer)
        client_id = str(id(writer))
        self._clients_by_id[client_id] = writer
        session = _ClientSession(writer)
        self._sessions[writer] = session
        session.sender_task = asyncio.create_task(self._send_loop(session))
        times: deque[float] = deque()
        try:
            while True:
                read_task = asyncio.create_task(reader.readuntil(b"\n"))
                closed_task = asyncio.create_task(session.closed.wait())
                try:
                    done, pending = await asyncio.wait(
                        {read_task, closed_task}, timeout=self.idle_timeout, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in pending:
                        task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    if not done:
                        self._log(outcome="closed", errorCode="IDLE_TIMEOUT")
                        return
                    if closed_task in done:
                        return
                    data = read_task.result()
                except asyncio.IncompleteReadError:
                    return
                except asyncio.LimitOverrunError:
                    self._log(outcome="rejected", errorCode="LINE_TOO_LONG")
                    return
                now = monotonic()
                while times and now - times[0] >= 1:
                    times.popleft()
                if len(times) >= 50:
                    self._log(outcome="rejected", errorCode="RATE_LIMIT")
                    return
                times.append(now)
                if len(data) > MAX_LINE:
                    self._log(outcome="rejected", errorCode="LINE_TOO_LONG")
                    return
                try:
                    text = decode_line(data)
                except UnicodeDecodeError:
                    self._log(outcome="rejected", errorCode="INVALID_UTF8")
                    return
                for selected in route_message(text, self.events, self.triggers):
                    trigger = {**selected, "_clientId": client_id}
                    response = await self.on_trigger(trigger, text) if self.on_trigger else None
                    if response is None:
                        continue
                    if not self._queue_payload(session, response):
                        return
        finally:
            self._clients.discard(writer)
            self._clients_by_id.pop(client_id, None)
            self._sessions.pop(writer, None)
            await self._close_session(session)

    async def _send_loop(self, session: _ClientSession) -> None:
        try:
            while True:
                raw = await session.outbound.get()
                session.pending_bytes -= len(raw)
                session.writer.write(raw)
                await session.writer.drain()
                self._log(direction="send", byteCount=len(raw), outcome="sent")
        except (ConnectionError, OSError, asyncio.CancelledError):
            return

    def _queue_payload(self, session: _ClientSession, payload: bytes | str) -> bool:
        if session.closed.is_set() or session.writer.is_closing():
            return False
        raw = payload.encode("utf-8") if isinstance(payload, str) else payload
        if not raw.endswith(b"\n"):
            raw += b"\r\n"
        buffered_bytes = session.pending_bytes + session.writer.transport.get_write_buffer_size()
        if len(raw) > MAX_SEND_BUFFER or buffered_bytes + len(raw) > MAX_SEND_BUFFER or session.outbound.full():
            self._log(outcome="closed", errorCode="SLOW_CLIENT")
            session.closed.set()
            session.writer.close()
            return False
        session.pending_bytes += len(raw)
        session.outbound.put_nowait(raw)
        return True

    async def _close_session(self, session: _ClientSession) -> None:
        session.closed.set()
        session.writer.close()
        task = session.sender_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        try:
            await session.writer.wait_closed()
        except (ConnectionError, OSError):
            pass

    async def broadcast(self, payload: bytes | str, exclude: asyncio.StreamWriter | None = None) -> int:
        sent = 0
        for session in tuple(self._sessions.values()):
            if session.writer is exclude:
                continue
            sent += int(self._queue_payload(session, payload))
        return sent

    async def send_to(self, client_id: str, payload: bytes | str) -> bool:
        writer = self._clients_by_id.get(client_id)
        if writer is None or writer.is_closing():
            return False
        session = self._sessions.get(writer)
        return session is not None and self._queue_payload(session, payload)

    def is_connected(self, client_id: str) -> bool:
        writer = self._clients_by_id.get(client_id)
        session = self._sessions.get(writer) if writer is not None else None
        return writer is not None and not writer.is_closing() and session is not None and not session.closed.is_set()
