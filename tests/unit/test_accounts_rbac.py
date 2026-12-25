from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from uiagent import app as app_module
from uiagent.app import LoginRateLimiter
from uiagent.session import AccountStore, SessionManager


def test_bootstrap_uses_database_role_and_ignores_requested_role(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "Admin")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "admin")
    manager = SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3"))
    manager.initialize()

    session = manager.authenticate_login("admin", "admin", "operator")

    assert session is not None
    assert session.role == "admin"
    assert manager.accounts.list()[0].password_hash.startswith("scrypt$")
    assert "password" not in manager.public(session)


def test_legacy_sha256_import_is_marked_and_upgraded_on_login(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "admin")
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD_SHA256", hashlib.sha256(b"admin").hexdigest())
    manager = SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3"))
    manager.initialize()
    assert manager.accounts.list()[0].password_hash.startswith("sha256$")

    assert manager.authenticate_login("admin", "admin") is not None
    assert manager.accounts.list()[0].password_hash.startswith("scrypt$")


def test_legacy_dev_username_admin_does_not_infer_admin_role(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.delenv("UIAGENT_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD_SHA256", raising=False)
    monkeypatch.delenv("UIAGENT_ADMIN_DISPLAY_NAME", raising=False)
    monkeypatch.setenv("UIAGENT_DEV_USERNAME", "admin")
    monkeypatch.setenv("UIAGENT_DEV_PASSWORD_SHA256", hashlib.sha256(b"admin").hexdigest())
    monkeypatch.setenv("UIAGENT_DEV_ALLOWED_ROLES", "operator,admin")
    manager = SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3"))

    with pytest.raises(RuntimeError, match="no enabled administrator"):
        manager.initialize()

    assert "configure UIAGENT_ADMIN_USERNAME" in caplog.text
    assert manager.accounts.list() == []


def test_admin_username_without_password_does_not_fall_back_to_dev_credentials(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "root")
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD_SHA256", raising=False)
    monkeypatch.setenv("UIAGENT_DEV_USERNAME", "fallback")
    monkeypatch.setenv("UIAGENT_DEV_PASSWORD_SHA256", hashlib.sha256(b"dev-pass").hexdigest())
    manager = SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3"))

    with pytest.raises(RuntimeError, match="administrator bootstrap is incomplete"):
        manager.initialize()

    assert manager.accounts.list() == []


def test_admin_bootstrap_rejects_multiple_password_sources(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "root")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "plain-pass")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD_SHA256", hashlib.sha256(b"hashed-pass").hexdigest())
    manager = SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3"))

    with pytest.raises(RuntimeError, match="administrator bootstrap is incomplete"):
        manager.initialize()

    assert manager.accounts.list() == []


def test_disabled_admin_is_rebootstrapped_and_username_collision_is_explicit(tmp_path: Path, monkeypatch) -> None:
    store = AccountStore(tmp_path / "accounts.sqlite3")
    disabled = store.create("root", "Root", "admin", "old-pass")
    with store._connection() as connection:
        connection.execute("UPDATE accounts SET enabled = 0 WHERE id = ?", (disabled.id,))
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "root")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "new-pass")
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD_SHA256", raising=False)

    bootstrapped = store.ensure_bootstrap()

    assert bootstrapped is not None and bootstrapped.enabled and bootstrapped.role == "admin"
    assert store.authenticate("root", "new-pass") is not None

    collision_store = AccountStore(tmp_path / "collision.sqlite3")
    collision_store.create("same-name", "Operator", "operator", "operator-pass")
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "same-name")
    with pytest.raises(RuntimeError, match="conflicts with an existing non-admin account"):
        collision_store.ensure_bootstrap()
    assert collision_store.get_by_username("same-name") is not None
    assert collision_store.get_by_username("same-name").role == "operator"  # type: ignore[union-attr]


