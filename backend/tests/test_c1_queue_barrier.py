"""C1 回归：跨流程数据队列"不撕裂"——默认 150ms 去抖下的实时参数集成测试。

三个工位以 0/150/300ms 的真实时间差入队，汇总流程必须整轮原子预留并恰好跑一轮完整汇总；
两套连续数据必须跑两轮且不丢行、不重复消费；只有一个工位入队时绝不写出半套统计。
"""

from __future__ import annotations

import socket
import threading
import time
from typing import Any

from fastapi.testclient import TestClient

from conftest import LOOPBACK, free_port, import_example

API = "/api/v1"
SUMMARY_FLOW_ID = "a2af2ec4-d67b-4c22-8b43-8ed58d1bdd35"
QUEUE_NAMES = ("焊接面结果队列", "皇冠面结果队列", "外圆面结果队列")
QUEUE_IDS = ("dq-weld", "dq-crown", "dq-outer")
FACES = ("焊接面", "皇冠面", "外圆面")
# 生产默认去抖窗口；测试必须在真实时间参数下通过，不得再靠调大去抖屏蔽。
DEBOUNCE_MS = 150


def station_row(face: str, ok: bool = True) -> dict[str, str]:
    """与现场流程 send-data 写入队列的行同构：单列「结果」，首字段即 string-compare 的期望值。"""
    verdict = "true" if ok else "false"
    return {"结果": f"{face}结果:{verdict},缺陷区域个数:0"}


def summary_runs(client: TestClient) -> list[dict[str, Any]]:
    runs = client.get(f"{API}/runs/recent", params={"limit": 100}).json()["runs"]
    return [item for item in runs if item["flowId"] == SUMMARY_FLOW_ID]


def wait_for_summary_runs(client: TestClient, count: int, timeout: float = 20.0) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    runs: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        runs = summary_runs(client)
        if len(runs) >= count:
            return runs
        time.sleep(0.05)
    raise AssertionError(f"等待 {count} 次汇总运行超时，实际 {len(runs)} 次：{[item['status'] for item in runs]}")


def live(client: TestClient) -> dict[str, Any]:
    return client.get(f"{API}/state").json()["live"]


def taken_of(client: TestClient) -> list[int]:
    queues = live(client)["queues"]
    return [int(queues[queue_id]["taken"]) for queue_id in QUEUE_IDS]


def depth_of(client: TestClient) -> list[int]:
    queues = live(client)["queues"]
    return [int(queues[queue_id]["depth"]) for queue_id in QUEUE_IDS]


class TcpReader(threading.Thread):
    """真实 socket 客户端：把服务端推过来的行攒进列表。"""

    def __init__(self, sock: socket.socket) -> None:
        super().__init__(daemon=True)
        self.sock = sock
        self.lines: list[str] = []

    def run(self) -> None:
        buffer = b""
        while True:
            try:
                chunk = self.sock.recv(4096)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                self.lines.append(line.decode("utf-8").rstrip("\r"))


