"""Neutral job queue. Jobs in ``PostgresJobStore`` are durable; those in ``MemoryJobStore`` are gone when the process ends."""

from __future__ import annotations

import json
import os
import threading
import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple


class JobStateError(Exception):
    """Raised when a job cannot transition to the requested state."""


class JobStoreError(RuntimeError):
    """Raised when the place of the jobs cannot be reached: nothing was enqueued or changed."""


class MissingHandlerError(Exception):
    """Raised when no handler exists for a job model."""


@dataclass
class Job:
    """Neutral durable job record."""

    id: str
    model: str
    payload: Dict[str, Any]
    priority: int = 0
    status: str = "pending"
    result: Any = None
    error: Optional[str] = None
    worker_id: Optional[str] = None
    idempotency_key: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class JobStore(ABC):
    """Abstract job store interface."""

    @abstractmethod
    def enqueue(
        self,
        model: str,
        payload: Dict[str, Any],
        priority: int = 0,
        idempotency_key: Optional[str] = None,
    ) -> Job:
        raise NotImplementedError

    @abstractmethod
    def claim_next(self, worker_id: str) -> Optional[Job]:
        raise NotImplementedError

    @abstractmethod
    def complete(self, job_id: str, result: Any) -> Job:
        raise NotImplementedError

    @abstractmethod
    def fail(self, job_id: str, error: str) -> Job:
        raise NotImplementedError

    @abstractmethod
    def cancel(self, job_id: str) -> Job:
        raise NotImplementedError

    @abstractmethod
    def get(self, job_id: str) -> Optional[Job]:
        raise NotImplementedError


