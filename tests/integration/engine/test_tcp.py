import asyncio
import logging
import socket

from uiagent.communication.tcp_server import (
    MAX_SEND_BUFFER,
    TcpServer,
    decode_line,
    route_message,
)


def test_routes_four_event_shapes_and_frames():
    events = [{"id": "1", "fields": [{"name": "in1"}, {"name": "in2"}], "rules": [{"field": "in1", "op": "equal", "value": "all"}, {"field": "in2", "op": "equal", "value": "trigger"}]}]
    assert route_message("all,trigger\r\n", events, [{"id": "t", "eventId": "1", "priority": 0}])[0]["id"] == "t"
    assert decode_line(b"hello\n") == "hello\n"


def test_real_loopback_tcp():
    async def case():
        hits = []
        async def callback(trigger, text): hits.append(text); return "ACK\r\n"
        server = TcpServer([{"id": "1", "fields": [{"name": "in1"}], "rules": [{"field": "in1", "op": "equal", "value": "go"}]}], [{"id": "t", "eventId": "1"}], callback, port=0)
        await server.start(); port = server.server.sockets[0].getsockname()[1]
        clients = [await asyncio.open_connection("127.0.0.1", port) for _ in range(2)]
        await asyncio.sleep(0)
        for _, writer in clients:
            writer.write((b"go\n" + b"go\r\n") * 25)
            await writer.drain()
        for reader, writer in clients:
            assert await reader.readexactly(250) == b"ACK\r\n" * 50
            writer.close()
            await writer.wait_closed()
        await server.stop()
        assert len(hits) == 100
    asyncio.run(case())


def test_tcp_malformed_framing_disconnects_without_trigger_or_traceback(caplog):
    async def case():
        hits = []

        async def callback(trigger, text):
            hits.append(text)
            return "ACK"

        server = TcpServer(
            [{"id": "event", "fields": [{"name": "command"}], "rules": [{"field": "command", "op": "equal", "value": "go"}]}],
            [{"id": "trigger", "eventId": "event"}],
            callback,
            port=0,
        )
        await server.start()
        port = server.server.sockets[0].getsockname()[1]

        async def send(payload: bytes, close_after_send: bool = False) -> bytes:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(payload)
            await writer.drain()
            if close_after_send:
                writer.close()
                await writer.wait_closed()
            result = await asyncio.wait_for(reader.read(), 2)
            if not writer.is_closing():
                writer.close()
                await writer.wait_closed()
            return result

        assert await send(b"go", close_after_send=True) == b""
        assert await send(b"\xff\n") == b""
        assert await send(b"x" * (64 * 1024 + 1) + b"\n") == b""
        assert hits == []
        assert any(item.get("errorCode") == "INVALID_UTF8" for item in server.communication_log)
        assert any(item.get("errorCode") == "LINE_TOO_LONG" for item in server.communication_log)
        await server.stop()

    with caplog.at_level(logging.ERROR, logger="asyncio"):
        asyncio.run(case())
    assert "Unhandled exception in client_connected_cb" not in caplog.text


def test_tcp_route_requires_exact_fields_and_uses_uuid_for_priority_ties():
    event = {"id": "event", "fields": [{"name": "mode"}, {"name": "action"}], "rules": [{"field": "mode", "op": "equal", "value": "all"}, {"field": "action", "op": "equal", "value": "trigger"}]}
    triggers = [
        {"id": "ffffffff-ffff-4fff-8fff-ffffffffffff", "eventId": "event", "priority": 5},
        {"id": "00000000-0000-4000-8000-000000000001", "eventId": "event", "priority": 5},
    ]
    assert route_message("all,trigger,extra\n", [event], triggers) == []
    assert [item["id"] for item in route_message("all,trigger\n", [event], triggers)] == [triggers[1]["id"], triggers[0]["id"]]
    missing_operator = {**event, "rules": [{key: value for key, value in rule.items() if key != "op"} for rule in event["rules"]]}
    assert route_message("all,trigger\n", [missing_operator], triggers) == []
    assert route_message("all,trigger\n", [event], [{**triggers[0], "action": "unsupported"}]) == []


def test_tcp_broadcast_disconnects_client_when_queued_bytes_exceed_limit():
    async def case():
        server = TcpServer([], [], port=0)
        await server.start()
        port = server.server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.sleep(0)

        assert await server.broadcast(b"x" * (MAX_SEND_BUFFER - 2)) == 1
        assert await server.broadcast(b"y") == 0
        assert await asyncio.wait_for(reader.read(), 2) == b""
        assert any(item.get("errorCode") == "SLOW_CLIENT" for item in server.communication_log)

        writer.close()
        await writer.wait_closed()
        await server.stop()

    asyncio.run(case())


