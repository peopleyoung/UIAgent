"""真实 TCP 触发：连接后端 TCP 端口，发送一行触发文本并读取广播回来的载荷。"""

from __future__ import annotations

import argparse
import json
import socket
import time


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--text", default="weld_surface,trigger")
    parser.add_argument("--read-seconds", type=float, default=12.0)
    args = parser.parse_args()

    result: dict[str, object] = {
        "host": args.host,
        "port": args.port,
        "sent": args.text,
        "received": [],
        "error": None,
    }
    received: list[str] = []

    try:
        sock = socket.create_connection((args.host, args.port), timeout=5)
    except OSError as exc:
        result["error"] = f"connect: {exc}"
        print(json.dumps(result, ensure_ascii=False))
        return 1

    sock.settimeout(0.5)
    try:
        sock.sendall(f"{args.text}\n".encode("utf-8"))
        deadline = time.time() + args.read_seconds
        buffer = b""
        while time.time() < deadline:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as exc:
                result["error"] = f"recv: {exc}"
                break
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                text = line.decode("utf-8", errors="replace").rstrip("\r")
                if text:
                    received.append(text)
    finally:
        sock.close()

    result["received"] = received
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
