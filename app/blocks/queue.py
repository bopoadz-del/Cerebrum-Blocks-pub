"""Queue Block - job queue with two backends behind one interface.

REDIS_URL set   -> Redis (redis-py, connection-pooled). Jobs survive a
                   restart. A reserved (dequeued) job that is not acked
                   reappears at the head of its queue once the visibility
                   timeout elapses.
REDIS_URL unset -> a queue in this process, kept in a file under DATA_DIR:
                   jobs survive a restart and other processes on this machine
                   see them. Without DATA_DIR they are lost on restart, and
                   every result says so. Reservations run out here as well.

The backend is chosen once, on first use, and every result names it:
``backend`` is ``"memory"`` or ``"redis"``; ``persistence`` is
``"in_process"``, ``"file"`` or ``"redis"``. If REDIS_URL is set but Redis cannot be
reached the block falls back to memory and declares ``redis:
"configured_but_unreachable"`` rather than pretending.
"""

import asyncio
import json
import logging
import os
import time
import uuid
from collections import deque
from enum import Enum
from typing import Any, Callable, Dict, Optional

from app.core.kept import CannotKeep, kept, pack, place
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)


class JobStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    RETRYING = "retrying"


_DEFAULT_VISIBILITY_TIMEOUT = 30.0


class QueueBlock(UniversalBlock):
    """
    Job queue. Redis backend when REDIS_URL is set (durable, visibility
    timeout on reserve); a file under DATA_DIR otherwise.
    """

    name = "queue"
    version = "1.1.0"
    ACTIONS = ("enqueue", "dequeue", "ack", "status", "list")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('list',)
    BACKENDS = ("auto", "memory", "redis")
    description = (
        "A job queue: enqueue, dequeue, ack, status, list. In Redis where REDIS_URL is set, else in a file under DATA_DIR. "
        "It runs no job by itself: the product takes a job with dequeue, does it and acks it; one that is not acked in "
        "time is handed out again. Only a program that holds the block and starts its worker has jobs run here"
    )
    one_call = True
    requires = []
    layer = 2  # Core layer
    tags = ["queue", "jobs", "async", "core"]
    default_config = {
        "backend": "auto",
        "redis_url": None,
        "visibility_timeout": _DEFAULT_VISIBILITY_TIMEOUT,
        "key_prefix": "cerebrum:queue",
    }

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'Job type, payload, queue name', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [
            {'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['enqueue', 'dequeue', 'ack', 'status', 'list'], 'default': 'enqueue'},
        ],
        'quick_actions': [],
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self.memory_block = None
        cfg = config or {}
        # Env is the contract; the config key is a lower-precedence seam.
        self.redis_url = os.getenv("REDIS_URL", "").strip() or cfg.get("redis_url") or None
        self._redis_from_env = bool(os.getenv("REDIS_URL", "").strip())
        self.visibility_timeout = float(
            os.getenv("QUEUE_VISIBILITY_TIMEOUT", "") or cfg.get("visibility_timeout") or _DEFAULT_VISIBILITY_TIMEOUT
        )
        self.key_prefix = cfg.get("key_prefix") or "cerebrum:queue"
        # Deployment choice: "auto" (redis when a URL is configured, else
        # memory), "memory" (never redis) or "redis" (redis or refuse).
        self.backend_choice = str(cfg.get("backend") or "auto").strip().lower()
        if self.backend_choice not in self.BACKENDS:
            raise ValueError(
                f"queue backend must be one of {', '.join(self.BACKENDS)} "
                f"(got {self.backend_choice!r})"
            )
        if self.backend_choice == "memory":
            self.redis_url = None

        # Resolved lazily on first process() call (needs an event loop).
        self._backend: Optional[str] = None          # "memory" | "redis"
        self._redis = None                           # redis.asyncio.Redis when backend == "redis"
        self._redis_loop = None                      # the event loop its connections belong to
        self._redis_state = "not_configured" if not self.redis_url else "unresolved"
        self._backend_lock = asyncio.Lock()

        # In-memory queue
        self._queues = {}  # queue_name -> deque
        self._jobs = {}    # job_id -> job_data (memory backend; on redis: jobs this process has seen)
        self._handlers = {}  # job_type -> handler_func
        self._running = False
        self._worker_task = None

    @property
    def keeps(self) -> tuple:
        """The queue is kept in our file only where it is not in Redis."""
        return ("_queues", "_jobs") if self._backend == "memory" else ()

    # ── backend resolution ──────────────────────────────────────────────

    @property
    def use_redis(self) -> bool:
        return self._backend == "redis"

    async def _resolve_backend(self) -> str:
        if self._backend == "redis" and self._redis_loop is not asyncio.get_running_loop():
            client = await self._connect_redis()  # this block was first asked on another event loop
            if client is None:
                raise RuntimeError("Redis holds this queue and cannot be reached now")
            self._redis, self._redis_loop = client, asyncio.get_running_loop()
        if self._backend is not None:
            return self._backend
        async with self._backend_lock:
            if self._backend is not None:
                return self._backend
            client = None
            if self.redis_url:
                client = await self._connect_redis()
            if client is None and self.backend_choice == "redis":
                self._redis_state = (
                    "configured_but_unreachable" if self.redis_url else "not_configured"
                )
                raise RuntimeError(
                    "queue backend 'redis' is required by configuration but Redis is "
                    f"{self._redis_state.replace('_', ' ')}"
                )
            if client is None:
                self._backend = "memory"
                if self.redis_url:
                    self._redis_state = "configured_but_unreachable"
            else:
                self._redis, self._redis_loop = client, asyncio.get_running_loop()
                self._backend = "redis"
                self._redis_state = "connected"
            return self._backend

    async def _connect_redis(self):
        """Pooled async client: the platform-shared one for REDIS_URL, a
        block-owned one for a config-supplied URL. None if unreachable."""
        if self._redis_from_env:
            from app.core import redis_infra
            return await redis_infra.get_redis_client()
        try:
            import redis.asyncio as aioredis
            client = aioredis.from_url(self.redis_url, decode_responses=True)
            await client.ping()
            return client
        except Exception as exc:
            logger.warning("queue: config redis_url unreachable (%s); falling back to memory", exc)
            return None

    def _backend_fields(self) -> Dict[str, Any]:
        fields = {
            "backend": self._backend or "unresolved",
            "persistence": "redis" if self._backend == "redis" else "file" if place(self) else "in_process",
        }
        if self._backend == "redis":
            fields["visibility_timeout"] = self.visibility_timeout
        elif self.redis_url:
            fields["redis"] = self._redis_state
        return fields

    # ── redis key layout ────────────────────────────────────────────────

    def _qkey(self, queue: str) -> str:
        return f"{self.key_prefix}:q:{queue}"

    def _rkey(self, queue: str) -> str:
        return f"{self.key_prefix}:reserved:{queue}"

    def _jkey(self, job_id: str) -> str:
        return f"{self.key_prefix}:job:{job_id}"

    def _qset(self) -> str:
        return f"{self.key_prefix}:queues"

    async def _save_job(self, job: Dict) -> None:
        if self._backend == "redis":
            await self._redis.set(self._jkey(job["id"]), json.dumps(job, default=str))
        else:
            self._jobs[job["id"]] = job

    async def _load_job(self, job_id: str) -> Optional[Dict]:
        if self._backend == "redis":
            raw = await self._redis.get(self._jkey(job_id))
            return json.loads(raw) if raw else None
        return self._jobs.get(job_id)

    # ── lifecycle ───────────────────────────────────────────────────────

    async def _legacy_initialize(self):
        """Initialize queue"""
        backend = await self._resolve_backend()
        print("📬 Queue Block initialized")
        if backend == "redis":
            print(f"   Backend: redis (visibility timeout {self.visibility_timeout}s)")
        else:
            print(f"   Backend: in-process memory (redis: {self._redis_state})")

        # Start worker
        self._running = True
        self._worker_task = asyncio.create_task(self._worker())

        return True

    def register_handler(self, job_type: str, handler: Callable):
        """Register a job handler"""
        self._handlers[job_type] = handler
        print(f"   Handler registered: {job_type}")

    # ── public interface ────────────────────────────────────────────────

    @staticmethod
    def _refuse(message: str, **extra) -> Dict[str, Any]:
        return {"status": "error", "error": message, **extra}

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Queue operations"""
        if input_data is not None and not isinstance(input_data, dict):
            return self._refuse(
                f"input must be an object (got {type(input_data).__name__})"
            )
        return await self._what_is_said(input_data, params if isinstance(params, dict) else {})

    @only_what_is_said(keep=("payload", "queue"))
    async def _what_is_said(self, input_data: Dict, params: Dict) -> Dict:
        action = params.get("action") or input_data.get("action")
        if action not in self.ACTIONS:
            return self._refuse(
                f"Unknown action: {action}", valid_actions=list(self.ACTIONS)
            )
        queue_name = input_data.get("queue", "default")
        if not isinstance(queue_name, str) or not queue_name.strip():
            return self._refuse("queue must be a non-empty string")
        job_id = input_data.get("job_id")
        if job_id is not None and not isinstance(job_id, str):
            return self._refuse("job_id must be a string")
        try:
            await self._resolve_backend()
        except RuntimeError as exc:
            return self._refuse(str(exc))
        async with kept(self):
            return await self._act(action, queue_name, job_id, input_data)

    async def _act(self, action: str, queue_name: str, job_id: Optional[str], input_data: Dict) -> Dict:
        if action == "enqueue":
            return await self._enqueue(input_data)
        elif action == "dequeue":
            job = await self._dequeue(queue_name)
            if job is None:
                return {"empty": True, "id": None, "queue": queue_name,
                        **self._backend_fields()}
            return {**job, "empty": False}
        elif action == "ack":
            return await self._ack(job_id)
        elif action == "status":
            if not job_id:
                return self._refuse("status requires 'job_id'")
            return await self._get_status(job_id)
        return await self._list_jobs(queue_name)

    async def _enqueue(self, data: Dict) -> Dict:
        """Add job to queue"""
        if not isinstance(data.get("job_type"), str):
            return self._refuse("job_type is required: the kind of job this is, as a text")
        await self._resolve_backend()
        job_id = f"job_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        job = {
            "id": job_id,
            "type": data.get("job_type"),
            "payload": data.get("payload", {}),
            "queue": data.get("queue", "default"),
            "priority": data.get("priority", 0),  # 0 = normal, 1 = high
            "status": JobStatus.PENDING.value,
            "created_at": time.time(),
            "retry_count": 0,
            "max_retries": data.get("max_retries", 3),
        }
        queue_name = job["queue"]

        if self._backend == "redis":
            r = self._redis
            await self._save_job(job)
            if job["priority"] > 0:
                await r.lpush(self._qkey(queue_name), job_id)
            else:
                await r.rpush(self._qkey(queue_name), job_id)
            await r.sadd(self._qset(), queue_name)
        else:
            if queue_name not in self._queues:
                self._queues[queue_name] = deque()
            if job["priority"] > 0:
                self._queues[queue_name].appendleft(job_id)
            else:
                self._queues[queue_name].append(job_id)
        self._jobs[job["id"]] = job

        return {"enqueued": True, "job_id": job["id"], **self._backend_fields()}

    async def _reclaim_expired(self, queue_name: str) -> int:
        """Move every reservation past its deadline back to the head of the
        queue. Returns how many were re-delivered."""
        now = time.time()
        if self._backend != "redis":
            late = [j for j in self._jobs.values() if j["queue"] == queue_name
                    and j["status"] == JobStatus.RUNNING.value and j.get("reserved_until", now) < now]
            for job in late:
                job["status"] = JobStatus.PENDING.value
                job["redelivered"] = int(job.get("redelivered", 0)) + 1
                job.pop("reserved_until", None)
                self._queues.setdefault(queue_name, deque()).appendleft(job["id"])
            return len(late)
        r = self._redis
        expired = await r.zrangebyscore(self._rkey(queue_name), "-inf", now)
        reclaimed = 0
        for job_id in expired:
            # ZREM is the claim: only the caller that removes it re-queues it.
            if not await r.zrem(self._rkey(queue_name), job_id):
                continue
            job = await self._load_job(job_id)
            if job is not None:
                job["status"] = JobStatus.PENDING.value
                job["redelivered"] = int(job.get("redelivered", 0)) + 1
                job.pop("reserved_until", None)
                await self._save_job(job)
            await r.lpush(self._qkey(queue_name), job_id)
            reclaimed += 1
        return reclaimed

    async def _dequeue(self, queue_name: str) -> Optional[Dict]:
        """Get next job from queue"""
        await self._resolve_backend()
        if self._backend == "redis":
            r = self._redis
            await self._reclaim_expired(queue_name)
            job_id = await r.lpop(self._qkey(queue_name))
            if job_id is None:
                return None
            job = await self._load_job(job_id)
            if job is None:
                return None  # dangling id (record expired or deleted)
            now = time.time()
            job["status"] = JobStatus.RUNNING.value
            job["started_at"] = now
            job["reserved_until"] = now + self.visibility_timeout
            await r.zadd(self._rkey(queue_name), {job_id: job["reserved_until"]})
            await self._save_job(job)
            self._jobs[job_id] = job
            return job

        await self._reclaim_expired(queue_name)
        waiting = self._queues.get(queue_name) or ()
        while waiting:
            job = self._jobs.get(waiting.popleft())
            if job is None or job["status"] not in (JobStatus.PENDING.value, JobStatus.RETRYING.value):
                continue  # finished after its reservation had run out
            job["status"] = JobStatus.RUNNING.value
            job["started_at"] = time.time()
            job["reserved_until"] = job["started_at"] + self.visibility_timeout
            return job

        return None

    async def _ack(self, job_id: Optional[str]) -> Dict:
        """Acknowledge a dequeued job: it is done and must not be re-delivered."""
        await self._resolve_backend()
        if not job_id:
            return self._refuse("job_id required", acked=False)
        job = await self._load_job(job_id)
        if job is None:
            return self._refuse("job_not_found", job_id=job_id, acked=False)

        if self._backend == "redis":
            removed = await self._redis.zrem(self._rkey(job["queue"]), job_id)
        else:
            await self._reclaim_expired(job["queue"])
            removed = job["status"] == JobStatus.RUNNING.value
        if not removed:
            return {
                "status": "error",
                "error": "job is not reserved",
                "acked": False,
                "job_id": job_id,
                "reason": "not_reserved (never dequeued, already acked, or visibility timeout expired and re-delivered)",
                **self._backend_fields(),
            }
        job["status"] = JobStatus.COMPLETED.value
        job["completed_at"] = time.time()
        job.pop("reserved_until", None)
        await self._save_job(job)
        self._jobs[job_id] = job
        return {"acked": True, "job_id": job_id, **self._backend_fields()}

    async def _release(self, job: Dict) -> None:
        """Worker-internal: drop the reservation without changing status."""
        if self._backend == "redis":
            await self._redis.zrem(self._rkey(job["queue"]), job["id"])

    async def _get_status(self, job_id: str) -> Dict:
        """Get job status"""
        await self._resolve_backend()
        job = await self._load_job(job_id) if job_id else None
        if job is not None:
            return {
                "job_id": job_id,
                "status": job["status"],
                "type": job["type"],
                "created_at": job["created_at"],
                **{k: job[k] for k in ("result", "error") if k in job},
            }
        return self._refuse("job_not_found", job_id=job_id)

    async def _list_jobs(self, queue_name: str) -> Dict:
        """List jobs in queue"""
        await self._resolve_backend()
        if self._backend == "redis":
            r = self._redis
            await self._reclaim_expired(queue_name)
            ids = await r.lrange(self._qkey(queue_name), 0, 9)
            jobs = []
            for job_id in ids:
                job = await self._load_job(job_id)
                if job is not None:
                    jobs.append({"id": job["id"], "type": job["type"]})
            return {
                "queue": queue_name,
                "pending": await r.llen(self._qkey(queue_name)),
                "reserved": await r.zcard(self._rkey(queue_name)),
                "jobs": jobs,
            }
        await self._reclaim_expired(queue_name)
        if queue_name in self._queues:
            jobs = [self._jobs[i] for i in self._queues[queue_name] if i in self._jobs
                    and self._jobs[i]["status"] in (JobStatus.PENDING.value, JobStatus.RETRYING.value)]
            return {
                "queue": queue_name,
                "pending": len(jobs),
                "jobs": [{"id": j["id"], "type": j["type"]} for j in jobs[:10]]
            }
        return {"queue": queue_name, "pending": 0, "jobs": []}

    async def _known_queues(self):
        if self._backend == "redis":
            return list(await self._redis.smembers(self._qset()))
        return list(self._queues.keys())

    async def _worker(self):
        """Background worker"""
        while self._running:
            try:
                # Try each queue
                # The records are held while a job is taken and while its
                # end is written, never while it runs.
                async with kept(self):
                    names = await self._known_queues()
                for queue_name in names:
                    async with kept(self):
                        job = await self._dequeue(queue_name)
                    if job:
                        await self._process_job(job)
                        await self._release(job)

                await asyncio.sleep(0.1)  # Small delay
            except Exception as e:
                print(f"Worker error: {e}")
                await asyncio.sleep(1)

    async def _process_job(self, job: Dict):
        """Process a job"""
        handler = self._handlers.get(job["type"])
        if not handler:
            job["status"] = JobStatus.FAILED.value
            job["error"] = "no_handler"
            async with kept(self):
                await self._save_job(job)
            return

        try:
            result = await handler(job["payload"])
            try:
                pack(result)
            except CannotKeep:
                result = str(result)  # what cannot be written to the file is kept as its text
            job["status"] = JobStatus.COMPLETED.value
            job["result"] = result
            job["completed_at"] = time.time()
        except Exception as e:
            job["error"] = str(e)
            job["retry_count"] += 1
            if job["retry_count"] >= job["max_retries"]:
                job["status"] = JobStatus.FAILED.value
            else:
                job["status"] = JobStatus.RETRYING.value
        job.pop("reserved_until", None)
        async with kept(self):
            await self._save_job(job)
            if job["status"] == JobStatus.RETRYING.value:
                # The same job goes to the end of its queue, with its count: a
                # new one would be tried for ever.
                if self._backend == "redis":
                    await self._redis.rpush(self._qkey(job["queue"]), job["id"])
                else:
                    self._queues.setdefault(job["queue"], deque()).append(job["id"])

    def health(self) -> Dict[str, Any]:
        """Health check"""
        h = {"name": self.name, "version": self.version}
        h.update(self._backend_fields())
        h["redis_implemented"] = True
        h["redis_configured"] = bool(self.redis_url)
        h["redis_state"] = self._redis_state
        h["queues"] = list(self._queues.keys()) if self._backend != "redis" else "see list action"
        h["handlers"] = list(self._handlers.keys())
        h["total_jobs"] = len(self._jobs)
        return h
