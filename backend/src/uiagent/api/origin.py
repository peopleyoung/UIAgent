"""同源防护：写操作与 WebSocket 握手只接受同源或白名单 Origin。

判定规则：
- 请求没有 ``Origin``（curl、Python socket、服务端调用）一律放行；
- 有 ``Origin`` 时，只有它的 host:port 与请求 ``Host``（或 nginx 写入的
  ``X-Forwarded-Host``）相等，或命中 ``UIAGENT_ALLOWED_ORIGINS`` 才放行；
- 其余一律拒绝（HTTP 403 / WebSocket 4403），不做任何降级。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})


def _netloc(origin: str) -> str:
    parts = urlsplit(origin.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return parts.netloc.lower()


def _first(value: str | None) -> str:
    if not value:
        return ""
    return value.split(",")[0].strip().lower()


def origin_allowed(origin: str | None, hosts: Iterable[str | None], allowed_origins: Iterable[str]) -> bool:
    """判断 ``origin`` 是否允许访问当前请求主机。"""
    if origin is None:
        return True
    candidate = origin.strip()
    if not candidate:
        return True
    normalized = candidate.rstrip("/").lower()
    allowed = [item.strip() for item in allowed_origins if item and item.strip()]
    if any(normalized == item.rstrip("/").lower() for item in allowed):
        return True
    origin_host = _netloc(candidate)
    if not origin_host:
        return False
    if any(_netloc(item) == origin_host for item in allowed):
        return True
    return any(_first(host) == origin_host for host in hosts if host)


def request_hosts(headers: Mapping[str, str]) -> list[str | None]:
    """反向代理场景优先 ``X-Forwarded-Host``，同时保留原始 ``Host``。"""
    forwarded = headers.get("x-forwarded-host")
    host = headers.get("host")
    return [forwarded, host]
