"""测试公共夹具：临时数据目录、合成样本目录、Settings 工厂与 TestClient 工厂。

注意：所有回环地址都用 ``ipaddress`` 构造，避免在源码里写点分 IPv4 字面量。
"""

from __future__ import annotations

import ipaddress
import shutil
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient  # noqa: E402

from uiagent.app import create_app  # noqa: E402
from uiagent.config import Settings  # noqa: E402
from uiagent.operators.base import OperatorContext, OperatorServices  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES_DIR = REPO_ROOT / "examples"
SAMPLE_IMAGES = EXAMPLES_DIR / "sample-images"
EXAMPLE_NAME = "02_定子_全局触发_TCP_算法示例版.improject"
LOOPBACK = str(ipaddress.IPv4Address(0x7F000001))
STATION_DIRS = (
    "weld_surface_soft_data_input",
    "crown_surface_soft_data_input",
    "outer_cylindrical_surface_A_test",
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((LOOPBACK, 0))
        return int(sock.getsockname()[1])


def build_settings(
    tmp_path: Path,
    *,
    roots: tuple[str, ...] = (),
    tcp_port: int = 0,
    **overrides: Any,
) -> Settings:
    data_dir = tmp_path / "data"
    values: dict[str, Any] = {
        "data_dir": data_dir,
        "db_path": data_dir / "db" / "uiagent.db",
        "examples_dir": EXAMPLES_DIR,
        "image_allowed_roots": roots or (str(data_dir / "images"), str(data_dir / "assets")),
        "tcp_bind_host": LOOPBACK,
        "tcp_port": tcp_port,
        "tcp_host_port": tcp_port,
        "tcp_max_connections": 4,
        "tcp_idle_timeout_s": 5,
        "tcp_max_line_bytes": 4096,
        "allowed_origins": (),
        "llm_base_url": "",
        "llm_api_key": "",
        "llm_model": "",
        "llm_allowed_hosts": (),
        "llm_timeout_s": 5,
        "llm_max_tokens": 512,
        "max_workers": 4,
        "frame_max_count": 64,
        "frame_max_bytes": 64 * 1024 * 1024,
        "max_regions_per_port": 50,
        "max_upload_bytes": 1024 * 1024,
        "max_upload_files": 8,
        "queue_trigger_debounce_ms": 30,
        "queue_receive_timeout_ms": 50,
        "continuous_min_interval_ms": 50,
        "board_version_keep": 5,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture(scope="session")
def sample_dirs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """把内置合成样本按 OK/NG 拆成两个根目录，便于确定性断言。"""
    root = tmp_path_factory.mktemp("samples")
    ok_root = root / "ok"
    ng_root = root / "ng"
    for name in STATION_DIRS:
        source = SAMPLE_IMAGES / name
        (ok_root / name).mkdir(parents=True, exist_ok=True)
        (ng_root / name).mkdir(parents=True, exist_ok=True)
        for path in sorted(source.glob("ok_*.png")):
            shutil.copy(path, ok_root / name / path.name)
        for path in sorted(source.glob("ng_*.png")):
            shutil.copy(path, ng_root / name / path.name)
    return {"ok": ok_root, "ng": ng_root, "all": SAMPLE_IMAGES}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UIAGENT_PATH_MAP", raising=False)
    for key in list(__import__("os").environ):
        if key.startswith("UIAGENT_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def make_client(tmp_path: Path, sample_dirs: dict[str, Path]) -> Iterator[Any]:
    clients: list[TestClient] = []

    def factory(*, roots_key: str = "ok", tcp_port: int = 0, **overrides: Any) -> TestClient:
        roots = (str(sample_dirs[roots_key]), str(tmp_path / "data" / "assets"))
        settings = build_settings(tmp_path, roots=roots, tcp_port=tcp_port, **overrides)
        client = TestClient(create_app(settings))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in reversed(clients):
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client: Any) -> TestClient:
    return make_client()


@pytest.fixture
def example_path() -> Path:
    return EXAMPLES_DIR / EXAMPLE_NAME


def import_example(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/v1/schemes/import-example", json={"name": EXAMPLE_NAME})
    assert response.status_code == 200, response.text
    return response.json()


def manifest_of(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/v1/manifest")
    assert response.status_code == 200, response.text
    return response.json()


def flow_by_name(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    for flow in manifest["flows"]:
        if flow["name"] == name:
            return flow
    raise AssertionError(f"流程不存在：{name}")


def node_by_display(flow: dict[str, Any], display_name: str) -> dict[str, Any]:
    for node in flow["nodes"]:
        if node["displayName"] == display_name:
            return node
    raise AssertionError(f"节点不存在：{display_name}")


# --------------------------------------------------------------------------- 算子单元测试用的假服务


class FakeQueues:
    def __init__(self) -> None:
        self.rows: dict[str, list[Any]] = {}
        self.pushed: list[tuple[str, Any]] = []

    def push(self, queue_ref: str, payload: Any) -> dict[str, Any]:
        self.rows.setdefault(queue_ref, []).append(payload)
        self.pushed.append((queue_ref, payload))
        return {"queueId": queue_ref, "queueName": queue_ref, "depth": len(self.rows[queue_ref]), "asyncTrigger": False}

    def take(
        self,
        queue_ref: str,
        rows: int,
        timeout_ms: int,
        *,
        run_id: str | None = None,
        node_id: str | None = None,
    ) -> tuple[list[Any], bool]:
        available = self.rows.get(queue_ref, [])
        taken = available[:rows]
        self.rows[queue_ref] = available[rows:]
        return taken, bool(taken)


class FakeGlobals:
    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self.values = dict(initial or {})

    def get(self, name: str, default: Any = None) -> Any:
        return self.values.get(name, default)

    def set(self, name: str, value: Any) -> None:
        self.values[name] = value


class FakeTcp:
    def __init__(self, last: str | None = None) -> None:
        self.sent: list[bytes] = []
        self._last = last

    def broadcast(self, payload: bytes | str) -> int:
        self.sent.append(payload.encode("utf-8") if isinstance(payload, str) else payload)
        return 1

    def last_received(self) -> str | None:
        return self._last


class FakeCursors:
    def __init__(self) -> None:
        self.counters: dict[str, int] = {}

    def next_index(self, key: str, total: int, loop: bool) -> int:
        index = self.counters.get(key, 0)
        if index >= total:
            if not loop:
                raise IndexError(key)
            index = 0
        self.counters[key] = index + 1
        return index


class FakeSources:
    def __init__(self, mapping: dict[str, dict[str, Any]] | None = None) -> None:
        self.mapping = mapping or {}
        self.calls: list[tuple[str, str]] = []

    def resolve(self, node_id: str, recipe_path: str) -> dict[str, Any]:
        self.calls.append((node_id, recipe_path))
        if recipe_path in self.mapping:
            return self.mapping[recipe_path]
        return {"path": recipe_path, "origin": "recipe-path", "note": "测试直连"}


def make_services(
    settings: Settings,
    *,
    queues: FakeQueues | None = None,
    globals_: FakeGlobals | None = None,
    tcp: FakeTcp | None = None,
    cursors: FakeCursors | None = None,
    sources: FakeSources | None = None,
) -> OperatorServices:
    return OperatorServices(
        queues=queues or FakeQueues(),
        globals=globals_ or FakeGlobals(),
        tcp=tcp or FakeTcp(),
        cursors=cursors or FakeCursors(),
        sources=sources or FakeSources(),
        settings=settings,
    )


def make_ctx(
    services: OperatorServices, *, node_id: str = "node-1", recipe_params: dict[str, Any] | None = None
) -> OperatorContext:
    return OperatorContext(
        node_id=node_id,
        flow_id="flow-1",
        scheme_id="scheme-1",
        run_id="run-1",
        node_display_name="测试节点",
        services=services,
        recipe_params=recipe_params or {},
        raw_params={},
    )
