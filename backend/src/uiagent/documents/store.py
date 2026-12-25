from __future__ import annotations

import builtins
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: dict[Path, tuple[int, int]] = {}

_DEFAULT_MESSAGES: dict[str, str] = {
    "DOCUMENT_NOT_FOUND": "document not found",
    "VERSION_NOT_FOUND": "document version not found",
    "DOCUMENT_TOO_LARGE": "document exceeds 5 MiB limit",
    "REVISION_CONFLICT": "document revision conflict",
    "SCHEME_MISMATCH": "document belongs to a different scheme",
    "SCHEME_REVISION_CONFLICT": "scheme revision conflict",
    "IF_MATCH_REQUIRED": "If-Match header with integer revision is required",
    "DOCUMENT_ID_MISMATCH": "documentId in path does not match bindingSpec.documentId",
    "ROLLBACK_SCHEMA": "rollback payload requires integer targetRevision and expectedRevision >= 1",
    "TEMPLATE_FILE_REQUIRED": "multipart upload field 'file' with .imui.json suffix is required",
    "TEMPLATE_TOO_LARGE": "template exceeds 5 MiB limit",
    "TEMPLATE_SOURCE_MISMATCH": "template does not match target scheme",
    "TEMPLATE_INVALID": "template file is invalid",
    "INVALID_TEMPLATE_ID": "templateId must be a valid UUID",
    "INVALID_CURSOR": "invalid pagination cursor",
    "INVALID_LIMIT": "limit must be between 1 and 200",
    "NON_FINITE_NUMBER": "NaN and Infinity are not allowed",
}


class StoreError(ValueError):
    def __init__(self, status: int, code: str, message: str | None = None) -> None:
        resolved = message or _DEFAULT_MESSAGES.get(code, code.lower().replace("_", " "))
        super().__init__(resolved)
        self.status = status
        self.code = code
        self.message = resolved


