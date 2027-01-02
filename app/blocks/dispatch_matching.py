"""Dispatch Matching - deterministic job-to-worker matching and assignment.

The delivery/rideshare core: register workers and jobs, score every active
worker for a job (skills, distance, load, reputation), assign within
capacity, let workers accept/reject with a timeout window, release a job,
and complete or cancel it, which frees its worker. The distance of a worker
is taken from the worker's stored location to the job's. The decision is pure: no network and no wall clock. Workers and jobs
are kept by the shared base in one file (``store_path`` or DATA_DIR), so the
next call knows them; without either, in memory only. The
timeout accounting uses caller-supplied sequence numbers so behavior is
fully reproducible.

Every score is decomposed and reported; assignments are exclusive (a job
has at most one assigned worker) and fail-closed on unknown ids, inactive
workers, and capacity violations.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from app.blocks.geolocation_tracking import haversine_km
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

DEFAULT_WEIGHTS: Dict[str, float] = {
    "skills": 0.40,
    "distance": 0.30,
    "load": 0.15,
    "reputation": 0.15,
}


class DispatchMatchingBlock(UniversalBlock):
    """Deterministic dispatch: scoring, assignment, accept/reject lifecycle."""

    name = "dispatch_matching"
    version = "1.0.0"
    description = (
        "Deterministic job-to-worker dispatch: skill/distance/load/reputation "
        "scoring with component decomposition, capacity-guarded exclusive "
        "assignment, accept/reject lifecycle with sequence-based timeouts, "
        "release, and complete or cancel, which free the worker. A worker's "
        "distance is from its stored location to the job's."
    )
    keeps = ("workers", "jobs")
    one_call = True
    layer = 3
    tags = ["domain", "marketplace", "dispatch", "matching", "deterministic"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {
        "score_weights": dict(DEFAULT_WEIGHTS),
        "max_distance_km": 30.0,
        "accept_timeout_steps": 50,
    }
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [],
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.workers: Dict[str, Dict[str, Any]] = {}
        self.jobs: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------------ api
    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        merged = {**data, **params}
        operation = merged.get("operation") or merged.get("action") or "match"

        try:
            for name in ("job_id", "worker_id"):
                if merged.get(name) is not None and (isinstance(merged[name], bool) or not isinstance(merged[name], (str, int))):
                    raise ValueError(f"{name} must be a text or a whole number")
            self._step(merged)
            if operation == "register_worker":
                return self._register_worker(merged)
            if operation == "register_job":
                return self._register_job(merged)
            if operation == "match":
                return self._match(merged)
            if operation == "assign":
                return self._assign(merged)
            if operation == "accept":
                return self._respond(merged, "accepted")
            if operation == "reject":
                return self._respond(merged, "rejected")
            if operation == "release":
                return self._release(merged)
            if operation == "complete":
                return self._finish(merged, "completed")
            if operation == "cancel":
                return self._finish(merged, "cancelled")
            if operation == "status":
                return self._status(merged)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "operation": operation}

        return {
            "status": "error",
            "error": f"Unknown operation: {operation}",
            "available_operations": [
                "register_worker", "register_job", "match", "assign",
                "accept", "reject", "release", "complete", "cancel", "status",
            ],
        }

    # -------------------------------------------------------------- helpers
    def _require(self, data: Dict[str, Any], keys: List[str]) -> Optional[str]:
        for key in keys:
            value = data.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                return key
        return None

    @staticmethod
    def _skills(data: Dict[str, Any], name: str) -> List[str]:
        """The skills as a list: a bare text is one skill or many, and is not taken apart."""
        value = data.get(name)
        if value is None:
            return []
        if not isinstance(value, (list, tuple, set)) or not all(isinstance(s, str) and s.strip() for s in value):
            raise ValueError(f"{name} must be a list of texts")
        return list(value)

    @staticmethod
    def _number(data: Dict[str, Any], name: str, default: float, least: float, most: float = math.inf) -> float:
        value = data.get(name)
        if value is None:
            return default
        try:
            # a number is a number: a text that looks like one is not taken for it
            number = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else float("nan")
        except OverflowError:
            number = float("nan")
        if not math.isfinite(number) or not least <= number <= most:
            raise ValueError(f"{name} must be a number, {least:g} or more" + (f", up to {most:g}" if most < math.inf else ""))
        return number

    @staticmethod
    def _step(data: Dict[str, Any]) -> Optional[int]:
        """The caller's sequence number, or None when none is given. One that is no whole number, 0 or more, is refused."""
        step = data.get("step")
        if step is None:
            return None
        if isinstance(step, bool) or not isinstance(step, int) or step < 0:
            raise ValueError("step must be a whole number, 0 or more")
        return step

    def _worker_load(self, worker: Dict[str, Any]) -> float:
        assigned = sum(
            1 for job in self.jobs.values()
            if job.get("worker_id") == worker["worker_id"]
            and job.get("state") in ("assigned", "accepted", "in_progress")
        )
        return min(1.0, assigned / max(1, worker.get("capacity", 1)))

    @staticmethod
    def _point(location: Any, whose: str) -> Optional[tuple]:
        """(lat, lng) of a location, or None when none is given. One that is given in another form is refused."""
        if location is None or location == {}:
            return None
        if not isinstance(location, dict) or location.get("lat") is None or location.get("lng") is None:
            raise ValueError(f"{whose} location must be given as {{\"lat\": ..., \"lng\": ...}}")
        try:
            lat, lng = (float(location[k]) if isinstance(location[k], (int, float)) and not isinstance(location[k], bool) else float("nan")
                        for k in ("lat", "lng"))
        except OverflowError:
            lat = lng = float("nan")
        if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
            raise ValueError(f"{whose} location must give lat from -90 to 90 and lng from -180 to 180")
        return lat, lng

    def _distance(self, worker: Dict[str, Any], job: Dict[str, Any]) -> tuple:
        """How far this worker is from the job, in km, and where that figure comes from."""
        here, there = self._point(worker.get("location"), "the worker's"), self._point(job.get("location"), "the job's")
        if here and there:
            return haversine_km(*here, *there), "the worker's and the job's locations"
        if job.get("distance_km_given", bool(job.get("distance_km"))):
            return float(job["distance_km"]), "the job's distance_km, said for every worker"
        return None, "not given: no location of the worker and the job, and no distance_km"

    def _score_worker(self, worker: Dict[str, Any], job: Dict[str, Any]) -> Dict[str, Any]:
        weights = self.config.get("score_weights") or DEFAULT_WEIGHTS
        skills = set(job.get("required_skills") or [])
        have = set(worker.get("skills") or [])
        skill_score = 1.0 if not skills else (len(skills & have) / len(skills)) if skills else 1.0
        distance, distance_from = self._distance(worker, job)
        max_distance = float(self.config.get("max_distance_km") or 30.0)
        # a distance no one gave counts as the farthest, never as next door
        distance_score = 0.0 if distance is None or max_distance <= 0 else max(0.0, 1.0 - distance / max_distance)
        load = self._worker_load(worker)
        load_score = 1.0 - load
        reputation = min(max(float(worker.get("reputation", 0.5)), 0.0), 1.0)
        total = (
            weights["skills"] * skill_score
            + weights["distance"] * distance_score
            + weights["load"] * load_score
            + weights["reputation"] * reputation
        )
        return {
            "score": round(total, 4),
            "components": {
                "skills": round(skill_score, 4),
                "distance": round(distance_score, 4),
                "load": round(load_score, 4),
                "reputation": round(reputation, 4),
            },
            "distance_km": None if distance is None else round(distance, 3),
            "distance_from": distance_from,
        }

    # ----------------------------------------------------------- operations
    def _register_worker(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["worker_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        worker_id = data["worker_id"]
        capacity = self._number(data, "capacity", 1, 1)
        if capacity != int(capacity):
            raise ValueError("capacity must be a whole number of jobs")
        if not isinstance(data.get("active", True), bool):
            raise ValueError("active must be true or false")
        self._point(data.get("location"), "the worker's")
        record = {
            "worker_id": worker_id,
            "skills": self._skills(data, "skills"),
            "location": data.get("location") or {},
            "capacity": int(capacity),
            "reputation": self._number(data, "reputation", 0.5, 0, 1),
            "active": data.get("active", True),
        }
        existing = self.workers.get(worker_id)
        if existing is not None:
            # What is said again replaces what was there; what is not said stays.
            changed = [name for name in ("skills", "location", "capacity", "reputation", "active") if data.get(name) is not None and record[name] != existing[name]]
            if not changed:
                return {**existing["public"], "idempotent": True}
            existing.update({name: record[name] for name in changed})
            existing["public"] = {**existing["public"], "skills": existing["skills"], "capacity": existing["capacity"]}
            return {**existing["public"], "changed": changed}
        public = {
            "status": "success",
            "operation": "register_worker",
            "worker_id": worker_id,
            "skills": record["skills"],
            "capacity": record["capacity"],
        }
        record["public"] = public
        self.workers[worker_id] = record
        return public

    def _register_job(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["job_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        job_id = data["job_id"]
        self._point(data.get("location"), "the job's")
        record = {
            "job_id": job_id,
            "required_skills": self._skills(data, "required_skills"),
            "location": data.get("location") or {},
            "distance_km": self._number(data, "distance_km", 0.0, 0),
            "distance_km_given": data.get("distance_km") is not None,
            "state": "open",
            "worker_id": None,
        }
        existing = self.jobs.get(job_id)
        if existing is not None:
            other = [name for name in ("required_skills", "location", "distance_km") if data.get(name) is not None and record[name] != existing[name]]
            # a distance said now for a job that was registered without one is another distance, also when it is 0
            if "distance_km" not in other and record["distance_km_given"] and not existing.get("distance_km_given", bool(existing.get("distance_km"))):
                other.append("distance_km")
            if other:
                raise ValueError(f"job {str(job_id)[:60]!r} is registered already with another {', '.join(other)}; nothing was changed")
            # the job as it stands now: one that ended is not said to be open
            return {**existing["public"], "state": existing["state"], "idempotent": True}
        public = {
            "status": "success",
            "operation": "register_job",
            "job_id": job_id,
            "state": "open",
        }
        record["public"] = public
        self.jobs[job_id] = record
        return public

    def _match(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["job_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        job = self.jobs.get(data["job_id"])
        if job is None:
            return {"status": "error", "error": "job_not_found", "job_id": data["job_id"]}
        if job["state"] != "open":
            return {"status": "error", "error": f"job_not_open: {job['state']}"}
        scored: List[Dict[str, Any]] = []
        for worker in self.workers.values():
            if not worker["active"]:
                continue
            if self._worker_load(worker) >= 1.0:
                continue
            scoring = self._score_worker(worker, job)
            scored.append(
                {
                    "worker_id": worker["worker_id"],
                    "skills": worker["skills"],
                    "capacity": worker["capacity"],
                    **scoring,
                }
            )
        scored.sort(key=lambda s: s["score"], reverse=True)
        return {
            "status": "success",
            "operation": "match",
            "job_id": data["job_id"],
            "candidates": scored,
            "count": len(scored),
        }

    def _assign(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["job_id", "worker_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        job = self.jobs.get(data["job_id"])
        if job is None:
            return {"status": "error", "error": "job_not_found"}
        worker = self.workers.get(data["worker_id"])
        if worker is None:
            return {"status": "error", "error": "worker_not_found"}
        if not worker["active"]:
            return {"status": "error", "error": "worker_inactive"}
        if self._worker_load(worker) >= 1.0:
            return {"status": "error", "error": "worker_at_capacity"}
        if job["state"] != "open":
            return {"status": "error", "error": f"job_not_open: {job['state']}"}
        job["state"] = "assigned"
        job["worker_id"] = data["worker_id"]
        job["assigned_step"] = self._step(data) or 0
        return {
            "status": "success",
            "operation": "assign",
            "job_id": data["job_id"],
            "worker_id": data["worker_id"],
            "state": "assigned",
        }

    def _respond(self, data: Dict[str, Any], response: str) -> Dict[str, Any]:
        missing = self._require(data, ["job_id", "worker_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        job = self.jobs.get(data["job_id"])
        if job is None:
            return {"status": "error", "error": "job_not_found"}
        if job.get("worker_id") is None:
            return {"status": "error", "error": f"job_not_assigned: {job['state']}"}
        if job.get("worker_id") != data["worker_id"]:
            return {"status": "error", "error": "job_assigned_to_other_worker"}
        if job["state"] != "assigned":
            return {"status": "error", "error": f"job_not_assigned: {job['state']}"}
        timeout = int(self.config.get("accept_timeout_steps") or 50)
        at = int(job.get("assigned_step", 0))
        step = self._step(data)
        if step is not None and step < at:
            raise ValueError(f"step {step} is before step {at}, at which the job was assigned")
        elapsed = (at if step is None else step) - at
        if elapsed > timeout:
            job["state"] = "open"
            job["worker_id"] = None
            return {
                "status": "error",
                "error": "accept_timeout_expired",
                "job_id": data["job_id"],
                "state": "open",
            }
        job["state"] = response
        return {
            "status": "success",
            "operation": response,
            "job_id": data["job_id"],
            "worker_id": data["worker_id"],
            "state": response,
        }

    def _release(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["job_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        job = self.jobs.get(data["job_id"])
        if job is None:
            return {"status": "error", "error": "job_not_found"}
        if job["state"] in ("completed", "cancelled"):
            return {"status": "error", "error": f"job_already_{job['state']}"}
        job["state"] = "open"
        job["worker_id"] = None
        return {
            "status": "success",
            "operation": "release",
            "job_id": data["job_id"],
            "state": "open",
        }

    def _finish(self, data: Dict[str, Any], end: str) -> Dict[str, Any]:
        """A job is completed by the worker who accepted it, or cancelled; either way its worker is free of it."""
        keys = ["job_id", "worker_id"] if end == "completed" else ["job_id"]
        missing = self._require(data, keys)
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        job = self.jobs.get(data["job_id"])
        if job is None:
            return {"status": "error", "error": "job_not_found"}
        if job["state"] in ("completed", "cancelled"):
            return {"status": "error", "error": f"job_already_{job['state']}"}
        if end == "completed" and job.get("worker_id") is None:
            return {"status": "error", "error": f"job_not_accepted: {job['state']}"}
        if end == "completed" and job.get("worker_id") != data["worker_id"]:
            return {"status": "error", "error": "job_assigned_to_other_worker"}
        if end == "completed" and job["state"] not in ("accepted", "in_progress"):
            return {"status": "error", "error": f"job_not_accepted: {job['state']}"}
        job["state"] = end
        return {
            "status": "success",
            "operation": "complete" if end == "completed" else "cancel",
            "job_id": data["job_id"],
            "worker_id": job["worker_id"],
            "state": end,
        }

    def _status(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["job_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        job = self.jobs.get(data["job_id"])
        if job is None:
            return {"status": "error", "error": "job_not_found"}
        return {
            "status": "success",
            "operation": "status",
            "job_id": data["job_id"],
            "state": job["state"],
            "worker_id": job["worker_id"],
        }
