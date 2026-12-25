from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Literal

Role = Literal["admin", "operator"]
SESSION_COOKIE = "uiagent_session"
SESSION_TTL = timedelta(hours=8)
_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_ROLES = frozenset({"admin", "operator"})
_LOGGER = logging.getLogger(__name__)


def default_data_dir() -> Path:
    configured = os.environ.get("UIAGENT_DATA_DIR", "").strip()
    if configured:
        return Path(configured)
    return Path.home() / ".local" / "share" / "uiagent"


def normalize_username(value: str) -> str:
    username = value.strip().casefold()
    if not _USERNAME_RE.fullmatch(username):
        raise ValueError("username must contain 1 to 64 letters, digits, dots, dashes, or underscores")
    return username


def normalize_display_name(value: str, fallback: str) -> str:
    display_name = value.strip() or fallback
    if not 1 <= len(display_name) <= 120:
        raise ValueError("display name must contain 1 to 120 characters")
    return display_name


def _password_hash(password: str) -> str:
    if not isinstance(password, str) or not 1 <= len(password) <= 1024:
        raise ValueError("password must contain 1 to 1024 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


_DUMMY_PASSWORD_HASH = _password_hash(secrets.token_urlsafe(32))


def _legacy_hash(value: str) -> str:
    raw = value.strip().casefold()
    if raw.startswith(("sha256:", "sha256$")):
        raw = raw[7:]
    if not re.fullmatch(r"[0-9a-f]{64}", raw):
        raise ValueError("legacy password hash must be a 64-character SHA-256 digest")
    return f"sha256${raw}"


def _verify_password(password: str, stored: str) -> tuple[bool, bool]:
    if stored.startswith("scrypt$"):
        try:
            _, n, r, p, salt_hex, digest_hex = stored.split("$", 5)
            actual = hashlib.scrypt(
                password.encode("utf-8"),
                salt=bytes.fromhex(salt_hex),
                n=int(n),
                r=int(r),
                p=int(p),
            )
            return hmac.compare_digest(actual.hex(), digest_hex), False
        except (ValueError, TypeError):
            return False, False
    if stored.startswith("sha256$"):
        expected = stored[7:]
        actual_hex = hashlib.sha256(password.encode("utf-8")).hexdigest()
        return hmac.compare_digest(actual_hex, expected), True
    return False, False


@dataclass(frozen=True, slots=True)
class Account:
    id: int
    username: str
    display_name: str
    role: Role
    password_hash: str
    enabled: bool
    is_bootstrap: bool
    created_at: str
    updated_at: str
    last_login_at: str | None

    def public(self) -> dict[str, object]:
        return {
            "id": self.id,
            "username": self.username,
            "displayName": self.display_name,
            "role": self.role,
            "enabled": self.enabled,
            "isBootstrap": self.is_bootstrap,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "lastLoginAt": self.last_login_at,
        }


class AccountStore:
    """Persistent account and password adapter."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = Lock()

    @property
    def path(self) -> Path:
        return self._path or (default_data_dir() / "accounts.sqlite3")

    def _connection(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        with self._lock, self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    display_name TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('admin', 'operator')),
                    password_hash TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                    is_bootstrap INTEGER NOT NULL DEFAULT 0 CHECK (is_bootstrap IN (0, 1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_login_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_accounts_role_enabled ON accounts(role, enabled);
                """
            )
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _from_row(row: sqlite3.Row) -> Account:
        raw_role = str(row["role"])
        if raw_role == "admin":
            role: Role = "admin"
        elif raw_role == "operator":
            role = "operator"
        else:
            raise ValueError("invalid role in account database")
        return Account(
            id=int(row["id"]),
            username=str(row["username"]),
            display_name=str(row["display_name"]),
            role=role,
            password_hash=str(row["password_hash"]),
            enabled=bool(row["enabled"]),
            is_bootstrap=bool(row["is_bootstrap"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_login_at=str(row["last_login_at"]) if row["last_login_at"] is not None else None,
        )

    def ensure_bootstrap(self) -> Account | None:
        self.initialize()
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM accounts WHERE role = 'admin' AND enabled = 1 LIMIT 1").fetchone()
            if row is not None:
                connection.commit()
                return self._from_row(row)

            username = os.environ.get("UIAGENT_ADMIN_USERNAME", "").strip()
            password = os.environ.get("UIAGENT_ADMIN_PASSWORD", "")
            password_sha = os.environ.get("UIAGENT_ADMIN_PASSWORD_SHA256", "").strip()
            admin_values = (username, password, password_sha, os.environ.get("UIAGENT_ADMIN_DISPLAY_NAME", "").strip())
            if not any(admin_values):
                connection.rollback()
                message = "no enabled administrator exists; configure UIAGENT_ADMIN_USERNAME and exactly one password source"
                _LOGGER.error(message)
                raise RuntimeError(message)
            if not username or bool(password) == bool(password_sha):
                connection.rollback()
                message = "administrator bootstrap is incomplete; set a username and exactly one of UIAGENT_ADMIN_PASSWORD or UIAGENT_ADMIN_PASSWORD_SHA256"
                _LOGGER.error(message)
                raise RuntimeError(message)
            try:
                canonical = normalize_username(username)
                stored_hash = _password_hash(password) if password else _legacy_hash(password_sha)
                display_name = normalize_display_name(os.environ.get("UIAGENT_ADMIN_DISPLAY_NAME", ""), canonical)
            except ValueError as exc:
                connection.rollback()
                message = "administrator bootstrap configuration is invalid"
                _LOGGER.error(message)
                raise RuntimeError(message) from exc

            existing = connection.execute("SELECT * FROM accounts WHERE username = ?", (canonical,)).fetchone()
            if existing is not None and str(existing["role"]) != "admin":
                connection.rollback()
                message = "administrator bootstrap username conflicts with an existing non-admin account"
                _LOGGER.error(message)
                raise RuntimeError(message)
            now = self._now()
            if existing is None:
                connection.execute(
                    """
                    INSERT INTO accounts
                        (username, display_name, role, password_hash, enabled, is_bootstrap, created_at, updated_at)
                    VALUES (?, ?, 'admin', ?, 1, 1, ?, ?)
                    """,
                    (canonical, display_name, stored_hash, now, now),
                )
            else:
                connection.execute(
                    "UPDATE accounts SET display_name = ?, password_hash = ?, enabled = 1, updated_at = ? WHERE id = ?",
                    (display_name, stored_hash, now, int(existing["id"])),
                )
            inserted = connection.execute("SELECT * FROM accounts WHERE username = ?", (canonical,)).fetchone()
            connection.commit()
            return self._from_row(inserted) if inserted is not None else None

    def get(self, account_id: int) -> Account | None:
        self.initialize()
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            return self._from_row(row) if row is not None else None

    def get_by_username(self, username: str) -> Account | None:
        try:
            canonical = normalize_username(username)
        except ValueError:
            return None
        self.initialize()
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM accounts WHERE username = ?", (canonical,)).fetchone()
            return self._from_row(row) if row is not None else None

    def list(self) -> list[Account]:
        self.initialize()
        with self._connection() as connection:
            return [self._from_row(row) for row in connection.execute("SELECT * FROM accounts ORDER BY id")]

    def authenticate(self, username: str, password: str) -> Account | None:
        self.initialize()
        try:
            canonical = normalize_username(username)
        except ValueError:
            _verify_password(password, _DUMMY_PASSWORD_HASH)
            return None
        now = self._now()
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM accounts WHERE username = ?", (canonical,)).fetchone()
            if row is None:
                _verify_password(password, _DUMMY_PASSWORD_HASH)
                connection.rollback()
                return None
            account = self._from_row(row)
            valid, legacy = _verify_password(password, account.password_hash)
            if not account.enabled or not valid:
                connection.rollback()
                return None
            if legacy:
                connection.execute(
                    "UPDATE accounts SET password_hash = ?, last_login_at = ?, updated_at = ? WHERE id = ?",
                    (_password_hash(password), now, now, account.id),
                )
            else:
                connection.execute("UPDATE accounts SET last_login_at = ? WHERE id = ?", (now, account.id))
            updated = connection.execute("SELECT * FROM accounts WHERE id = ?", (account.id,)).fetchone()
            connection.commit()
            return self._from_row(updated) if updated is not None else None

    def create(self, username: str, display_name: str, role: str, password: str) -> Account:
        canonical = normalize_username(username)
        if role not in _ROLES:
            raise ValueError("role must be admin or operator")
        display = normalize_display_name(display_name, canonical)
        password_hash = _password_hash(password)
        now = self._now()
        self.initialize()
        try:
            with self._lock, self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """
                    INSERT INTO accounts
                        (username, display_name, role, password_hash, enabled, is_bootstrap, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 1, 0, ?, ?)
                    """,
                    (canonical, display, role, password_hash, now, now),
                )
                row = connection.execute("SELECT * FROM accounts WHERE username = ?", (canonical,)).fetchone()
                connection.commit()
                if row is None:
                    raise ValueError("account creation failed")
                return self._from_row(row)
        except sqlite3.IntegrityError as exc:
            raise ValueError("username already exists") from exc

    def update(
        self,
        account_id: int,
        *,
        display_name: str | None = None,
        role: str | None = None,
        enabled: bool | None = None,
        password: str | None = None,
    ) -> tuple[Account, bool]:
        self.initialize()
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                connection.rollback()
                raise KeyError("account not found")
            current = self._from_row(row)
            next_role = role if role is not None else current.role
            if next_role not in _ROLES:
                connection.rollback()
                raise ValueError("role must be admin or operator")
            next_enabled = current.enabled if enabled is None else enabled
            if current.role == "admin" and current.enabled and (next_role != "admin" or not next_enabled):
                count = int(connection.execute("SELECT COUNT(*) FROM accounts WHERE role = 'admin' AND enabled = 1").fetchone()[0])
                if count <= 1:
                    connection.rollback()
                    raise ValueError("cannot disable or demote the last enabled administrator")
            next_display = normalize_display_name(display_name or current.display_name, current.username)
            now = self._now()
            fields = ["display_name = ?", "role = ?", "enabled = ?", "updated_at = ?"]
            values: list[object] = [next_display, next_role, int(next_enabled), now]
            if password is not None:
                fields.append("password_hash = ?")
                values.append(_password_hash(password))
            values.append(account_id)
            connection.execute(f"UPDATE accounts SET {', '.join(fields)} WHERE id = ?", values)
            updated = connection.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            connection.commit()
            if updated is None:
                raise KeyError("account not found")
            return self._from_row(updated), password is not None or current.role != next_role or current.enabled != next_enabled

    def delete(self, account_id: int) -> Account:
        self.initialize()
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                connection.rollback()
                raise KeyError("account not found")
            account = self._from_row(row)
            if account.role == "admin" and account.enabled:
                count = int(connection.execute("SELECT COUNT(*) FROM accounts WHERE role = 'admin' AND enabled = 1").fetchone()[0])
                if count <= 1:
                    connection.rollback()
                    raise ValueError("cannot delete the last enabled administrator")
            connection.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            connection.commit()
            return account


@dataclass(frozen=True, slots=True)
class Session:
    session_id: str
    cookie_token: str
    csrf_token: str
    bearer_token: str
    role: Role
    expires_at: datetime
    account_id: int | None = None
    username: str = ""
    display_name: str = ""
    credential_version: str | None = None


class SessionManager:
    def __init__(self, max_sessions: int = 1024, account_store: AccountStore | None = None) -> None:
        self._sessions: dict[str, Session] = {}
        self._cookies: dict[str, str] = {}
        self._bearers: dict[str, str] = {}
        self._max_sessions = max(1, max_sessions)
        self._lock = Lock()
        self.accounts = account_store or AccountStore()

    def initialize(self) -> None:
        self.accounts.ensure_bootstrap()

    @staticmethod
    def _role(value: str) -> Role:
        if value not in _ROLES:
            raise ValueError("invalid role")
        return value  # type: ignore[return-value]

    def _prune_expired(self, now: datetime) -> None:
        for item in [session for session in self._sessions.values() if session.expires_at <= now]:
            self._remove(item)

    def _account_session_is_valid(self, session: Session) -> bool:
        if session.account_id is None:
            return True
        account = self.accounts.get(session.account_id)
        if account is None or not account.enabled or account.role != session.role:
            return False
        current_version = hashlib.sha256(account.password_hash.encode("utf-8")).hexdigest()
        return session.credential_version == current_version

    def create(self, role: str = "operator", username: str = "", *, account: Account | None = None) -> Session:
        now = datetime.now(UTC)
        checked_role = self._role(role)
        account = account or (self.accounts.get_by_username(username) if username else None)
        if account is not None and (not account.enabled or account.role != checked_role):
            raise ValueError("account is not available for this session")
        session = Session(
            secrets.token_urlsafe(24), secrets.token_urlsafe(32), secrets.token_urlsafe(24), secrets.token_urlsafe(32),
            checked_role, now + SESSION_TTL, account.id if account else None,
            account.username if account else (username or f"test-{checked_role}"),
            account.display_name if account else (username or checked_role),
            hashlib.sha256(account.password_hash.encode("utf-8")).hexdigest() if account else None,
        )
        with self._lock:
            self._prune_expired(now)
            while len(self._sessions) >= self._max_sessions:
                self._remove(next(iter(self._sessions.values())))
            self._sessions[session.session_id] = session
            self._cookies[session.cookie_token] = session.session_id
            self._bearers[session.bearer_token] = session.session_id
        return session

    def _get(self, token: str | None, mapping: dict[str, str]) -> Session | None:
        if not token:
            return None
        now = datetime.now(UTC)
        with self._lock:
            self._prune_expired(now)
            session_id = mapping.get(token)
            session = self._sessions.get(session_id) if session_id else None
            if session is None or session.expires_at <= now:
                if session is not None:
                    self._remove(session)
                return None
            if not self._account_session_is_valid(session):
                self._remove(session)
                return None
            return session

    def get(self, cookie_token: str | None) -> Session | None:
        return self._get(cookie_token, self._cookies)

    def by_bearer(self, token: str | None) -> Session | None:
        return self._get(token, self._bearers)

    def has(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        return session is not None and self.get(session.cookie_token) is not None

    def revoke(self, session: Session) -> None:
        with self._lock:
            self._remove(session)

    def revoke_account(self, account_id: int) -> list[Session]:
        with self._lock:
            found = [item for item in self._sessions.values() if item.account_id == account_id]
            for session in found:
                self._remove(session)
            return found

    def authenticate_login(self, username: str, password: str, requested_role: str | None = None) -> Session | None:
        del requested_role
        account = self.accounts.authenticate(username, password)
        if account is None:
            return None
        return self.create(account.role, account.username, account=account)

    def _remove(self, session: Session) -> None:
        self._sessions.pop(session.session_id, None)
        self._cookies.pop(session.cookie_token, None)
        self._bearers.pop(session.bearer_token, None)

    @staticmethod
    def public(session: Session) -> dict[str, object]:
        return {
            "username": session.username, "displayName": session.display_name, "role": session.role,
            "sessionId": session.session_id, "csrfToken": session.csrf_token, "expiresAt": session.expires_at.isoformat(),
        }

    @staticmethod
    def bearer_response(session: Session) -> dict[str, object]:
        return {**SessionManager.public(session), "accessToken": session.bearer_token}