class DocumentStore:
    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        with _INIT_LOCK:
            if self.path.exists():
                st = self.path.stat()
                if _INITIALIZED_DBS.get(self.path) == (st.st_dev, st.st_ino):
                    return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS documents (
                        id TEXT PRIMARY KEY,
                        scheme_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        revision INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS versions (
                        document_id TEXT NOT NULL REFERENCES documents(id),
                        revision INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        bytes INTEGER NOT NULL,
                        operator TEXT NOT NULL DEFAULT 'local',
                        summary TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY(document_id, revision)
                    )
                    """
                )
                cols = {row[1] for row in conn.execute("PRAGMA table_info(versions)")}
                if "operator" not in cols:
                    conn.execute("ALTER TABLE versions ADD COLUMN operator TEXT NOT NULL DEFAULT 'local'")
                if "summary" not in cols:
                    conn.execute("ALTER TABLE versions ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_scheme ON documents(scheme_id, id)")
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
            st = self.path.stat()
            _INITIALIZED_DBS[self.path] = (st.st_dev, st.st_ino)

    @contextmanager
    def connection(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        self._ensure_initialized()
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            if immediate:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    @staticmethod
    def _validate_limit(limit: int) -> int:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise StoreError(422, "INVALID_LIMIT")
        return limit

    def list_page(
        self,
        scheme_id: str,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[builtins.list[dict[str, Any]], str | None]:
        page_limit = self._validate_limit(limit)
        with self.connection() as c:
            if cursor:
                rows = c.execute(
                    "SELECT id, name, revision FROM documents WHERE scheme_id=? AND id>? ORDER BY id ASC LIMIT ?",
                    (scheme_id, cursor, page_limit + 1),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT id, name, revision FROM documents WHERE scheme_id=? ORDER BY id ASC LIMIT ?",
                    (scheme_id, page_limit + 1),
                ).fetchall()
        has_more = len(rows) > page_limit
        page = rows[:page_limit]
        items = [{"documentId": r["id"], "name": r["name"], "revision": r["revision"]} for r in page]
        next_cursor = str(page[-1]["id"]) if has_more and page else None
        return items, next_cursor

    def list(self, scheme_id: str) -> builtins.list[dict[str, Any]]:
        items, _ = self.list_page(scheme_id, limit=200)
        return items

    def list_scheme_ids(self) -> builtins.list[str]:
        with self.connection() as c:
            rows = c.execute("SELECT DISTINCT scheme_id FROM documents ORDER BY scheme_id").fetchall()
        return [str(row["scheme_id"]) for row in rows]

    def get(self, document_id: str, revision: int | None = None) -> dict[str, Any]:
        with self.connection() as c:
            return self._get_in_tx(c, document_id, revision)

    @staticmethod
    def _get_in_tx(c: sqlite3.Connection, document_id: str, revision: int | None = None) -> dict[str, Any]:
        current = c.execute("SELECT revision FROM documents WHERE id=?", (document_id,)).fetchone()
        if current is None:
            raise StoreError(404, "DOCUMENT_NOT_FOUND")
        target_rev = revision if revision is not None else current["revision"]
        row = c.execute(
            "SELECT payload, revision FROM versions WHERE document_id=? AND revision=?",
            (document_id, target_rev),
        ).fetchone()
        if row is None:
            raise StoreError(404, "VERSION_NOT_FOUND")
        return {**json.loads(row["payload"]), "documentId": document_id, "documentRevision": row["revision"], "revision": row["revision"]}

    @staticmethod
    def _pack_payload(payload: dict[str, Any]) -> tuple[str, int]:
        try:
            packed = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except ValueError as exc:
            raise StoreError(422, "NON_FINITE_NUMBER") from exc
        size = len(packed.encode())
        if size > 5 * 1024 * 1024:
            raise StoreError(413, "DOCUMENT_TOO_LARGE")
        return packed, size

    @staticmethod
    def _prune_retention(c: sqlite3.Connection, scheme_id: str) -> None:
        # Retention is per scheme. Current snapshots are always protected.
        rows = c.execute(
            """
            SELECT v.document_id, v.revision, v.bytes, d.revision AS current
            FROM versions v
            JOIN documents d ON d.id = v.document_id
            WHERE d.scheme_id = ?
            ORDER BY v.created_at DESC, v.revision DESC
            """,
            (scheme_id,),
        ).fetchall()
        retained_bytes = 0
        for i, row in enumerate(rows):
            retained_bytes += row["bytes"]
            if (i >= 100 or retained_bytes > 50 * 1024 * 1024) and row["revision"] != row["current"]:
                c.execute(
                    "DELETE FROM versions WHERE document_id=? AND revision=?",
                    (row["document_id"], row["revision"]),
                )

    def _write_in_tx(
        self,
        c: sqlite3.Connection,
        payload: dict[str, Any],
        expected: int | None,
        *,
        upsert: bool = False,
        operator: str = "local",
        summary: str = "",
    ) -> dict[str, Any]:
        document_id = payload["bindingSpec"]["documentId"]
        packed, size = self._pack_payload(payload)
        current = c.execute("SELECT revision, scheme_id FROM documents WHERE id=?", (document_id,)).fetchone()
        if current is None:
            if not upsert and expected is not None:
                raise StoreError(404, "DOCUMENT_NOT_FOUND")
            revision = 1
            c.execute(
                "INSERT INTO documents (id, scheme_id, name, revision) VALUES (?, ?, ?, ?)",
                (document_id, payload["schemeId"], payload["name"], revision),
            )
        else:
            if current["scheme_id"] != payload["schemeId"]:
                raise StoreError(422, "SCHEME_MISMATCH")
            if upsert:
                revision = int(current["revision"]) + 1
            else:
                if expected is None or current["revision"] != expected:
                    raise StoreError(409, "REVISION_CONFLICT")
                revision = expected + 1
            c.execute(
                "UPDATE documents SET revision=?, name=? WHERE id=?",
                (revision, payload["name"], document_id),
            )
        c.execute(
            "INSERT INTO versions (document_id, revision, created_at, payload, bytes, operator, summary) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (document_id, revision, datetime.now(UTC).isoformat(), packed, size, operator[:64] or "local", summary[:200]),
        )
        self._prune_retention(c, payload["schemeId"])
        return {"documentId": document_id, "revision": revision, "validation": {"valid": True, "stages": 4}}

    def save(
        self,
        payload: dict[str, Any],
        expected: int | None = None,
        *,
        operator: str = "local",
        summary: str = "",
    ) -> dict[str, Any]:
        with self.connection(immediate=True) as c:
            return self._write_in_tx(c, payload, expected, upsert=False, operator=operator, summary=summary)

    def save_or_update(
        self,
        payload: dict[str, Any],
        *,
        operator: str = "local",
        summary: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        with self.connection(immediate=True) as c:
            result = self._write_in_tx(c, payload, None, upsert=True, operator=operator, summary=summary)
            doc = self._get_in_tx(c, result["documentId"], result["revision"])
            return result, doc

    def versions_page(
        self,
        document_id: str,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[builtins.list[dict[str, Any]], str | None]:
        page_limit = self._validate_limit(limit)
        cursor_rev: int | None = None
        if cursor is not None and cursor != "":
            if not cursor.isdigit():
                raise StoreError(422, "INVALID_CURSOR")
            cursor_rev = int(cursor)
        with self.connection() as c:
            current = c.execute("SELECT revision FROM documents WHERE id=?", (document_id,)).fetchone()
            if current is None:
                raise StoreError(404, "DOCUMENT_NOT_FOUND")
            if cursor_rev is not None:
                rows = c.execute(
                    "SELECT revision, created_at, bytes, operator, summary FROM versions WHERE document_id=? AND revision<? ORDER BY revision DESC LIMIT ?",
                    (document_id, cursor_rev, page_limit + 1),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT revision, created_at, bytes, operator, summary FROM versions WHERE document_id=? ORDER BY revision DESC LIMIT ?",
                    (document_id, page_limit + 1),
                ).fetchall()
        has_more = len(rows) > page_limit
        page = rows[:page_limit]
        items = [
            {
                "revision": r["revision"],
                "createdAt": r["created_at"],
                "bytes": r["bytes"],
                "operator": r["operator"],
                "summary": r["summary"],
            }
            for r in page
        ]
        next_cursor = str(page[-1]["revision"]) if has_more and page else None
        return items, next_cursor

    def versions(self, document_id: str) -> builtins.list[dict[str, Any]]:
        items, _ = self.versions_page(document_id, limit=200)
        return items

    def rollback(
        self,
        document_id: str,
        target: int,
        expected: int,
        *,
        validate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        operator: str = "local",
        summary: str = "",
    ) -> dict[str, Any]:
        with self.connection(immediate=True) as c:
            payload = self._get_in_tx(c, document_id, target)
            for key in ("documentId", "documentRevision", "revision"):
                payload.pop(key, None)
            if validate_fn is not None:
                payload = validate_fn(payload)
            return self._write_in_tx(
                c,
                payload,
                expected,
                upsert=False,
                operator=operator,
                summary=summary or f"rollback to r{target}",
            )
