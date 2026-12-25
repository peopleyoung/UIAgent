from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .parser import Scheme

_INITIALIZE_LOCK = threading.Lock()
_INITIALIZED: dict[Path, tuple[int, int]] = {}


class SchemeRegistryStore:
    """Persist the active imported project and its document association."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        with _INITIALIZE_LOCK:
            if self.path.exists():
                stat = self.path.stat()
                if _INITIALIZED.get(self.path) == (stat.st_dev, stat.st_ino):
                    return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA synchronous=NORMAL")
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schemes (
                        scheme_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        metadata TEXT NOT NULL,
                        document_id TEXT,
                        source_filename TEXT NOT NULL,
                        source_sha256 TEXT NOT NULL,
                        source BLOB NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        active INTEGER NOT NULL CHECK(active IN (0, 1))
                    )
                    """
                )
                connection.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_schemes_active ON schemes(active) WHERE active=1"
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            finally:
                connection.close()
            stat = self.path.stat()
            _INITIALIZED[self.path] = (stat.st_dev, stat.st_ino)

    @contextmanager
    def connection(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        self._ensure_initialized()
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            if immediate:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            if connection.in_transaction:
                connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def save_active(
        self,
        scheme: Scheme,
        *,
        source_filename: str,
        document_id: str | None = None,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        name = str(scheme.project.get("name", ""))[:200]
        metadata = {
            "schemaVersion": scheme.raw.get("schemaVersion"),
            "counts": scheme.counts(),
            "flowIds": [str(flow.get("id", "")) for flow in scheme.flows],
            "triggerIds": [
                str(trigger.get("id", ""))
                for trigger in scheme.project.get("communicationTriggers", [])
            ],
        }
        with self.connection(immediate=True) as connection:
            connection.execute("UPDATE schemes SET active=0 WHERE active=1")
            current = connection.execute(
                "SELECT created_at FROM schemes WHERE scheme_id=?", (scheme.scheme_id,)
            ).fetchone()
            created_at = str(current["created_at"]) if current else now
            connection.execute(
                """
                INSERT INTO schemes (
                    scheme_id, name, metadata, document_id, source_filename,
                    source_sha256, source, created_at, updated_at, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(scheme_id) DO UPDATE SET
                    name=excluded.name,
                    metadata=excluded.metadata,
                    document_id=excluded.document_id,
                    source_filename=excluded.source_filename,
                    source_sha256=excluded.source_sha256,
                    source=excluded.source,
                    updated_at=excluded.updated_at,
                    active=1
                """,
                (
                    scheme.scheme_id,
                    name,
                    json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                    document_id,
                    Path(source_filename).name[:255] or "import.improject",
                    scheme.source_sha256,
                    sqlite3.Binary(scheme.source_bytes),
                    created_at,
                    now,
                ),
            )

    def active(self) -> dict[str, Any] | None:
        with self.connection() as connection:
            row = connection.execute("SELECT * FROM schemes WHERE active=1").fetchone()
        if row is None:
            return None
        return {
            "schemeId": str(row["scheme_id"]),
            "name": str(row["name"]),
            "metadata": json.loads(str(row["metadata"])),
            "documentId": str(row["document_id"]) if row["document_id"] is not None else None,
            "sourceFilename": str(row["source_filename"]),
            "sourceSha256": str(row["source_sha256"]),
            "source": bytes(row["source"]),
        }

    def bind_document(self, scheme_id: str, document_id: str) -> None:
        with self.connection(immediate=True) as connection:
            connection.execute(
                "UPDATE schemes SET document_id=?, updated_at=? WHERE scheme_id=?",
                (document_id, datetime.now(UTC).isoformat(), scheme_id),
            )

    def delete(self, scheme_id: str) -> None:
        with self.connection(immediate=True) as connection:
            connection.execute("DELETE FROM schemes WHERE scheme_id=?", (scheme_id,))


__all__ = ["SchemeRegistryStore"]