def wait_for_lines(reader: TcpReader, count: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and len(reader.lines) < count:
        time.sleep(0.05)


def wait_for_connections(client: TestClient, count: int = 1, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if client.get(f"{API}/communication/status").json()["tcp"]["connections"] >= count:
            return
        time.sleep(0.05)
    raise AssertionError("TCP 客户端连接未被服务端接受")


def push_staggered(runtime: Any, payloads: list[list[dict[str, str]]], offsets: tuple[float, ...]) -> threading.Thread:
    """按 ``offsets`` 给出的绝对时间差（秒）把各工位的行推进对应队列。"""

    def worker() -> None:
        started = time.monotonic()
        for offset, queue_name, rows in zip(offsets, QUEUE_NAMES, payloads, strict=True):
            delay = started + offset - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            for row in rows:
                runtime.queues.push(queue_name, row)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread


def test_three_staggered_station_pushes_run_exactly_one_complete_summary(make_client: Any) -> None:
    """0/150/300ms 错峰入队 → 恰好一轮完整汇总：taken 各 +1、总数 +1、TCP 恰好一条。"""
    port = free_port()
    client: TestClient = make_client(tcp_port=port, queue_trigger_debounce_ms=DEBOUNCE_MS)
    import_example(client)
    runtime = client.app.state.runtime

    with socket.create_connection((LOOPBACK, port), timeout=5) as sock:
        reader = TcpReader(sock)
        reader.start()
        wait_for_connections(client)

        thread = push_staggered(runtime, [[station_row(face)] for face in FACES], (0.0, 0.15, 0.30))
        thread.join(timeout=5)
        wait_for_summary_runs(client, 1)
        time.sleep(1.0)  # 再等几个去抖窗口，确认没有多余的一轮

        runs = summary_runs(client)
        assert len(runs) == 1, f"应当恰好一轮汇总，实际 {len(runs)} 轮"
        record = runs[0]
        assert record["status"] == "ok"
        assert record["trigger"]["kind"] == "queue"
        assert record["summary"]["empty"] == 0
        assert record["summary"]["error"] == 0

        assert taken_of(client) == [1, 1, 1]
        assert depth_of(client) == [0, 0, 0]

        globals_now = live(client)["globals"]
        assert globals_now["ProductTotal"] == 1
        assert globals_now["ProductOK"] == 1
        assert globals_now["ProductNG"] == 0
        assert globals_now["ProductRate"] == 100.0
        assert globals_now["ProductOK"] + globals_now["ProductNG"] == globals_now["ProductTotal"]

        wait_for_lines(reader, 1)
        assert reader.lines == ["产品总计:总数=1,NG=0,OK=1,总合格率=100.00%"]


def test_two_consecutive_complete_sets_run_two_summary_rounds(make_client: Any) -> None:
    """两套连续数据 → 两轮完整汇总，不丢行、不重复消费；OK/NG 与三面判定一致。"""
    port = free_port()
    client: TestClient = make_client(tcp_port=port, queue_trigger_debounce_ms=DEBOUNCE_MS)
    import_example(client)
    runtime = client.app.state.runtime

    with socket.create_connection((LOOPBACK, port), timeout=5) as sock:
        reader = TcpReader(sock)
        reader.start()
        wait_for_connections(client)

        # 第一套三面全 OK，第二套皇冠面 NG：验证 OK/NG 与三面判定一致。
        payloads = [
            [station_row("焊接面", True), station_row("焊接面", True)],
            [station_row("皇冠面", True), station_row("皇冠面", False)],
            [station_row("外圆面", True), station_row("外圆面", True)],
        ]
        thread = push_staggered(runtime, payloads, (0.0, 0.15, 0.30))
        thread.join(timeout=5)
        wait_for_summary_runs(client, 2)
        time.sleep(1.0)

        runs = summary_runs(client)
        assert len(runs) == 2, f"应当恰好两轮汇总，实际 {len(runs)} 轮"
        assert [item["status"] for item in runs] == ["ok", "ok"]
        assert taken_of(client) == [2, 2, 2]
        assert depth_of(client) == [0, 0, 0]

        globals_now = live(client)["globals"]
        assert globals_now["ProductTotal"] == 2
        assert globals_now["ProductOK"] == 1
        assert globals_now["ProductNG"] == 1
        assert globals_now["ProductRate"] == 50.0
        assert globals_now["ProductOK"] + globals_now["ProductNG"] == globals_now["ProductTotal"]

        wait_for_lines(reader, 2)
        assert reader.lines == [
            "产品总计:总数=1,NG=0,OK=1,总合格率=100.00%",
            "产品总计:总数=2,NG=1,OK=1,总合格率=50.00%",
        ]


def test_single_station_push_never_writes_half_statistics(make_client: Any) -> None:
    """只有一个工位入队 → 汇总流程不启动，不消耗任何行，不写统计，不发 TCP。"""
    port = free_port()
    client: TestClient = make_client(tcp_port=port, queue_trigger_debounce_ms=DEBOUNCE_MS)
    import_example(client)
    runtime = client.app.state.runtime

    with socket.create_connection((LOOPBACK, port), timeout=5) as sock:
        reader = TcpReader(sock)
        reader.start()
        wait_for_connections(client)

        runtime.queues.push(QUEUE_NAMES[0], station_row("焊接面"))
        time.sleep(1.5)  # 至少 10 个去抖窗口

        assert summary_runs(client) == []
        assert taken_of(client) == [0, 0, 0]
        assert depth_of(client) == [1, 0, 0]

        globals_now = live(client)["globals"]
        assert globals_now["ProductTotal"] == 0
        assert globals_now["ProductOK"] == 0
        assert reader.lines == []


def test_manual_summary_run_with_incomplete_queues_is_incomplete(make_client: Any) -> None:
    """手动跑汇总流程但队列数据不全 → 明确 incomplete，不执行节点、不写统计、不发 TCP。"""
    port = free_port()
    client: TestClient = make_client(tcp_port=port, queue_trigger_debounce_ms=DEBOUNCE_MS)
    import_example(client)
    runtime = client.app.state.runtime
    runtime.queues.push(QUEUE_NAMES[0], station_row("焊接面"))

    with socket.create_connection((LOOPBACK, port), timeout=5) as sock:
        reader = TcpReader(sock)
        reader.start()
        wait_for_connections(client)

        response = client.post(f"{API}/runs", json={"mode": "flow", "flowId": SUMMARY_FLOW_ID})
        assert response.status_code == 200, response.text
        record = response.json()
        assert record["status"] == "incomplete"
        assert record["incomplete"]["reason"] == "queue_data_incomplete"
        assert sorted(record["incomplete"]["missing"]) == sorted(QUEUE_IDS[1:])
        assert record["nodes"] == []

        assert taken_of(client) == [0, 0, 0]
        assert depth_of(client) == [1, 0, 0]
        globals_now = live(client)["globals"]
        assert globals_now["ProductTotal"] == 0
        assert globals_now["ProductOK"] == 0
        assert reader.lines == []
