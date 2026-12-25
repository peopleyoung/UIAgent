from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Literal

Role = Literal["operator", "designer", "admin"]
SESSION_COOKIE = "uiagent_session"
SESSION_TTL = timedelta(hours=8)


@dataclass(frozen=True, slots=True)
class Session:
    session_id: str
    cookie_token: str
    csrf_token: str
    bearer_token: str
    role: Role
    expires_at: datetime


class SessionManager:
    def __init__(self, max_sessions: int = 1024) -> None:
        self._sessions: dict[str, Session] = {}
        self._cookies: dict[str, str] = {}
        self._bearers: dict[str, str] = {}
        self._max_sessions = max(1, max_sessions)
        self._lock = Lock()

    @staticmethod
    def _role(value: str) -> Role:
        if value not in {"operator", "designer", "admin"}:
            raise ValueError("invalid role")
        return value  # type: ignore[return-value]

    def _prune_expired(self, now: datetime) -> None:
        expired = [item for item in self._sessions.values() if item.expires_at <= now]
        for item in expired:
            self._remove(item)

    def create(self, role: str = "operator") -> Session:
        now = datetime.now(UTC)
        session = Session(secrets.token_urlsafe(24), secrets.token_urlsafe(32), secrets.token_urlsafe(24), secrets.token_urlsafe(32), self._role(role), now + SESSION_TTL)
        with self._lock:
            self._prune_expired(now)
            while len(self._sessions) >= self._max_sessions:
                oldest = next(iter(self._sessions.values()))
                self._remove(oldest)
            self._sessions[session.session_id] = session
            self._cookies[session.cookie_token] = session.session_id
            self._bearers[session.bearer_token] = session.session_id
        return session

    def get(self, cookie_token: str | None) -> Session | None:
        if not cookie_token:
            return None
        now = datetime.now(UTC)
        with self._lock:
            self._prune_expired(now)
            session_id = self._cookies.get(cookie_token)
            if session_id is None:
                return None
            session = self._sessions.get(session_id)
            if session is None or session.expires_at <= now:
                if session is not None:
                    self._remove(session)
                return None
            return session

    def by_bearer(self, token: str | None) -> Session | None:
        if not token:
            return None
        now = datetime.now(UTC)
        with self._lock:
            self._prune_expired(now)
            session_id = self._bearers.get(token)
            if session_id is None:
                return None
            session = self._sessions.get(session_id)
            if session is None or session.expires_at <= now:
                if session is not None:
                    self._remove(session)
                return None
            return session

    def has(self, session_id: str) -> bool:
        now = datetime.now(UTC)
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or session.expires_at <= now:
                if session is not None:
                    self._remove(session)
                return False
            return True

    def _remove(self, session: Session) -> None:
        self._sessions.pop(session.session_id, None)
        self._cookies.pop(session.cookie_token, None)
        self._bearers.pop(session.bearer_token, None)

    def revoke(self, session: Session) -> None:
        with self._lock:
            self._remove(session)

    def authenticate_login(self, username: str, password: str, requested_role: str | None = None) -> Session | None:
        # Production deployments supply their own verifier. The development verifier is opt-in
        # and compares against a process-local hash, never a source-controlled credential.
        expected_user = os.getenv("UIAGENT_DEV_USERNAME", "")
        expected_hash = os.getenv("UIAGENT_DEV_PASSWORD_SHA256", "")
        if not expected_user or not expected_hash:
            return None
        allowed_roles = {
            item.strip()
            for item in os.getenv("UIAGENT_DEV_ALLOWED_ROLES", "operator").split(",")
            if item.strip() in {"operator", "designer", "admin"}
        }
        role = requested_role or "operator"
        if role not in allowed_roles:
            return None
        actual = hashlib.sha256(password.encode()).hexdigest()
        if not hmac.compare_digest(username, expected_user) or not hmac.compare_digest(actual, expected_hash):
            return None
        return self.create(role)

    @staticmethod
    def public(session: Session) -> dict[str, object]:
        return {"sessionId": session.session_id, "csrfToken": session.csrf_token, "expiresAt": session.expires_at.isoformat(), "role": session.role}

    @staticmethod
    def bearer_response(session: Session) -> dict[str, object]:
        return {**SessionManager.public(session), "accessToken": session.bearer_token}
