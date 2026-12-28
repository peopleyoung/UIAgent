"""SQLite 持久化层：方案、在线覆盖、看板与版本、全局变量、运行与节点结果。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schemes (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  source_name TEXT NOT NULL,
  imported_at REAL NOT NULL,
  size_bytes INTEGER NOT NULL,
  raw_json TEXT NOT NULL,
  diagnostics_json TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS param_overrides (
  scheme_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  param_key TEXT NOT NULL,
  value_json TEXT NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (scheme_id, node_id, param_key)
);
CREATE TABLE IF NOT EXISTS source_overrides (
  scheme_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  source_path TEXT NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (scheme_id, node_id)
);
CREATE TABLE IF NOT EXISTS boards (
  scheme_id TEXT PRIMARY KEY,
  draft_json TEXT,
  published_json TEXT,
  updated_at REAL NOT NULL,
  draft_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS board_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scheme_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  payload_json TEXT NOT NULL,
  note TEXT,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS board_draft_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scheme_id TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS globals (
  scheme_id TEXT NOT NULL,
  name TEXT NOT NULL,
  value_json TEXT NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (scheme_id, name)
);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  scheme_id TEXT NOT NULL,
  flow_id TEXT NOT NULL,
  status TEXT NOT NULL,
  trigger_json TEXT NOT NULL,
  started_at REAL NOT NULL,
  finished_at REAL,
  summary_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS node_results (
  scheme_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (scheme_id, node_id)
);
CREATE INDEX IF NOT EXISTS idx_board_versions ON board_versions (scheme_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_runs ON runs (scheme_id, started_at DESC);
"""