class MemoryJobStore(JobStore):
    """Job store in the memory of this process, with idempotency and status transitions. It is not durable."""

    def __init__(self) -> None:
        self._jobs: Dict[str, Job] = {}
        self._idempotency: Dict[str, str] = {}
        self._lock = threading.RLock()
        self._counter = 0

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _generate_id(self) -> str:
        with self._lock:
            self._counter += 1
            return f"job-{self._counter:08d}"

    def enqueue(
        self,
        model: str,
        payload: Dict[str, Any],
        priority: int = 0,
        idempotency_key: Optional[str] = None,
    ) -> Job:
        with self._lock:
            if idempotency_key:
                existing_id = self._idempotency.get(idempotency_key)
                if existing_id and existing_id in self._jobs:
                    return self._jobs[existing_id]

            job_id = self._generate_id()
            job = Job(
                id=job_id,
                model=model,
                payload=payload,
                priority=priority,
                idempotency_key=idempotency_key,
                status="pending",
                created_at=self._now(),
                updated_at=self._now(),
            )
            self._jobs[job_id] = job
            if idempotency_key:
                self._idempotency[idempotency_key] = job_id
            return job

    def claim_next(self, worker_id: str) -> Optional[Job]:
        with self._lock:
            candidates = [
                job for job in self._jobs.values()
                if job.status == "pending"
            ]
            if not candidates:
                return None
            candidates.sort(key=lambda j: (-j.priority, j.created_at))
            job = candidates[0]
            job.status = "running"
            job.worker_id = worker_id
            job.updated_at = self._now()
            return job

    def complete(self, job_id: str, result: Any) -> Job:
        with self._lock:
            job = self._get_locked(job_id)
            if job.status != "running":
                raise JobStateError(f"job {job_id} is not running")
            job.status = "completed"
            job.result = result
            job.updated_at = self._now()
            return job

    def fail(self, job_id: str, error: str) -> Job:
        with self._lock:
            job = self._get_locked(job_id)
            if job.status not in {"running", "pending"}:
                raise JobStateError(f"job {job_id} cannot be failed from {job.status}")
            job.status = "failed"
            job.error = str(error)
            job.updated_at = self._now()
            return job

    def cancel(self, job_id: str) -> Job:
        with self._lock:
            job = self._get_locked(job_id)
            if job.status in {"completed", "failed"}:
                raise JobStateError(f"job {job_id} is already terminal")
            job.status = "cancelled"
            job.updated_at = self._now()
            return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def _get_locked(self, job_id: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None:
            raise JobStateError(f"job {job_id} not found")
        return job


class PostgresJobStore(JobStore):
    """Jobs in PostgreSQL. The database is asked when the store is made: no answer, no store.

    Every store on one database sees the same jobs, in the table ``kernel_jobs``, also after a restart. Payloads and results
    are JSON; anything else is refused. A job is claimed by one worker only. One whose worker died stays ``running`` until
    somebody fails it and enqueues it again.
    """

    _FIELDS = "id, model, payload, priority, status, result, error, worker_id, idempotency_key, created_at, updated_at"
    _TABLE = """
        CREATE TABLE IF NOT EXISTS kernel_jobs (
            id text PRIMARY KEY, model text NOT NULL, payload jsonb NOT NULL, priority integer NOT NULL,
            status text NOT NULL, result jsonb, error text, worker_id text, idempotency_key text UNIQUE,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(), updated_at timestamptz NOT NULL DEFAULT clock_timestamp())"""

    def __init__(self, connection_string: Optional[str] = None) -> None:
        self.connection_string = connection_string or os.getenv("DATABASE_URL")
        if not self.connection_string:
            raise RuntimeError("DATABASE_URL is required for PostgresJobStore")
        with self._ask() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext('kernel_jobs'))")  # two servers may start at once
            db.execute(self._TABLE)

    @contextmanager
    def _ask(self) -> Iterator[Any]:
        """One transaction; whatever goes wrong in it, nothing of it is kept."""
        try:
            import psycopg
        except ImportError as exc:
            raise JobStoreError("PostgresJobStore needs the package psycopg") from exc
        try:
            with psycopg.connect(self.connection_string, connect_timeout=10) as db:
                yield db
        except psycopg.Error as exc:
            raise JobStoreError(f"the job database failed: {str(exc).strip() or type(exc).__name__}") from exc

    def _one(self, statement: str, values: Tuple[Any, ...]) -> Optional[Job]:
        with self._ask() as db:
            row = db.execute(statement, values).fetchone()
        return None if row is None else Job(*row[:9], created_at=row[9].isoformat(), updated_at=row[10].isoformat())

    def enqueue(
        self,
        model: str,
        payload: Dict[str, Any],
        priority: int = 0,
        idempotency_key: Optional[str] = None,
    ) -> Job:
        # The same key again: the update that changes nothing gives back the job that is there.
        return self._one(
            "INSERT INTO kernel_jobs (id, model, payload, priority, status, idempotency_key) VALUES (%s, %s, %s::jsonb, %s, 'pending', %s) "
            "ON CONFLICT (idempotency_key) DO UPDATE SET idempotency_key = excluded.idempotency_key "
            f"RETURNING {self._FIELDS}",
            (f"job-{uuid.uuid4().hex}", model, json.dumps(payload), priority, idempotency_key or None),
        )

    def claim_next(self, worker_id: str) -> Optional[Job]:
        return self._one(
            "UPDATE kernel_jobs SET status = 'running', worker_id = %s, updated_at = clock_timestamp() WHERE id = (SELECT id FROM kernel_jobs "
            f"WHERE status = 'pending' ORDER BY priority DESC, created_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING {self._FIELDS}",
            (worker_id,),
        )

    def _end(self, job_id: str, status: str, allowed: List[str], refusal: str, result: Any = None, error: Optional[str] = None) -> Job:
        job = self._one(
            "UPDATE kernel_jobs SET status = %s, result = %s::jsonb, error = %s, updated_at = clock_timestamp() "
            f"WHERE id = %s AND status = ANY(%s) RETURNING {self._FIELDS}",
            (status, None if result is None else json.dumps(result), error, job_id, allowed),
        )
        if job is None:
            there = self.get(job_id)
            raise JobStateError(f"job {job_id} not found" if there is None else f"job {job_id} {refusal} ({there.status})")
        return job

    def complete(self, job_id: str, result: Any) -> Job:
        return self._end(job_id, "completed", ["running"], "is not running", result=result)

    def fail(self, job_id: str, error: str) -> Job:
        return self._end(job_id, "failed", ["running", "pending"], "cannot be failed", error=str(error))

    def cancel(self, job_id: str) -> Job:
        return self._end(job_id, "cancelled", ["running", "pending", "cancelled"], "is already terminal")

    def get(self, job_id: str) -> Optional[Job]:
        return self._one(f"SELECT {self._FIELDS} FROM kernel_jobs WHERE id = %s", (job_id,))


class Worker:
    """Polling worker that executes jobs from a store using registered handlers."""

    def __init__(
        self,
        store: JobStore,
        handlers: Dict[str, Callable[[Job], Any]],
    ) -> None:
        self.store = store
        self.handlers = dict(handlers)
        self._stop = threading.Event()

    def run_once(self) -> Optional[Job]:
        job = self.store.claim_next("worker-1")
        if job is None:
            return None
        handler = self.handlers.get(job.model)
        if handler is None:
            self.store.fail(job.id, f"no handler registered for model {job.model!r}")
            return self.store.get(job.id)
        try:
            result = handler(job)
            return self.store.complete(job.id, result)
        except Exception as exc:  # noqa: BLE001
            return self.store.fail(job.id, str(exc))

    def run_forever(self, interval: float = 1.0) -> None:
        self._stop.clear()
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(interval)

    def stop(self) -> None:
        self._stop.set()