def test_existing_enabled_admin_needs_no_bootstrap_environment(tmp_path: Path, monkeypatch) -> None:
    store = AccountStore(tmp_path / "accounts.sqlite3")
    admin = store.create("root", "Root", "admin", "admin-pass")
    monkeypatch.delenv("UIAGENT_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("UIAGENT_ADMIN_PASSWORD_SHA256", raising=False)

    assert store.ensure_bootstrap() == admin


def test_disabled_admin_without_explicit_bootstrap_configuration_fails_startup(tmp_path: Path, monkeypatch, caplog) -> None:
    store = AccountStore(tmp_path / "accounts.sqlite3")
    account = store.create("root", "Root", "admin", "admin-pass")
    with store._connection() as connection:
        connection.execute("UPDATE accounts SET enabled = 0 WHERE id = ?", (account.id,))
    for name in (
        "UIAGENT_ADMIN_USERNAME", "UIAGENT_ADMIN_PASSWORD", "UIAGENT_ADMIN_PASSWORD_SHA256",
        "UIAGENT_ADMIN_DISPLAY_NAME", "UIAGENT_DEV_USERNAME", "UIAGENT_DEV_PASSWORD_SHA256",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(RuntimeError, match="no enabled administrator"):
        store.ensure_bootstrap()

    assert "no enabled administrator exists" in caplog.text
    assert store.get(account.id) is not None and not store.get(account.id).enabled  # type: ignore[union-attr]


def test_login_does_not_repeat_bootstrap_and_unknown_users_do_equal_hash_work(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "root")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "admin-pass")
    manager = SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3"))
    manager.initialize()
    calls: list[str] = []
    from uiagent import session as session_module

    original_verify = session_module._verify_password

    def observe(password: str, stored: str) -> tuple[bool, bool]:
        calls.append(stored.split("$", 1)[0])
        return original_verify(password, stored)

    monkeypatch.setattr(session_module, "_verify_password", observe)
    monkeypatch.setattr(manager.accounts, "ensure_bootstrap", lambda: (_ for _ in ()).throw(AssertionError("bootstrap repeated")))

    assert manager.authenticate_login("missing-user", "wrong-pass") is None
    assert manager.authenticate_login("root", "wrong-pass") is None
    assert calls == ["scrypt", "scrypt"]


def test_lifespan_bootstraps_once_and_login_endpoint_rate_limits(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "root")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "admin-pass")
    manager = SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3"))
    calls = 0
    original_bootstrap = manager.accounts.ensure_bootstrap

    def counted_bootstrap():
        nonlocal calls
        calls += 1
        return original_bootstrap()

    monkeypatch.setattr(manager.accounts, "ensure_bootstrap", counted_bootstrap)
    monkeypatch.setattr(app_module, "sessions", manager)
    monkeypatch.setattr(app_module, "login_rate_limiter", LoginRateLimiter(username_limit=2, ip_limit=10, window_seconds=60))

    with TestClient(app_module.app) as client:
        assert calls == 1
        first = client.post("/api/v1/session/login", json={"username": "root", "password": "wrong-pass"})
        second = client.post("/api/v1/session/login", json={"username": "root", "password": "wrong-pass"})
        limited = client.post("/api/v1/session/login", json={"username": "root", "password": "wrong-pass"})

    assert [first.status_code, second.status_code] == [401, 401]
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "LOGIN_RATE_LIMITED"
    assert int(limited.headers["retry-after"]) > 0
    assert calls == 1


def test_invalid_environment_gateway_is_visible_to_admin_without_secret_leak(monkeypatch, tmp_path: Path, caplog) -> None:
    secret = "unit-test-gateway-secret"
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "root")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "unit-admin-password")
    monkeypatch.setenv("UIAGENT_LLM_BASE_URL", "http://gateway.example/v1")
    monkeypatch.setenv("UIAGENT_LLM_MODEL", "unit-model")
    monkeypatch.setenv("UIAGENT_LLM_API_KEY", secret)
    monkeypatch.delenv("UIAGENT_LLM_ALLOWED_HOSTS", raising=False)
    manager = SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3"))
    monkeypatch.setattr(app_module, "sessions", manager)

    with TestClient(app_module.app) as client:
        session = manager.create("admin", "root")
        client.cookies.set(app_module.SESSION_COOKIE, session.cookie_token)
        response = client.get("/api/v1/agent/gateway/status")

    assert session.role == "admin"
    assert response.status_code == 200
    assert response.json()["configured"] is False
    assert response.json()["configError"]["code"] == "GATEWAY_SCHEME_DENIED"
    assert "UIAGENT_LLM_ALLOWED_HOSTS" in response.json()["configError"]["message"]
    assert secret not in response.text
    assert secret not in caplog.text