class Storage:
    RUNS_KEEP_DEFAULT = 10_000
    RUNS_PRUNE_EVERY = 500

    def __init__(self, db_path: Path, *, runs_keep: int = RUNS_KEEP_DEFAULT) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.runs_keep = max(1, int(runs_keep))
        self._runs_inserts = 0
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """老库补列：``boards.draft_revision`` 在首版 schema 里不存在。"""
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(boards)").fetchall()}
        if "draft_revision" not in columns:
            self._conn.execute("ALTER TABLE boards ADD COLUMN draft_revision INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ 方案

    def save_scheme(
        self,
        *,
        scheme_id: str,
        name: str,
        source_name: str,
        imported_at: float,
        size_bytes: int,
        raw: dict[str, Any],
        diagnostics: list[dict[str, Any]],
        activate: bool = True,
    ) -> None:
        with self._lock:
            if activate:
                self._conn.execute("UPDATE schemes SET active = 0")
            self._conn.execute(
                """
                INSERT INTO schemes (id, name, source_name, imported_at, size_bytes, raw_json, diagnostics_json, active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  name=excluded.name, source_name=excluded.source_name, imported_at=excluded.imported_at,
                  size_bytes=excluded.size_bytes, raw_json=excluded.raw_json,
                  diagnostics_json=excluded.diagnostics_json, active=excluded.active
                """,
                (
                    scheme_id,
                    name,
                    source_name,
                    imported_at,
                    size_bytes,
                    json.dumps(raw, ensure_ascii=False),
                    json.dumps(diagnostics, ensure_ascii=False),
                    1 if activate else 0,
                ),
            )
            self._conn.commit()

    def set_active_scheme(self, scheme_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE schemes SET active = 0")
            self._conn.execute("UPDATE schemes SET active = 1 WHERE id = ?", (scheme_id,))
            self._conn.commit()

    def load_scheme(self, scheme_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone()
        return _scheme_row(row) if row else None

    def load_active_scheme(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM schemes WHERE active = 1 ORDER BY imported_at DESC LIMIT 1"
            ).fetchone()
        return _scheme_row(row) if row else None

    def list_schemes(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, source_name, imported_at, size_bytes, active FROM schemes ORDER BY imported_at DESC"
            ).fetchall()
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "sourceName": row["source_name"],
                "importedAt": row["imported_at"],
                "sizeBytes": row["size_bytes"],
                "active": bool(row["active"]),
            }
            for row in rows
        ]

    # ------------------------------------------------------------------ 在线覆盖

    def get_param_overrides(self, scheme_id: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT node_id, param_key, value_json FROM param_overrides WHERE scheme_id = ?", (scheme_id,)
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            out.setdefault(row["node_id"], {})[row["param_key"]] = json.loads(row["value_json"])
        return out

    def set_param_overrides(self, scheme_id: str, node_id: str, values: dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            for key, value in values.items():
                self._conn.execute(
                    """
                    INSERT INTO param_overrides (scheme_id, node_id, param_key, value_json, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(scheme_id, node_id, param_key) DO UPDATE SET
                      value_json=excluded.value_json, updated_at=excluded.updated_at
                    """,
                    (scheme_id, node_id, key, json.dumps(value, ensure_ascii=False), now),
                )
            self._conn.commit()

    def delete_param_overrides(self, scheme_id: str, node_id: str, keys: list[str] | None = None) -> int:
        with self._lock:
            if keys:
                cursor = self._conn.executemany(
                    "DELETE FROM param_overrides WHERE scheme_id = ? AND node_id = ? AND param_key = ?",
                    [(scheme_id, node_id, key) for key in keys],
                )
            else:
                cursor = self._conn.execute(
                    "DELETE FROM param_overrides WHERE scheme_id = ? AND node_id = ?", (scheme_id, node_id)
                )
            self._conn.commit()
            return cursor.rowcount

    def clear_param_overrides(self, scheme_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM param_overrides WHERE scheme_id = ?", (scheme_id,))
            self._conn.commit()

    def get_source_overrides(self, scheme_id: str) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT node_id, source_path FROM source_overrides WHERE scheme_id = ?", (scheme_id,)
            ).fetchall()
        return {row["node_id"]: row["source_path"] for row in rows}

    def set_source_override(self, scheme_id: str, node_id: str, source_path: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO source_overrides (scheme_id, node_id, source_path, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scheme_id, node_id) DO UPDATE SET
                  source_path=excluded.source_path, updated_at=excluded.updated_at
                """,
                (scheme_id, node_id, source_path, time.time()),
            )
            self._conn.commit()

    def delete_source_override(self, scheme_id: str, node_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM source_overrides WHERE scheme_id = ? AND node_id = ?", (scheme_id, node_id))
            self._conn.commit()

    def clear_source_overrides(self, scheme_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM source_overrides WHERE scheme_id = ?", (scheme_id,))
            self._conn.commit()

    # ------------------------------------------------------------------ 看板

    def get_board(self, scheme_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM boards WHERE scheme_id = ?", (scheme_id,)).fetchone()
        if row is None:
            return {"draft": None, "published": None, "updatedAt": None, "draftRevision": 0}
        return {
            "draft": json.loads(row["draft_json"]) if row["draft_json"] else None,
            "published": json.loads(row["published_json"]) if row["published_json"] else None,
            "updatedAt": row["updated_at"],
            "draftRevision": int(row["draft_revision"] or 0),
        }

    def save_board_draft(self, scheme_id: str, payload: dict[str, Any]) -> int:
        """写入草稿并把草稿修订号 +1，返回新的修订号。"""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO boards (scheme_id, draft_json, published_json, updated_at, draft_revision)
                VALUES (?, ?, NULL, ?, 1)
                ON CONFLICT(scheme_id) DO UPDATE SET
                  draft_json=excluded.draft_json,
                  updated_at=excluded.updated_at,
                  draft_revision=boards.draft_revision + 1
                """,
                (scheme_id, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            row = self._conn.execute("SELECT draft_revision FROM boards WHERE scheme_id = ?", (scheme_id,)).fetchone()
            self._conn.commit()
        return int(row["draft_revision"] or 0)

    def published_version(self, scheme_id: str) -> int:
        """已发布看板的最新版本号；从未发布过返回 0。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM board_versions WHERE scheme_id = ?", (scheme_id,)
            ).fetchone()
        return int(row["v"] or 0)

    def publish_board(self, scheme_id: str, payload: dict[str, Any], note: str = "", keep: int = 50) -> int:
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM board_versions WHERE scheme_id = ?", (scheme_id,)
            ).fetchone()
            version = int(row["v"]) + 1
            self._conn.execute(
                "INSERT INTO board_versions (scheme_id, version, payload_json, note, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (scheme_id, version, json.dumps(payload, ensure_ascii=False), note, now),
            )
            self._conn.execute(
                """
                INSERT INTO boards (scheme_id, draft_json, published_json, updated_at)
                VALUES (?, NULL, ?, ?)
                ON CONFLICT(scheme_id) DO UPDATE SET
                  published_json=excluded.published_json, updated_at=excluded.updated_at
                """,
                (scheme_id, json.dumps(payload, ensure_ascii=False), now),
            )
            self._conn.execute(
                """
                DELETE FROM board_versions WHERE scheme_id = ? AND version <= ?
                """,
                (scheme_id, version - max(1, keep)),
            )
            self._conn.commit()
        return version

    def push_board_history(self, scheme_id: str, payload: dict[str, Any], keep: int = 50) -> None:
        """把修改前的草稿压入撤销栈（容量 ``keep``）。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO board_draft_history (scheme_id, payload_json, created_at) VALUES (?, ?, ?)",
                (scheme_id, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            self._conn.execute(
                "DELETE FROM board_draft_history WHERE scheme_id = ? AND id NOT IN "
                "(SELECT id FROM board_draft_history WHERE scheme_id = ? ORDER BY id DESC LIMIT ?)",
                (scheme_id, scheme_id, max(1, keep)),
            )
            self._conn.commit()

    def pop_board_history(self, scheme_id: str) -> dict[str, Any] | None:
        """弹出最近一次撤销记录；空栈返回 ``None``。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT id, payload_json, created_at FROM board_draft_history "
                "WHERE scheme_id = ? ORDER BY id DESC LIMIT 1",
                (scheme_id,),
            ).fetchone()
            if row is None:
                return None
            self._conn.execute("DELETE FROM board_draft_history WHERE id = ?", (row["id"],))
            remaining = self._conn.execute(
                "SELECT COUNT(*) AS n FROM board_draft_history WHERE scheme_id = ?", (scheme_id,)
            ).fetchone()
            self._conn.commit()
        return {
            "payload": json.loads(row["payload_json"]),
            "createdAt": row["created_at"],
            "remaining": int(remaining["n"]),
        }

    def clear_board_history(self, scheme_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM board_draft_history WHERE scheme_id = ?", (scheme_id,))
            self._conn.commit()

    def list_board_versions(self, scheme_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT version, note, created_at FROM board_versions "
                "WHERE scheme_id = ? ORDER BY version DESC LIMIT ?",
                (scheme_id, limit),
            ).fetchall()
        return [{"version": row["version"], "note": row["note"], "createdAt": row["created_at"]} for row in rows]

    def get_board_version(self, scheme_id: str, version: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT version, payload_json, note, created_at FROM board_versions "
                "WHERE scheme_id = ? AND version = ?",
                (scheme_id, version),
            ).fetchone()
        if row is None:
            return None
        return {
            "version": row["version"],
            "payload": json.loads(row["payload_json"]),
            "note": row["note"],
            "createdAt": row["created_at"],
        }

    # ------------------------------------------------------------------ 全局变量

    def get_globals(self, scheme_id: str) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, value_json FROM globals WHERE scheme_id = ?", (scheme_id,)
            ).fetchall()
        return {row["name"]: json.loads(row["value_json"]) for row in rows}

    def set_global(self, scheme_id: str, name: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO globals (scheme_id, name, value_json, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(scheme_id, name) DO UPDATE SET
                  value_json=excluded.value_json, updated_at=excluded.updated_at
                """,
                (scheme_id, name, json.dumps(value, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    def clear_globals(self, scheme_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM globals WHERE scheme_id = ?", (scheme_id,))
            self._conn.commit()

    # ------------------------------------------------------------------ 运行与节点结果

    def save_run(
        self,
        *,
        run_id: str,
        scheme_id: str,
        flow_id: str,
        status: str,
        trigger: dict[str, Any],
        started_at: float,
        finished_at: float | None,
        summary: dict[str, Any],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runs
                  (run_id, scheme_id, flow_id, status, trigger_json, started_at, finished_at, summary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET status=excluded.status, finished_at=excluded.finished_at,
                  summary_json=excluded.summary_json
                """,
                (
                    run_id,
                    scheme_id,
                    flow_id,
                    status,
                    json.dumps(trigger, ensure_ascii=False),
                    started_at,
                    finished_at,
                    json.dumps(summary, ensure_ascii=False),
                ),
            )
            self._conn.commit()
            self._runs_inserts += 1
            if self._runs_inserts % self.RUNS_PRUNE_EVERY == 0:
                self.prune_runs()

    def prune_runs(self, keep: int | None = None) -> int:
        """只保留最近 ``keep`` 条运行记录，避免 runs 表无限增长。"""
        limit = max(1, int(keep if keep is not None else self.runs_keep))
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM runs WHERE run_id NOT IN (SELECT run_id FROM runs ORDER BY started_at DESC LIMIT ?)",
                (limit,),
            )
            self._conn.commit()
            return cursor.rowcount

    def recent_runs(self, scheme_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM runs WHERE scheme_id = ? ORDER BY started_at DESC LIMIT ?", (scheme_id, limit)
            ).fetchall()
        return [
            {
                "runId": row["run_id"],
                "flowId": row["flow_id"],
                "status": row["status"],
                "trigger": json.loads(row["trigger_json"]),
                "startedAt": row["started_at"],
                "finishedAt": row["finished_at"],
                "summary": json.loads(row["summary_json"]),
            }
            for row in rows
        ]

    def save_node_result(self, scheme_id: str, node_id: str, run_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO node_results (scheme_id, node_id, run_id, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(scheme_id, node_id) DO UPDATE SET run_id=excluded.run_id,
                  payload_json=excluded.payload_json, updated_at=excluded.updated_at
                """,
                (scheme_id, node_id, run_id, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    def latest_node_results(self, scheme_id: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT node_id, payload_json FROM node_results WHERE scheme_id = ?", (scheme_id,)
            ).fetchall()
        return {row["node_id"]: json.loads(row["payload_json"]) for row in rows}

    def clear_node_results(self, scheme_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM node_results WHERE scheme_id = ?", (scheme_id,))
            self._conn.commit()


def _scheme_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "sourceName": row["source_name"],
        "importedAt": row["imported_at"],
        "sizeBytes": row["size_bytes"],
        "active": bool(row["active"]),
        "raw": json.loads(row["raw_json"]),
        "diagnostics": json.loads(row["diagnostics_json"]),
    }
