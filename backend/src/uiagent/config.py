"""集中配置：全部来自环境变量，容器内与本地测试可覆盖。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_list(name: str, default: str) -> tuple[str, ...]:
    raw = _env(name, default)
    return tuple(item.strip() for item in raw.split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_path: Path
    examples_dir: Path
    image_allowed_roots: tuple[str, ...]
    tcp_bind_host: str
    tcp_port: int
    tcp_host_port: int
    tcp_max_connections: int
    tcp_idle_timeout_s: int
    tcp_max_line_bytes: int
    allowed_origins: tuple[str, ...]
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_allowed_hosts: tuple[str, ...]
    llm_timeout_s: int
    llm_max_tokens: int
    max_workers: int
    frame_max_count: int
    frame_max_bytes: int
    max_regions_per_port: int
    max_upload_bytes: int
    max_upload_files: int
    queue_trigger_debounce_ms: int
    queue_receive_timeout_ms: int
    continuous_min_interval_ms: int
    board_version_keep: int

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.db_path.parent,
            self.data_dir / "assets" / "input-sets",
            self.data_dir / "sample-images",
        ):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    data_dir = Path(_env("UIAGENT_DATA_DIR", "/data"))
    db_path = Path(_env("UIAGENT_DB_PATH", str(data_dir / "db" / "uiagent.db")))
    return Settings(
        data_dir=data_dir,
        db_path=db_path,
        examples_dir=Path(_env("UIAGENT_EXAMPLES_DIR", "/app/examples")),
        image_allowed_roots=_env_list("UIAGENT_IMAGE_ALLOWED_ROOTS", "/data/images,/data/assets"),
        tcp_bind_host=_env("UIAGENT_TCP_BIND_HOST", "0.0.0.0"),
        tcp_port=_env_int("UIAGENT_TCP_PORT", 5000),
        tcp_host_port=_env_int("UIAGENT_TCP_HOST_PORT", 15088),
        tcp_max_connections=_env_int("UIAGENT_TCP_MAX_CONNECTIONS", 16),
        tcp_idle_timeout_s=_env_int("UIAGENT_TCP_IDLE_TIMEOUT_S", 300),
        tcp_max_line_bytes=_env_int("UIAGENT_TCP_MAX_LINE_BYTES", 65536),
        allowed_origins=_env_list("UIAGENT_ALLOWED_ORIGINS", ""),
        llm_base_url=_env("UIAGENT_LLM_BASE_URL", ""),
        llm_api_key=_env("UIAGENT_LLM_API_KEY", ""),
        llm_model=_env("UIAGENT_LLM_MODEL", ""),
        llm_allowed_hosts=_env_list("UIAGENT_LLM_ALLOWED_HOSTS", ""),
        llm_timeout_s=_env_int("UIAGENT_LLM_TIMEOUT_S", 180),
        llm_max_tokens=_env_int("UIAGENT_LLM_MAX_TOKENS", 8192),
        max_workers=_env_int("UIAGENT_MAX_WORKERS", 4),
        frame_max_count=_env_int("UIAGENT_FRAME_MAX_COUNT", 1024),
        frame_max_bytes=_env_int("UIAGENT_FRAME_MAX_BYTES", 256 * 1024 * 1024),
        max_regions_per_port=_env_int("UIAGENT_MAX_REGIONS_PER_PORT", 500),
        max_upload_bytes=_env_int("UIAGENT_MAX_UPLOAD_BYTES", 20 * 1024 * 1024),
        max_upload_files=_env_int("UIAGENT_MAX_UPLOAD_FILES", 2000),
        queue_trigger_debounce_ms=_env_int("UIAGENT_QUEUE_TRIGGER_DEBOUNCE_MS", 150),
        queue_receive_timeout_ms=_env_int("UIAGENT_QUEUE_RECEIVE_TIMEOUT_MS", 200),
        continuous_min_interval_ms=_env_int("UIAGENT_CONTINUOUS_MIN_INTERVAL_MS", 200),
        board_version_keep=_env_int("UIAGENT_BOARD_VERSION_KEEP", 50),
    )


def reset_settings_cache() -> None:
    get_settings.cache_clear()