def test_tcp_slow_client_at_256_kib_is_dropped_without_blocking_healthy_client():
    async def case():
        server = TcpServer([], [], port=0)
        await server.start()
        port = server.server.sockets[0].getsockname()[1]
        slow_reader, slow_writer = await asyncio.open_connection("127.0.0.1", port)
        healthy_reader, healthy_writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.sleep(0)
        server_writers = tuple(server._clients)
        slow_server_writer = next(
            writer
            for writer in server_writers
            if writer.get_extra_info("peername")[1] == slow_writer.get_extra_info("sockname")[1]
        )
        healthy_server_writer = next(
            writer
            for writer in server_writers
            if writer.get_extra_info("peername")[1] == healthy_writer.get_extra_info("sockname")[1]
        )
        slow_socket = slow_server_writer.get_extra_info("socket")
        assert slow_socket is not None
        slow_socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        try:
            payload = b"x" * (MAX_SEND_BUFFER - 2)
            assert await server.broadcast(payload, exclude=healthy_server_writer) == 1
            assert await server.broadcast(b"healthy") == 1
            assert await asyncio.wait_for(healthy_reader.readline(), 1) == b"healthy\r\n"
            assert await asyncio.wait_for(slow_reader.read(), 1) == b""
            assert any(item.get("errorCode") == "SLOW_CLIENT" for item in server.communication_log)
        finally:
            await server.stop()
            for writer in (slow_writer, healthy_writer):
                if not writer.is_closing():
                    writer.close()
                await writer.wait_closed()

    asyncio.run(case())


def test_tcp_enforces_connection_limit_and_idle_timeout():
    async def case():
        server = TcpServer([], [], port=0, max_clients=1, idle_timeout=0.02)
        await server.start()
        port = server.server.sockets[0].getsockname()[1]
        first_reader, first_writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.sleep(0)
        second_reader, second_writer = await asyncio.open_connection("127.0.0.1", port)

        assert await asyncio.wait_for(second_reader.read(), 1) == b""
        assert await asyncio.wait_for(first_reader.read(), 1) == b""
        assert any(item.get("errorCode") == "IDLE_TIMEOUT" for item in server.communication_log)

        first_writer.close()
        second_writer.close()
        await asyncio.gather(first_writer.wait_closed(), second_writer.wait_closed())
        await server.stop()

    asyncio.run(case())


def test_tcp_rate_limit_allows_at_most_50_frames_per_second():
    async def case():
        server = TcpServer(
            [{"id": "event", "fields": [{"name": "command"}], "rules": [{"field": "command", "op": "equal", "value": "go"}]}],
            [{"id": "trigger", "eventId": "event"}],
            lambda trigger, text: asyncio.sleep(0, result="ACK"),
            port=0,
        )
        await server.start()
        port = server.server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"go\n" * 51)
        await writer.drain()

        assert await asyncio.wait_for(reader.readexactly(250), 1) == b"ACK\r\n" * 50
        assert await asyncio.wait_for(reader.read(), 1) == b""
        assert any(item.get("errorCode") == "RATE_LIMIT" for item in server.communication_log)

        writer.close()
        await writer.wait_closed()
        await server.stop()

    asyncio.run(case())


def test_tcp_decodes_utf8_when_a_codepoint_is_split_across_packets():
    async def case():
        server = TcpServer(
            [{"id": "event", "fields": [{"name": "command"}], "rules": [{"field": "command", "op": "equal", "value": "触发"}]}],
            [{"id": "trigger", "eventId": "event", "command": "run-flow"}],
            lambda trigger, text: asyncio.sleep(0, result="ACK"),
            port=0,
        )
        await server.start()
        port = server.server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        payload = "触发\n".encode()
        for index in range(len(payload)):
            writer.write(payload[index : index + 1])
            await writer.drain()
        assert await asyncio.wait_for(reader.readline(), 1) == b"ACK\r\n"
        writer.close()
        await writer.wait_closed()
        await server.stop()

    asyncio.run(case())


def test_tcp_default_eight_connection_limit_closes_the_ninth_client():
    async def case():
        server = TcpServer([], [], port=0, idle_timeout=0.05)
        await server.start()
        port = server.server.sockets[0].getsockname()[1]
        clients = [await asyncio.open_connection("127.0.0.1", port) for _ in range(9)]
        await asyncio.sleep(0)
        assert await asyncio.wait_for(clients[8][0].read(), 1) == b""
        for reader, writer in clients[:8]:
            writer.close()
            await writer.wait_closed()
        clients[8][1].close()
        await clients[8][1].wait_closed()
        await server.stop()

    asyncio.run(case())
