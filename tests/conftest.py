from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def isolated_test_admin_bootstrap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give application lifespan tests an explicit, isolated administrator bootstrap."""
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "test-admin")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "test-admin-password")
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD_SHA256", raising=False)


@pytest.fixture
def legacy_authenticated_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opt-in fixture for legacy M1/M2 integration tests that predate M3 session/RBAC."""
    from uiagent.app import SESSION_COOKIE, sessions

    original_enter = TestClient.__enter__
    original_request = TestClient.request

    def authenticated_enter(client: TestClient) -> TestClient:
        entered = original_enter(client)
        session = sessions.create("operator")
        client.cookies.set(SESSION_COOKIE, session.cookie_token)
        client._uiagent_csrf_token = session.csrf_token  # type: ignore[attr-defined]
        return entered

    def authenticated_request(client: TestClient, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
        if method.upper() in {"POST", "PUT", "PATCH", "DELETE"} and url != "/api/v1/session/login":
            headers = dict(kwargs.pop("headers", {}) or {})
            token = getattr(client, "_uiagent_csrf_token", None)
            if token:
                headers.setdefault("X-CSRF-Token", token)
            if str(url).endswith("/stats/clear"):
                headers.setdefault("Idempotency-Key", "00000000-0000-4000-8000-000000000001")
            kwargs["headers"] = headers
        return original_request(client, method, url, *args, **kwargs)

    monkeypatch.setattr(TestClient, "__enter__", authenticated_enter)
    monkeypatch.setattr(TestClient, "request", authenticated_request)
