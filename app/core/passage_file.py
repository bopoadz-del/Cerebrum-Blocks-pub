"""Projects, documents and their passages in one SQLite file, for a product that has no PostgreSQL.

``vector_store`` uses it where VECTOR_STORE_FILE names the file and DATABASE_URL is not set. It answers the same calls with
the same rows; a search reads the project's passages and compares them here, which serves some ten thousand passages, not
millions.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

_TABLES = """
CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT, created_at TEXT, UNIQUE (tenant_id, name));
CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT, source_path TEXT, doc_metadata TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS ingestion_jobs (id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    status TEXT NOT NULL, stage TEXT, error_message TEXT, started_at TEXT, finished_at TEXT, chunk_count INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS chunks (id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL, content TEXT NOT NULL, embedding TEXT, embedding_model TEXT, chunk_index INTEGER NOT NULL,
    chunk_metadata TEXT, words TEXT NOT NULL, language TEXT);
CREATE INDEX IF NOT EXISTS chunks_of_project ON chunks (project_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PassageFile:
    def __init__(self, path: str):
        self.path = Path(path)

    def _run(self, sql: str, values: Iterable[Any] = (), many: bool = False) -> List[Dict[str, Any]]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.row_factory = sqlite3.Row
            db.executescript(_TABLES)
            db.execute("PRAGMA foreign_keys = ON")
            if many:
                db.executemany(sql, values)
                return []
            return [dict(row) for row in db.execute(sql, tuple(values))]

    def _one(self, sql: str, values: Iterable[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self._run(sql, values)
        return rows[0] if rows else None

    def ensure_project(self, tenant_id: str, project_id: Optional[str], name: str) -> Optional[Dict[str, Any]]:
        self._run("INSERT INTO projects VALUES (?,?,?,?) ON CONFLICT (tenant_id, name) DO NOTHING", (project_id or str(uuid.uuid4()), tenant_id, name, _now()))
        return self._one("SELECT * FROM projects WHERE tenant_id = ? AND name = ?", (tenant_id, name))

    def create_document(self, project_id: str, title: str, source_path: str, doc_metadata: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        document = str(uuid.uuid4())
        self._run("INSERT INTO documents VALUES (?,?,?,?,?,?)", (document, project_id, title, source_path, json.dumps(doc_metadata or {}), _now()))
        return self.document(document)

    def document(self, document_id: str) -> Optional[Dict[str, Any]]:
        return self._one("SELECT * FROM documents WHERE id = ?", (str(document_id),))

    def create_job(self, document_id: str) -> Optional[Dict[str, Any]]:
        job = str(uuid.uuid4())
        self._run("INSERT INTO ingestion_jobs (id, document_id, status) VALUES (?,?,'pending')", (job, str(document_id)))
        return self.job(job)

    def job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self._one("SELECT * FROM ingestion_jobs WHERE id = ?", (str(job_id),))

    def update_job(self, job_id: str, status: str, **fields: Any) -> Optional[Dict[str, Any]]:
        fields = {"status": status, **{name: value for name, value in fields.items() if value is not None}}
        if status in ("completed", "failed"):
            fields["finished_at"] = _now()
        self._run(f"UPDATE ingestion_jobs SET {', '.join(f'{name} = ?' for name in fields)} WHERE id = ?", (*fields.values(), str(job_id)))
        if status == "processing":
            self._run("UPDATE ingestion_jobs SET started_at = COALESCE(started_at, ?) WHERE id = ?", (_now(), str(job_id)))
        return self.job(job_id)

    def add(self, records: List[Dict[str, Any]]) -> int:
        rows = [(str(uuid.uuid4()), str(r["document_id"]), str(r["project_id"]), r["content"], json.dumps(r["embedding"]) if r["embedding"] else None,
                 r["embedding_model"], r["chunk_index"], json.dumps(r["metadata"]), json.dumps(r["words"]), r["language"]) for r in records]
        self._run("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?)", rows, many=True)
        return len(rows)

    def passages(self, project_id: str, tenant_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every passage of one project, of this customer where one is named."""
        rows = self._run(
            "SELECT c.*, d.title, d.source_path FROM chunks c JOIN documents d ON d.id = c.document_id JOIN projects p ON p.id = c.project_id "
            "WHERE c.project_id = ? AND (? IS NULL OR p.tenant_id = ?)", (str(project_id), tenant_id, tenant_id))
        for row in rows:
            for field in ("embedding", "words", "chunk_metadata"):
                row[field] = json.loads(row[field]) if row[field] else None
        return rows
