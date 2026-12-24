"""Neutral vector store: in-memory, or in PostgreSQL with the pgvector extension.

``VectorStore`` holds its chunks in the memory of this process: they are gone when it ends. ``PgvectorStore`` keeps them in
the table ``kernel_chunks`` of the database it is given, where every store on that database finds them.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

import numpy as np


@dataclass
class Chunk:
    """Neutral chunk record."""

    id: str
    text: str
    vector: List[float]
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SearchResult:
    """Neutral search result."""

    score: float
    chunk: Chunk


class VectorStoreError(Exception):
    """Raised when a vector store operation fails."""


class VectorStore:
    """In-memory vector store scoped by tenant and project."""

    def __init__(self) -> None:
        # Two fields, never one text of both: tenant "a", project "b:c" is not tenant "a:b", project "c".
        self._chunks: Dict[Tuple[str, str], List[Chunk]] = {}

    @staticmethod
    def _key(tenant_id: str, project_id: str) -> Tuple[str, str]:
        if not tenant_id or not project_id:
            raise VectorStoreError("tenant_id and project_id are required")
        return (tenant_id, project_id)

    def upsert(
        self,
        tenant_id: str,
        project_id: str,
        chunks: List[Chunk],
    ) -> int:
        key = self._key(tenant_id, project_id)
        # One chunk for one id: the last one given.
        by_id = {c.id: c for c in [*self._chunks.get(key, []), *chunks]}
        self._chunks[key] = list(by_id.values())
        return len({c.id for c in chunks})

    def search(
        self,
        tenant_id: str,
        project_id: str,
        query_vector: List[float],
        top_k: int = 5,
        filters: Optional[Dict[str, Any]] = None,
    ) -> List[SearchResult]:
        key = self._key(tenant_id, project_id)
        candidates = self._chunks.get(key, [])
        if not candidates:
            return []

        q = np.asarray(query_vector, dtype=np.float32)
        if q.ndim != 1:
            raise VectorStoreError("query_vector must be 1-D")

        scored: List[SearchResult] = []
        for chunk in candidates:
            if filters:
                meta = chunk.metadata or {}
                if not all(meta.get(k) == v for k, v in filters.items()):
                    continue
            vec = np.asarray(chunk.vector, dtype=np.float32)
            if vec.shape[0] != q.shape[0]:
                raise VectorStoreError(
                    f"chunk vector dimension {vec.shape[0]} does not match query {q.shape[0]}"
                )
            norm_q = np.linalg.norm(q)
            norm_v = np.linalg.norm(vec)
            if norm_q == 0 or norm_v == 0:
                score = 0.0
            else:
                score = float(np.dot(q, vec) / (norm_q * norm_v))
            scored.append(SearchResult(score=score, chunk=chunk))

        scored.sort(key=lambda r: -r.score)
        return scored[:top_k]

    def count(self, tenant_id: str, project_id: str) -> int:
        return len(self._chunks.get(self._key(tenant_id, project_id), []))

    def clear(self, tenant_id: str, project_id: str) -> None:
        self._chunks.pop(self._key(tenant_id, project_id), None)


class PgvectorStore(VectorStore):
    """Chunks in PostgreSQL with pgvector. The database is asked when the store is made: no answer, no store."""

    _TABLE = """
        CREATE TABLE IF NOT EXISTS kernel_chunks (
            tenant_id text NOT NULL, project_id text NOT NULL, id text NOT NULL,
            text text NOT NULL, vector vector NOT NULL, metadata jsonb NOT NULL,
            PRIMARY KEY (tenant_id, project_id, id))"""

    def __init__(self, connection_string: Optional[str] = None) -> None:
        super().__init__()
        self.connection_string = connection_string or os.getenv("DATABASE_URL")
        if not self.connection_string:
            raise VectorStoreError("DATABASE_URL is required for PgvectorStore")
        with self._ask() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext('kernel_chunks'))")  # two servers may start at once
            db.execute("CREATE EXTENSION IF NOT EXISTS vector")
            db.execute(self._TABLE)

    @contextmanager
    def _ask(self) -> Iterator[Any]:
        """One transaction; whatever goes wrong in it, nothing of it is kept."""
        try:
            import psycopg
        except ImportError as exc:
            raise VectorStoreError("PgvectorStore needs the package psycopg") from exc
        try:
            with psycopg.connect(self.connection_string, connect_timeout=10) as db:
                yield db
        except psycopg.Error as exc:
            raise VectorStoreError(f"the vector database failed: {str(exc).strip() or type(exc).__name__}") from exc

    @staticmethod
    def _vector(values: List[float]) -> str:
        return "[" + ",".join(repr(float(v)) for v in values) + "]"

    def upsert(self, tenant_id: str, project_id: str, chunks: List[Chunk]) -> int:
        key = self._key(tenant_id, project_id)
        by_id = {c.id: c for c in chunks}
        with self._ask() as db, db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO kernel_chunks VALUES (%s, %s, %s, %s, %s::vector, %s::jsonb) ON CONFLICT (tenant_id, project_id, id) "
                "DO UPDATE SET text = excluded.text, vector = excluded.vector, metadata = excluded.metadata",
                [(*key, c.id, c.text, self._vector(c.vector), json.dumps(c.metadata or {})) for c in by_id.values()],
            )
        return len(by_id)

    def search(
        self,
        tenant_id: str,
        project_id: str,
        query_vector: List[float],
        top_k: int = 5,
        filters: Optional[Dict[str, Any]] = None,
    ) -> List[SearchResult]:
        key = self._key(tenant_id, project_id)
        same = "".join(" AND COALESCE(metadata -> %s, 'null'::jsonb) = %s::jsonb" for _ in filters or {})
        asked = [part for name, value in (filters or {}).items() for part in (name, json.dumps(value))]
        with self._ask() as db:
            rows = db.execute(
                # a vector of zeros has no direction: its distance is NaN, its score 0
                "SELECT COALESCE(1 - NULLIF(vector <=> %s::vector, 'NaN'::float8), 0) AS score, id, text, vector::text, metadata "
                f"FROM kernel_chunks WHERE tenant_id = %s AND project_id = %s{same} ORDER BY score DESC, id LIMIT %s",
                (self._vector(query_vector), *key, *asked, top_k),
            ).fetchall()
        return [
            SearchResult(score=float(score), chunk=Chunk(id=id_, text=text, vector=json.loads(vector), metadata=metadata))
            for score, id_, text, vector, metadata in rows
        ]

    def count(self, tenant_id: str, project_id: str) -> int:
        with self._ask() as db:
            return db.execute(
                "SELECT count(*) FROM kernel_chunks WHERE tenant_id = %s AND project_id = %s", self._key(tenant_id, project_id)
            ).fetchone()[0]

    def clear(self, tenant_id: str, project_id: str) -> None:
        with self._ask() as db:
            db.execute("DELETE FROM kernel_chunks WHERE tenant_id = %s AND project_id = %s", self._key(tenant_id, project_id))
