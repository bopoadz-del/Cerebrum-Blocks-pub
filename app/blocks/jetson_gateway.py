"""Jetson Gateway Block - Edge computing gateway for construction actions on NVIDIA Jetson fleet

An action goes to a device; where that one does not answer, to the next. Where none answers it may run on this machine, but only when the product names it in
``local_actions``: a request never chooses what runs here. It then goes to the construction container and to nothing else,
with a file only from ``files_folder`` (or DATA_DIR).
"""

import os
import time
import uuid
import asyncio
from typing import Any, Dict, List, Optional
from app.core.one_source import in_folder
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


class JetsonGatewayBlock(UniversalBlock):
    name = "jetson_gateway"
    version = "1.0.0"
    description = "Edge computing gateway: dispatch construction actions to NVIDIA Jetson fleet with OTA, health monitoring, parallel execution"
    layer = 2
    tags = ["infrastructure", "edge", "jetson", "iot", "gateway", "construction"]
    requires = []

    default_config = {
        "timeout_seconds": 30,
        "max_parallel": 4,
        "fleet_registry_env": "JETSON_FLEET_REGISTRY",
        # The actions of the construction container that may run on this machine when no device answers. The product's to say.
        "local_actions": [],
        # The one folder a local action may read a file from. None: DATA_DIR.
        "files_folder": None,
    }
    # Said beside the input only; the same words inside a request change nothing.
    call_config_keys = ("timeout_seconds", "max_parallel", "local_actions", "files_folder")
    one_call = True

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"action_name": "drawing_qto", "file_path": "/data/plan.dxf", "parameters": {}}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "structured_json", "type": "json", "label": "Result"},
                {"name": "execution_time_ms", "type": "number", "label": "Exec Time (ms)"},
                {"name": "device_id", "type": "text", "label": "Device"},
                {"name": "mode", "type": "text", "label": "Mode"},
            ],
        },
        "quick_actions": [
            {"icon": "🔌", "label": "Fleet Health", "prompt": "Check fleet health status"},
            {"icon": "🚀", "label": "Deploy OTA", "prompt": "Deploy OTA update to all devices"},
            {"icon": "📊", "label": "Fleet Status", "prompt": "Show device status and load"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self._fleet: Dict[str, Dict] = {}
        self._fleet_problem: Optional[str] = None
        self._load_fleet_from_env()

    def _load_fleet_from_env(self):
        env_key = self.config.get("fleet_registry_env", "JETSON_FLEET_REGISTRY")
        raw = os.environ.get(env_key, "")
        if raw:
            import json
            try:
                fleet = json.loads(raw)
                if not isinstance(fleet, dict) or not all(isinstance(d, dict) for d in fleet.values()):
                    raise ValueError("it must be an object of device id to {url}")
                self._fleet = fleet
            except ValueError as exc:
                self._fleet_problem = f"{env_key} could not be read: {exc}"
        # Also check individual JETSON_DEVICE_* env vars
        for key, val in os.environ.items():
            if key.startswith("JETSON_DEVICE_"):
                device_id = key[len("JETSON_DEVICE_"):].lower()
                self._fleet[device_id] = {"url": val, "status": "unknown"}

    @only_what_is_said(bare="action_name")
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}

        action_name = data.get("action_name") or params.get("action_name") or data.get("text") or data.get("input")
        file_path = data.get("file_path") or params.get("file_path")
        parameters = data.get("parameters") or {}
        if not isinstance(parameters, dict):
            return {"status": "error", "error": "parameters must be an object"}

        if not action_name:
            return {"status": "error", "error": "action_name is required: an action for a device, or fleet_status, fleet_health, ota_deploy, parallel_execute, help"}
        if action_name == "help":
            devices = [{"id": device_id, **d} for device_id, d in self._fleet.items()]
            return {
                "status": "success",
                "mode": "help",
                "fleet_size": len(devices),
                "devices": [
                    {"id": d.get("id"), "name": d.get("name"), "status": d.get("status", "unknown")}
                    for d in devices
                ],
                "fleet_problem": self._fleet_problem,
                "available_actions": [
                    "fleet_status", "fleet_health", "ota_deploy", "parallel_execute"
                ],
                "note": "Provide action_name to execute a command on the Jetson fleet.",
            }

        # Special meta-actions
        if action_name == "fleet_health":
            return await self._fleet_health()
        if action_name == "fleet_status":
            return await self._fleet_status()
        if action_name == "ota_deploy":
            return await self._ota_deploy(data, params)
        if action_name == "parallel_execute":
            return await self._parallel_execute(data.get("actions", []), params)

        # Route single action
        device_id = data.get("device_id") or params.get("device_id")
        return await self._dispatch(action_name, file_path, parameters, device_id)

    async def _dispatch(
        self,
        action_name: str,
        file_path: Optional[str],
        parameters: Dict,
        preferred_device: Optional[str] = None,
    ) -> Dict:
        start_ms = int(time.time() * 1000)

        if not isinstance(action_name, str) or not action_name.strip():
            return {"status": "error", "error": "action_name is required"}
        if preferred_device and preferred_device not in self._fleet:
            return {"status": "error", "error": f"device {preferred_device!r} is not in the fleet", "devices": sorted(self._fleet)}
        said = self._fleet_problem or "no device is set up or fit"
        without_answer = []
        for device_id in [preferred_device] if preferred_device else list(self._fleet):
            result = await self._call_device({**self._fleet[device_id], "id": device_id}, action_name, file_path, parameters)
            if result.get("status") == "success":
                return {**result, "devices_without_answer": without_answer} if without_answer else result
            if result.get("mode") == "edge":  # it had the action and says what became of it: no other device repeats it
                said = "; ".join([*without_answer, f"device {device_id} answered: {result.get('error') or result.get('status')}"])
                break
            without_answer.append(f"device {device_id} answered: {result.get('error')}")
            said = "; ".join(without_answer)

        # On this machine: only what the product named.
        if action_name in (self.config.get("local_actions") or ()):
            result = await self._local_fallback(action_name, file_path, parameters, start_ms)
            return {**result, "edge_error": said}

        return {
            "status": "error",
            "error": f"'{action_name}' did not run: {said}, and the product does not name it in local_actions",
            "device_id": "none",
            "execution_time_ms": int(time.time() * 1000) - start_ms,
        }

    async def _call_device(
        self, device: Dict, action_name: str, file_path: Optional[str], parameters: Dict
    ) -> Dict:
        start_ms = int(time.time() * 1000)
        try:
            import httpx
            payload = {
                "block": "construction",
                "input": {"file_path": file_path, "action_name": action_name},
                "params": {"action": action_name, **parameters},
            }
            timeout = float(self.config.get("timeout_seconds", 30))
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{device['url']}/execute",
                    json=payload,
                    headers={"X-Device-ID": device.get("id", "unknown")},
                )
            if resp.status_code == 200:
                body = resp.json()
                if not isinstance(body, dict):
                    raise ValueError("the device's answer is no object")
                body["device_id"] = device.get("id", "unknown")
                body["mode"] = "edge"
                body["execution_time_ms"] = int(time.time() * 1000) - start_ms
                device["status"] = "healthy"
                return body
            device["status"] = f"http_{resp.status_code}"
        except Exception as e:
            device["status"] = f"error: {e}"
        return {"status": "error", "error": device["status"]}

    async def _local_fallback(
        self, action_name: str, file_path: Optional[str], parameters: Dict, start_ms: int
    ) -> Dict:
        failed = {"status": "error", "device_id": "local", "mode": "local_construction_container"}
        input_data: Dict[str, Any] = {"action": action_name}
        if file_path:
            path = self._file_in_folder(file_path)
            if path is None:
                return {**failed, "error": "the file is not in the product's folder (files_folder or DATA_DIR)"}
            input_data["file_path"] = path
        container = self.resolve_block("construction")
        if container is None:
            return {**failed, "error": "the construction container is not installed here"}
        result = await container.process(input_data, {**parameters, "action": action_name})
        return {
            "status": result.get("status", "success"),
            **({"error": result.get("error")} if result.get("error") else {}),
            "structured_json": result,
            "execution_time_ms": int(time.time() * 1000) - start_ms,
            "device_id": "local",
            "mode": "local_construction_container",
        }

    def _file_in_folder(self, file_path: Any) -> Optional[str]:
        """The file's full path when it lies in the folder the product named, else None."""
        folder = self.config.get("files_folder") or os.environ.get("DATA_DIR")
        if not folder or not isinstance(file_path, str):
            return None
        full = os.path.realpath(os.path.join(os.path.realpath(folder), file_path))
        return full if in_folder(full, folder) else None

    async def _parallel_execute(self, actions: List[Dict], params: Dict) -> Dict:
        if not isinstance(actions, list) or not actions or not all(isinstance(a, dict) for a in actions):
            return {"status": "error", "error": "parallel_execute needs 'actions', a list of objects with an action_name"}
        max_parallel = max(1, int(self.config.get("max_parallel", 4)))
        # A device said for the whole call holds for each of its actions.
        everywhere = params.get("device_id")
        start_ms = int(time.time() * 1000)

        sem = asyncio.Semaphore(max_parallel)

        async def run_one(action_spec: Dict) -> Dict:
            async with sem:
                if everywhere and action_spec.get("device_id") not in (None, everywhere):
                    return {"status": "error", "error": "device_id is said for the whole call and differently for this action"}
                return await self._dispatch(
                    action_spec.get("action_name", ""),
                    action_spec.get("file_path"),
                    action_spec.get("parameters") or {},
                    everywhere or action_spec.get("device_id"),
                )

        tasks = [asyncio.create_task(run_one(a)) for a in actions]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        final = []
        for i, r in enumerate(results):
            if isinstance(r, Exception):
                final.append({"status": "error", "error": str(r), "action": actions[i].get("action_name")})
            else:
                r["action"] = actions[i].get("action_name")
                final.append(r)

        success_count = sum(1 for r in final if r.get("status") == "success")
        return {
            "status": "success" if success_count == len(actions) else "partial" if success_count else "error",
            **({} if success_count else {"error": "none of the actions was carried out"}),
            "structured_json": {"results": final},
            "failed_count": len(actions) - success_count,
            "execution_time_ms": int(time.time() * 1000) - start_ms,
            "device_id": "parallel",
            "mode": "parallel",
            "total_actions": len(actions),
            "success_count": success_count,
        }

    async def _fleet_health(self) -> Dict:
        if not self._fleet:
            return {
                "status": "success",
                "fleet_size": 0,
                "devices": [],
                "mode": "no_fleet_configured",
                "fleet_problem": self._fleet_problem,
                "hint": "Set JETSON_DEVICE_<id>=http://host:port env vars to register devices",
            }
        health = []
        for device_id, device in self._fleet.items():
            device_entry = {"id": device_id, "url": device.get("url", ""), "status": "unknown"}
            try:
                import httpx
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.get(f"{device['url']}/health")
                    device_entry["status"] = "healthy" if resp.status_code == 200 else f"http_{resp.status_code}"
                    if resp.status_code == 200:
                        device_entry.update(resp.json())
            except Exception as e:
                device_entry["status"] = f"unreachable: {e}"
            health.append(device_entry)

        healthy = sum(1 for d in health if d["status"] == "healthy")
        return {
            "status": "success",
            "fleet_size": len(health),
            "healthy_count": healthy,
            "devices": health,
            "device_id": "gateway",
            "mode": "fleet_health",
        }

    async def _fleet_status(self) -> Dict:
        health = await self._fleet_health()
        return {
            **health,
            "mode": "fleet_status",
            "config": {
                "max_parallel": self.config.get("max_parallel"),
                "timeout_seconds": self.config.get("timeout_seconds"),
                "local_actions": list(self.config.get("local_actions") or []),
            },
        }

    async def _ota_deploy(self, data: Dict, params: Dict) -> Dict:
        version = data.get("version")
        if not isinstance(version, str) or not version.strip():
            return {"status": "error", "error": "version is required: a fleet is not updated to a version nobody named"}
        if not self._fleet:
            return {"status": "error", "error": self._fleet_problem or "no device is set up: nothing was deployed"}
        target_devices = data.get("devices") or list(self._fleet.keys())
        results = []
        for device_id in target_devices:
            device = self._fleet.get(device_id)
            if not device:
                results.append({"device_id": device_id, "status": "not_found"})
                continue
            try:
                import httpx
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.post(
                        f"{device['url']}/ota/deploy",
                        json={"version": version},
                    )
                results.append({
                    "device_id": device_id,
                    "status": "deployed" if resp.status_code == 200 else f"http_{resp.status_code}",
                    "version": version,
                })
            except Exception as e:
                results.append({"device_id": device_id, "status": f"error: {e}"})

        deployed = sum(1 for r in results if r["status"] == "deployed")
        return {
            "status": "success" if deployed == len(results) else "partial" if deployed else "error",
            **({} if deployed else {"error": "no device took the version"}),
            "devices_deployed": deployed,
            "mode": "ota_deploy",
            "version": version,
            "device_id": "gateway",
            "devices_targeted": len(target_devices),
            "results": results,
        }
