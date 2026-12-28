"""WebSocket Origin 三态验证（Python 原生 socket）：无 Origin / 同源 / 跨源。

只做握手与首帧读取，不依赖任何第三方库；结果以 JSON 打印，供 E2E 断言使用。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import struct
import sys


def handshake(host: str, port: int, path: str, origin: str | None) -> tuple[socket.socket, str, bytes]:
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    request = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")

    sock = socket.create_connection((host, port), timeout=8)
    sock.settimeout(8)
    sock.sendall(request)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n")[0].decode("latin1")
    return sock, status_line, rest


def read_frame(sock: socket.socket, buffer: bytes) -> tuple[int, bytes, bytes] | None:
    def need(size: int) -> bytes:
        nonlocal buffer
        while len(buffer) < size:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("closed")
            buffer += chunk
        return buffer

    need(2)
    first, second = buffer[0], buffer[1]
    opcode = first & 0x0F
    masked = second & 0x80
    length = second & 0x7F
    index = 2
    if length == 126:
        need(4)
        length = struct.unpack(">H", buffer[2:4])[0]
        index = 4
    elif length == 127:
        need(10)
        length = struct.unpack(">Q", buffer[2:10])[0]
        index = 10
    if masked:
        index += 4
    need(index + length)
    payload = buffer[index : index + length]
    return opcode, payload, buffer[index + length :]


def probe(host: str, port: int, path: str, origin: str | None) -> dict[str, object]:
    record: dict[str, object] = {
        "origin": origin,
        "status": "",
        "accepted": False,
        "hello": False,
        "closeCode": None,
        "error": None,
    }
    sock: socket.socket | None = None
    try:
        sock, status_line, buffer = handshake(host, port, path, origin)
        record["status"] = status_line
        record["accepted"] = " 101" in status_line
        if record["accepted"]:
            frame = read_frame(sock, buffer)
            if frame is not None:
                opcode, payload, _ = frame
                if opcode == 0x1:
                    text = payload.decode("utf-8", errors="replace")
                    record["hello"] = '"hello"' in text
                elif opcode == 0x8 and len(payload) >= 2:
                    record["closeCode"] = struct.unpack(">H", payload[:2])[0]
        else:
            try:
                frame = read_frame(sock, buffer)
                if frame is not None and frame[0] == 0x8 and len(frame[1]) >= 2:
                    record["closeCode"] = struct.unpack(">H", frame[1][:2])[0]
            except (ConnectionError, OSError):
                pass
    except Exception as exc:  # noqa: BLE001
        record["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if sock is not None:
            sock.close()
    return record


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--path", default="/api/v1/ws?snapshot=false")
    parser.add_argument("--same-origin", required=True)
    parser.add_argument("--cross-origin", default="http://evil.example")
    args = parser.parse_args()

    results = [
        probe(args.host, args.port, args.path, None),
        probe(args.host, args.port, args.path, args.same_origin),
        probe(args.host, args.port, args.path, args.cross_origin),
    ]
    print(json.dumps(results, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