def test_last_enabled_admin_and_self_guards_are_transactional(tmp_path: Path) -> None:
    store = AccountStore(tmp_path / "accounts.sqlite3")
    first = store.create("admin", "Primary", "admin", "admin")
    operator = store.create("operator", "Operator", "operator", "operator")
    try:
        store.update(first.id, enabled=False)
    except ValueError as exc:
        assert "last enabled" in str(exc)
    else:
        raise AssertionError("last enabled admin was disabled")
    assert store.get(first.id) is not None and store.get(first.id).enabled is True  # type: ignore[union-attr]

    manager = SessionManager(account_store=store)
    current = manager.create("admin", "admin")
    assert current.account_id == first.id
    manager.revoke_account(operator.id)
    assert manager.get(current.cookie_token) is not None


def test_api_login_rbac_csrf_and_logout_cookie(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "admin")
    monkeypatch.delenv("UIAGENT_DEV_USERNAME", raising=False)
    monkeypatch.delenv("UIAGENT_DEV_PASSWORD_SHA256", raising=False)
    monkeypatch.setattr(app_module, "sessions", SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3")))

    with TestClient(app_module.app) as admin_client:
        assert admin_client.get("/api/v1/session").status_code == 401
        login = admin_client.post(
            "/api/v1/session/login",
            json={"username": "admin", "password": "admin", "role": "operator"},
        )
        assert login.status_code == 200
        admin_session = login.json()
        assert admin_session["role"] == "admin"
        assert admin_session["username"] == "admin"
        assert {"sessionId", "csrfToken", "expiresAt"} <= set(admin_session)
        csrf = admin_session["csrfToken"]

        with TestClient(app_module.app) as token_client:
            token_login = token_client.post("/api/v1/token", json={"username": "admin", "password": "admin", "role": "operator"})
            assert token_login.status_code == 200 and token_login.json()["role"] == "admin"

        assert admin_client.get("/api/v1/admin/users").status_code == 200
        listed = admin_client.get("/api/v1/admin/users").json()["items"]
        assert listed and listed[0]["role"] == "admin"
        assert all("password_hash" not in item and "passwordHash" not in item for item in listed)
        assert admin_client.get("/api/v1/schemes").status_code == 403
        assert admin_client.get("/api/v1/agent/gateway").status_code == 200
        assert admin_client.get("/api/v1/agent/gateway/status").status_code == 200

        created = admin_client.post(
            "/api/v1/admin/users",
            headers={"X-CSRF-Token": csrf},
            json={"username": "operator", "displayName": "Line Operator", "role": "operator", "password": "operator-pass"},
        )
        assert created.status_code == 201

        assert admin_client.post("/api/v1/session/logout").status_code == 403
        logged_out = admin_client.post("/api/v1/session/logout", headers={"X-CSRF-Token": csrf})
        assert logged_out.status_code == 204
        assert "uiagent_session=\"\"" in logged_out.headers.get("set-cookie", "")
        assert "Max-Age=0" in logged_out.headers.get("set-cookie", "")
        assert admin_client.get("/api/v1/session").status_code == 401

    with TestClient(app_module.app) as operator_client:
        login = operator_client.post(
            "/api/v1/session/login",
            json={"username": "operator", "password": "operator-pass", "role": "admin"},
        )
        assert login.status_code == 200
        assert login.json()["role"] == "operator"
        assert operator_client.get("/api/v1/schemes").status_code == 200
        assert operator_client.get("/api/v1/admin/users").status_code == 403
        assert operator_client.get("/api/v1/agent/gateway").status_code == 403
        assert operator_client.get("/api/v1/agent/gateway/status").status_code == 403
        operator_client.post("/api/v1/session/logout", headers={"X-CSRF-Token": login.json()["csrfToken"]})


def test_api_disable_and_password_reset_revoke_existing_sessions(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "admin")
    monkeypatch.delenv("UIAGENT_DEV_USERNAME", raising=False)
    monkeypatch.delenv("UIAGENT_DEV_PASSWORD_SHA256", raising=False)
    monkeypatch.setattr(app_module, "sessions", SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3")))

    with TestClient(app_module.app) as admin_client:
        admin_login = admin_client.post("/api/v1/session/login", json={"username": "admin", "password": "admin"}).json()
        admin_headers = {"X-CSRF-Token": admin_login["csrfToken"]}
        created = admin_client.post(
            "/api/v1/admin/users",
            headers=admin_headers,
            json={"username": "operator", "displayName": "Operator", "role": "operator", "password": "operator-pass"},
        ).json()
        operator_id = created["id"]

        with TestClient(app_module.app) as operator_client:
            operator_login = operator_client.post("/api/v1/session/login", json={"username": "operator", "password": "operator-pass"}).json()
            assert operator_client.get("/api/v1/session").status_code == 200
            from starlette.websockets import WebSocketDisconnect

            with operator_client.websocket_connect("/ws/v1/events", headers={"origin": "http://localhost:8188"}) as websocket:
                assert websocket.receive_json()["type"] == "welcome"
                # An isolated topic avoids replay events so the next frame after
                # revocation is the close handshake, independent of stream timing.
                websocket.send_json({"type": "subscribe", "topics": ["__test_silent__"]})
                disabled = admin_client.patch(
                    f"/api/v1/admin/users/{operator_id}",
                    headers=admin_headers,
                    json={"enabled": False},
                )
                assert disabled.status_code == 200
                with pytest.raises(WebSocketDisconnect) as disconnected:
                    websocket.receive_json()
                assert disconnected.value.code == 4401
                assert operator_client.get("/api/v1/session").status_code == 401
                assert operator_client.get("/api/v1/roles").status_code == 401

        assert admin_client.patch(
            f"/api/v1/admin/users/{operator_id}",
            headers=admin_headers,
            json={"enabled": True},
        ).status_code == 200

        with TestClient(app_module.app) as operator_client:
            operator_login = operator_client.post("/api/v1/session/login", json={"username": "operator", "password": "operator-pass"}).json()
            changed = admin_client.patch(
                f"/api/v1/admin/users/{operator_id}",
                headers=admin_headers,
                json={"password": "operator-pass-2"},
            )
            assert changed.status_code == 200
            assert operator_client.get("/api/v1/session").status_code == 401
            assert operator_login["role"] == "operator"

        with TestClient(app_module.app) as probe_client:
            assert probe_client.post("/api/v1/session/login", json={"username": "operator", "password": "operator-pass"}).status_code == 401
            fresh = probe_client.post("/api/v1/session/login", json={"username": "operator", "password": "operator-pass-2"})
            assert fresh.status_code == 200 and fresh.json()["role"] == "operator"
            assert operator_login["sessionId"] != fresh.json()["sessionId"]

        self_disable = admin_client.patch("/api/v1/admin/users/1", headers=admin_headers, json={"enabled": False})
        assert self_disable.status_code == 409
        self_delete = admin_client.delete("/api/v1/admin/users/1", headers=admin_headers)
        assert self_delete.status_code == 409


def test_gateway_status_exposes_testable_settings_without_api_key(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UIAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UIAGENT_START_TCP", "0")
    monkeypatch.setenv("UIAGENT_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("UIAGENT_ADMIN_PASSWORD", "admin")
    gateway_key = "sk-unit-test-do-not-return"
    monkeypatch.setenv("UIAGENT_LLM_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("UIAGENT_LLM_MODEL", "model-example")
    monkeypatch.setenv("UIAGENT_LLM_API_KEY", gateway_key)
    monkeypatch.setenv("UIAGENT_LLM_ALLOWED_HOSTS", "gateway.example,203.0.113.0/24")
    monkeypatch.setattr(app_module, "sessions", SessionManager(account_store=AccountStore(tmp_path / "accounts.sqlite3")))

    with TestClient(app_module.app) as client:
        login = client.post("/api/v1/session/login", json={"username": "admin", "password": "admin"})
        assert login.status_code == 200
        response = client.get("/api/v1/agent/gateway")
        assert response.status_code == 200
        payload = response.json()
        assert payload["baseUrl"] == "https://gateway.example/v1"
        assert payload["model"] == "model-example"
        assert payload["allowedHosts"] == ["gateway.example", "203.0.113.0/24"]
        assert payload["apiKeyConfigured"] is True
        assert gateway_key not in response.text
        assert "apiKey" not in payload and "password_hash" not in payload
