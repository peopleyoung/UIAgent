from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
from collections.abc import Iterable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

_LOGGER = logging.getLogger(__name__)

import httpcore2
import httpx2
from httpcore2._backends.auto import AutoBackend
from httpcore2._types import SOCKET_OPTION

_V4_LOOPBACK = ipaddress.IPv4Network((0x7F000000, 8))
_V4_UNSPECIFIED = ipaddress.IPv4Network((0x00000000, 8))
_V4_LINK_LOCAL = ipaddress.IPv4Network((0xA9FE0000, 16))
_V6_LINK_LOCAL = ipaddress.IPv6Network((0xFE80 << 112, 10))


GATEWAY_SECURITY_ERROR_CODES = frozenset({
    "GATEWAY_ADDRESS_DENIED",
    "GATEWAY_HOST_NOT_ALLOWED",
    "GATEWAY_SCHEME_DENIED",
    "GATEWAY_REDIRECT_DENIED",
    "GATEWAY_ALLOWLIST_INVALID",
})


class GatewayError(ValueError):
    def __init__(self, code: str, *, status_code: int | None = None, elapsed_ms: int | None = None, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.elapsed_ms = elapsed_ms
        self.detail = detail


@dataclass(frozen=True, slots=True)
class GatewaySettings:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    allowed_hosts: tuple[str, ...]
    allow_loopback: bool = False
    timeout_seconds: float = 50.0
    max_tokens: int = 2048

    @property
    def display_url(self) -> str:
        parsed = urlsplit(self.base_url)
        return f"{parsed.scheme}://{parsed.hostname or ''}{':' + str(parsed.port) if parsed.port else ''}"


class _PinnedNetworkBackend(httpcore2.AsyncNetworkBackend):
    """Connect only to an address that passed the request's DNS policy check."""

    def __init__(self, host: str, address: str) -> None:
        self._host = host.casefold().rstrip(".")
        self._address = address
        self._backend = AutoBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        if host.casefold().rstrip(".") != self._host:
            raise httpcore2.ConnectError("GATEWAY_ADDRESS_DENIED")
        return await self._backend.connect_tcp(
            self._address,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        raise httpcore2.ConnectError("GATEWAY_ADDRESS_DENIED")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


class _PinnedHTTPTransport(httpx2.AsyncHTTPTransport):
    def __init__(self, host: str, address: str) -> None:
        super().__init__(trust_env=False, retries=0)
        if not hasattr(self._pool, "_network_backend"):
            raise RuntimeError("httpx2/httpcore2 transport pool missing _network_backend attribute")
        self._pool._network_backend = _PinnedNetworkBackend(host, address)


def _unwrap_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _is_blocked_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool) -> bool:
    effective = _unwrap_ip(address)
    if isinstance(effective, ipaddress.IPv4Address):
        if effective in _V4_UNSPECIFIED or effective in _V4_LINK_LOCAL or effective.is_multicast or effective.is_reserved:
            return True
        if effective in _V4_LOOPBACK:
            return not allow_loopback
        return False
    if effective.is_unspecified or effective in _V6_LINK_LOCAL or effective.is_link_local or effective.is_multicast or effective.is_reserved:
        return True
    if effective.is_loopback:
        return not allow_loopback
    return False


def parse_settings(
    base_url: str,
    model: str,
    api_key: str,
    allowed_hosts: list[str] | tuple[str, ...],
    *,
    allow_loopback: bool = False,
    timeout_seconds: float = 50.0,
    max_tokens: int = 2048,
) -> GatewaySettings:
    try:
        parsed = urlsplit(base_url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise GatewayError("GATEWAY_URL_INVALID") from exc
    normalized_hosts = tuple(item.strip().lower().rstrip(".") for item in allowed_hosts if item.strip())
    if parsed.scheme not in {"http", "https"}:
        raise GatewayError("GATEWAY_SCHEME_DENIED")
    if not hostname:
        raise GatewayError("GATEWAY_URL_INVALID")
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        raise GatewayError("GATEWAY_ADDRESS_DENIED")
    if parsed.scheme == "http" and not normalized_hosts:
        raise GatewayError("GATEWAY_SCHEME_DENIED")
    host = hostname.lower().rstrip(".")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and _is_blocked_address(literal, allow_loopback=allow_loopback):
        raise GatewayError("GATEWAY_ADDRESS_DENIED")
    if host in {"localhost", "localhost.localdomain"} and not allow_loopback:
        raise GatewayError("GATEWAY_ADDRESS_DENIED")
    if (
        not model.strip()
        or not api_key
        or isinstance(timeout_seconds, bool)
        or not 0.1 <= timeout_seconds <= 120
        or type(max_tokens) is not int
        or not 1 <= max_tokens <= 8192
    ):
        raise GatewayError("GATEWAY_CONFIG_INVALID")
    return GatewaySettings(
        base_url.rstrip("/"),
        model.strip(),
        api_key,
        normalized_hosts,
        allow_loopback,
        timeout_seconds,
        max_tokens,
    )


async def _resolve_all(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    try:
        answers = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, socket.gaierror) as exc:
        raise GatewayError("GATEWAY_DNS_FAILED") from exc
    addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for answer in answers:
        raw = answer[4][0]
        try:
            addresses.add(ipaddress.ip_address(raw))
        except ValueError as exc:
            raise GatewayError("GATEWAY_DNS_FAILED") from exc
    if not addresses:
        raise GatewayError("GATEWAY_DNS_FAILED")
    return tuple(sorted(addresses, key=str))


def _address_allowed(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    settings: GatewaySettings,
    allowed_addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address],
    allowed_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    if _is_blocked_address(address, allow_loopback=settings.allow_loopback):
        return False
    effective = _unwrap_ip(address)
    if effective in allowed_addresses:
        return True
    return any(effective.version == network.version and effective in network for network in allowed_networks)


async def validate_destination(settings: GatewaySettings) -> str:
    parsed = urlsplit(settings.base_url)
    hostname = parsed.hostname
    if hostname is None:
        raise GatewayError("GATEWAY_URL_INVALID")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise GatewayError("GATEWAY_URL_INVALID") from exc
    if not settings.allowed_hosts:
        raise GatewayError("GATEWAY_HOST_NOT_ALLOWED")
    addresses = await _resolve_all(hostname, port)
    allowed_addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    allowed_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    unresolved_hosts = 0
    for entry in settings.allowed_hosts:
        try:
            allowed_addresses.add(_unwrap_ip(ipaddress.ip_address(entry)))
        except ValueError:
            try:
                allowed_networks.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                try:
                    allowed_addresses.update(_unwrap_ip(item) for item in await _resolve_all(entry, port))
                except GatewayError:
                    unresolved_hosts += 1
    if not allowed_addresses and not allowed_networks and unresolved_hosts > 0:
        raise GatewayError("GATEWAY_ALLOWLIST_INVALID")
    if any(_is_blocked_address(item, allow_loopback=settings.allow_loopback) for item in addresses):
        raise GatewayError("GATEWAY_ADDRESS_DENIED")
    if not all(_address_allowed(item, settings, allowed_addresses, allowed_networks) for item in addresses):
        raise GatewayError("GATEWAY_HOST_NOT_ALLOWED")
    return str(addresses[0])


async def request_json(settings: GatewaySettings, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    started = monotonic()
    parsed = urlsplit(settings.base_url)
    hostname = parsed.hostname
    if hostname is None:
        raise GatewayError("GATEWAY_URL_INVALID")
    try:
        async with asyncio.timeout(settings.timeout_seconds):
            pinned_address = await validate_destination(settings)
            headers = {"Authorization": f"Bearer {settings.api_key}"}
            url = settings.base_url + path
            async with httpx2.AsyncClient(
                timeout=settings.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=_PinnedHTTPTransport(hostname.encode("idna").decode("ascii"), pinned_address),
            ) as client:
                method = "GET" if payload is None else "POST"
                async with client.stream(method, url, headers=headers, json=payload) as response:
                    if response.is_redirect:
                        raise GatewayError("GATEWAY_REDIRECT_DENIED")
                    if response.status_code in {401, 403}:
                        error = GatewayError("GATEWAY_AUTH_FAILED", status_code=response.status_code, elapsed_ms=round((monotonic() - started) * 1000))
                        _log_upstream_failure(error)
                        raise error
                    if response.status_code >= 400:
                        excerpt = bytearray()
                        async for chunk in response.aiter_bytes():
                            excerpt.extend(chunk[: 512 - len(excerpt)])
                            if len(excerpt) >= 512:
                                break
                        detail = _redact_upstream_detail(bytes(excerpt).decode("utf-8", errors="replace"), settings.api_key)
                        error = GatewayError(
                            "GATEWAY_UPSTREAM_ERROR",
                            status_code=response.status_code,
                            elapsed_ms=round((monotonic() - started) * 1000),
                            detail=detail,
                        )
                        _log_upstream_failure(error)
                        raise error
                    body_bytes = bytearray()
                    async for chunk in response.aiter_bytes():
                        body_bytes.extend(chunk)
                        if len(body_bytes) > 1024 * 1024:
                            raise GatewayError("GATEWAY_RESPONSE_LIMIT")
            body = json.loads(body_bytes)
            if not isinstance(body, dict):
                raise GatewayError("GATEWAY_INVALID_RESPONSE")
            return body
    except GatewayError:
        raise
    except (TimeoutError, httpx2.TimeoutException) as exc:
        error = GatewayError("GATEWAY_TIMEOUT", elapsed_ms=round((monotonic() - started) * 1000))
        _log_upstream_failure(error)
        raise error from exc
    except httpx2.HTTPError as exc:
        raise GatewayError("GATEWAY_CONNECTION_FAILED") from exc
    except (ValueError, TypeError) as exc:
        raise GatewayError("GATEWAY_INVALID_RESPONSE") from exc


async def test_connection(settings: GatewaySettings) -> dict[str, object]:
    started = monotonic()
    body = await request_json(settings, "/models")
    data = body.get("data")
    reachable = isinstance(data, list) and any(isinstance(item, dict) and item.get("id") == settings.model for item in data)
    return {"reachable": reachable, "model": settings.model, "latencyMs": round((monotonic() - started) * 1000)}


async def complete(settings: GatewaySettings, messages: list[dict[str, str]]) -> dict[str, Any]:
    return await request_json(
        settings,
        "/chat/completions",
        {
            "model": settings.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": settings.max_tokens,
        },
    )


def _redact_upstream_detail(value: str, api_key: str) -> str:
    text = value[:512]
    if api_key:
        text = text.replace(api_key, "[redacted]")
    text = re.sub(r"(?i)bearer\s+[^\s\"',}]+", "Bearer [redacted]", text)
    text = re.sub(r'(?i)(authorization|api[_-]?key|access[_-]?token|secret)(\s*[=:]\s*)["\']?[^\s\"\',}]+', r"\1\2[redacted]", text)
    text = " ".join(text.split())
    return text[:240]


def _log_upstream_failure(error: GatewayError) -> None:
    _LOGGER.warning(
        "LLM upstream request failed code=%s status=%s elapsed_ms=%s detail=%s",
        error.code,
        error.status_code if error.status_code is not None else "none",
        error.elapsed_ms if error.elapsed_ms is not None else "unknown",
        error.detail or "none",
    )
