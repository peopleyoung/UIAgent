"""OpenAI 兼容大模型网关：主机白名单（SSRF 防护）、超时、密钥永不进日志。"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

from ..config import Settings


class LlmError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass
class LlmResponse:
    status_code: int
    content: str
    model: str
    latency_ms: float
    usage: dict[str, Any] = field(default_factory=dict)
    finish_reason: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        """只暴露可安全上报的字段，绝不包含请求头与密钥。"""
        return {
            "statusCode": self.status_code,
            "model": self.model,
            "latencyMs": round(self.latency_ms, 1),
            "usage": dict(self.usage),
            "finishReason": self.finish_reason,
        }


class LlmGateway:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self._client = client

    # ------------------------------------------------------------------ 配置

    @property
    def configured(self) -> bool:
        return bool(self.settings.llm_base_url and self.settings.llm_model and self.settings.llm_api_key)

    def endpoint(self) -> str:
        base = (self.settings.llm_base_url or "").strip().rstrip("/")
        if not base:
            raise LlmError("LLM_NOT_CONFIGURED", "未配置 UIAGENT_LLM_BASE_URL", {})
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _check_endpoint(self) -> None:
        url = self.endpoint()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise LlmError("LLM_URL_INVALID", f"网关地址协议不受支持：{parsed.scheme!r}", {})
        if parsed.username or parsed.password:
            raise LlmError("LLM_URL_INVALID", "网关地址不允许包含凭据", {})
        host = (parsed.hostname or "").lower()
        allowed = {item.lower() for item in self.settings.llm_allowed_hosts}
        if not allowed:
            raise LlmError("LLM_HOST_NOT_ALLOWED", "未配置 UIAGENT_LLM_ALLOWED_HOSTS，拒绝外发请求", {})
        if host not in allowed:
            raise LlmError("LLM_HOST_NOT_ALLOWED", f"网关主机不在白名单内：{host}", {"allowed": sorted(allowed)})

    def _scrub(self, text: str) -> str:
        key = self.settings.llm_api_key
        if key and key in text:
            return text.replace(key, "***")
        return text

    # ------------------------------------------------------------------ 调用

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LlmResponse:
        self._check_endpoint()
        if not self.settings.llm_api_key:
            raise LlmError("LLM_NOT_CONFIGURED", "未配置 UIAGENT_LLM_API_KEY", {})
        payload: dict[str, Any] = {
            "model": self.settings.llm_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens or self.settings.llm_max_tokens,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self.settings.llm_api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        client = self._client or httpx.Client(timeout=self.settings.llm_timeout_s)
        owns_client = self._client is None
        started = time.perf_counter()
        try:
            response = client.post(self.endpoint(), json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise LlmError("LLM_TIMEOUT", f"网关调用超时（{self.settings.llm_timeout_s}s）", {}) from exc
        except httpx.HTTPError as exc:
            raise LlmError("LLM_TRANSPORT_ERROR", f"网关调用失败：{type(exc).__name__}", {}) from exc
        finally:
            if owns_client:
                client.close()
        latency_ms = (time.perf_counter() - started) * 1000.0
        body = self._scrub(response.text or "")
        if response.status_code >= 400:
            raise LlmError(
                "LLM_HTTP_ERROR",
                f"网关返回 HTTP {response.status_code}",
                {"statusCode": response.status_code, "body": body[:400]},
            )
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise LlmError("LLM_BAD_JSON", "网关响应不是 JSON", {"body": body[:400]}) from exc
        choices = data.get("choices") or []
        if not choices:
            raise LlmError("LLM_EMPTY_CHOICES", "网关响应没有 choices", {"body": body[:400]})
        message = choices[0].get("message") or {}
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LlmError("LLM_EMPTY_CONTENT", "网关响应内容为空", {"finishReason": choices[0].get("finish_reason")})
        return LlmResponse(
            status_code=response.status_code,
            content=content,
            model=str(data.get("model") or self.settings.llm_model),
            latency_ms=latency_ms,
            usage=data.get("usage") or {},
            finish_reason=choices[0].get("finish_reason"),
        )
