"""Webhook Block - Outgoing webhooks"""
import asyncio
import hashlib
import hmac
import json
import os
import time
from typing import Any, Dict

from app.core.kept import kept
from app.core.universal_base import UniversalBlock
from app.core.url_guard import UnsafeURLError, validate_public_url


class _Endpoints:
    """The registered endpoints, held only while they are read or changed: a slow receiver holds up no other call."""

    keeps = ("endpoints",)

    def __init__(self, name: str, config: Any):
        self.name, self.config = name, config
        self.endpoints: Dict[str, Dict[str, Any]] = {}


class WebhookBlock(UniversalBlock):
    """Outgoing webhooks with retries and signatures"""
    name = "webhook"
    version = "1.0.0"
    # `requires = ["config", "queue"]` previously named two blocks that
    # don't exist in BLOCK_REGISTRY — `config` was never built, and there
    # is no queue block (async_processor exists but uses a different
    # interface). Drop both: webhooks send synchronously inline.
    requires = []
    layer = 5  # Integration layer
    tags = ["webhook", "http", "integration"]
    description = (
        "Sends webhooks at once, with retries, to public addresses only. Registered endpoints are kept under DATA_DIR, "
        "their signing secrets with them. The signature is the HMAC-SHA256 of the body as sent, by the secret of the "
        "endpoint, of the call, or of the product (config, or WEBHOOK_SECRET); without one nothing is signed. An event "
        "answers for each endpoint whether it was delivered"
    )
    one_call = True
    call_config_keys = ("timeout", "retries")
    default_config = {
        "timeout": 30,
        "retries": 3,
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self.secret = self.config.get("secret") or os.getenv("WEBHOOK_SECRET", "")
        self._kept = _Endpoints(self.name, self.config)

    @property
    def endpoints(self) -> Dict[str, Dict[str, Any]]:
        return self._kept.endpoints  # name -> {url, events, secret}

    @property
    def max_retries(self) -> int:
        return int(self.config.get("max_retries", self.config.get("retries", 3)))

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        input_data, problem = self.input_object(input_data)
        if problem:
            return {"error": problem}
        action = (params or {}).get("action") or input_data.get("action")
        if action == "register":
            return await self._register_webhook(input_data)
        elif action == "send":
            return await self._send_webhook(input_data)
        elif action == "trigger":
            return await self._trigger_event(input_data)
        elif action == "list":
            return await self._list_webhooks()
        return {"error": "Unknown action"}
    
    async def _register_webhook(self, data: Dict) -> Dict:
        """Register a webhook endpoint"""
        name = data.get("name")
        url = data.get("url")
        events = data.get("events", ["*"])  # ["user.created", "payment.received"]
        secret = data.get("secret") or self.secret
        if not isinstance(name, str) or not name.strip():
            return {"error": "'name' is required"}
        if not isinstance(events, list) or not events or not all(isinstance(e, str) and e for e in events):
            return {"error": "'events' must be a list of event names, or ['*']"}
        # Whether the address is public is checked at each sending: it can change.
        if not isinstance(url, str) or not url.lower().startswith(("https://", "http://")):
            return {"error": "'url' must be an http or https address"}

        async with kept(self._kept) as in_a_file:
            replaced = name in self.endpoints
            self.endpoints[name] = {
                "name": name,
                "url": url,
                "events": events,
                "secret": secret,
                "created": time.time()
            }

        return {
            **({"replaced": True} if replaced else {}),
            "registered": True,
            "name": name,
            "url": url,
            "events": events,
            **({} if in_a_file else {"kept": "in memory only: gone when this program ends or the block is made anew; name a file with store_path or DATA_DIR"}),
        }
    
    async def _send_webhook(self, data: Dict) -> Dict:
        """Send webhook to specific URL"""
        url = data.get("url")
        payload = data.get("payload")
        if payload is None:
            return {"error": "'payload' is required: what is sent", "url": url}
        secret = data.get("secret") or self.secret
        headers = dict(data.get("headers") or {})

        # SSRF guard — only POST to a public host (not loopback / internal).
        try:
            url = await asyncio.to_thread(validate_public_url, url)
        except UnsafeURLError as e:
            return {"error": f"Unsafe webhook URL: {e}", "url": url}

        # The signature is over the bytes that are sent, so that the receiver
        # can check it.
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as e:
            return {"error": f"the payload is no JSON: {e}", "url": url}
        for name in [n for n in headers if n.lower() in ("content-type", "x-webhook-signature", "x-webhook-timestamp")]:
            del headers[name]
        headers.update({
            "Content-Type": "application/json",
            "X-Webhook-Timestamp": str(int(time.time()))
        })
        if secret:
            headers["X-Webhook-Signature"] = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        
        # Send with retries
        for attempt in range(self.max_retries):
            try:
                import aiohttp
                
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        url,
                        data=body,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=float(self.config.get("timeout", 30))),
                        allow_redirects=False,
                    ) as resp:
                        if 300 <= resp.status < 400:  # a redirect is not followed, so nobody took the message
                            return {
                                "error": f"HTTP {resp.status}: the address sends elsewhere, {(resp.headers.get('Location') or 'without saying where')[:300]}; "
                                         "it is not followed and nothing was delivered. Register the new address",
                                "url": url,
                                "status": resp.status,
                                "attempts": attempt + 1
                            }
                        if resp.status < 300:
                            return {
                                "sent": True,
                                "url": url,
                                "status": resp.status,
                                "attempt": attempt + 1
                            }
                        else:
                            error_body = await resp.text()
                            if attempt < self.max_retries - 1:
                                await asyncio.sleep(2 ** attempt)  # Exponential backoff
                                continue
                            return {
                                "error": f"HTTP {resp.status}: {error_body}",
                                "url": url,
                                "attempts": self.max_retries
                            }
                            
            except Exception as e:
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                return {
                    "error": f"Failed after {self.max_retries} attempts: {str(e)}",
                    "url": url
                }

        # Reached only if the retry loop never ran (max_retries <= 0).
        return {"error": "Webhook not sent — max_retries must be >= 1", "url": url}

    async def _trigger_event(self, data: Dict) -> Dict:
        """Trigger event to all registered webhooks"""
        event = data.get("event")  # e.g., "user.created"
        payload = data.get("payload", {})
        if not isinstance(event, str) or not event.strip():
            return {"error": "'event' is required"}
        if not isinstance(payload, dict):
            return {"error": "'payload' must be an object"}

        async with kept(self._kept):
            endpoints = [dict(e) for e in self.endpoints.values()]
        results = []
        for endpoint in endpoints:
            # Check if webhook subscribed to this event
            if "*" not in endpoint["events"] and event not in endpoint["events"]:
                continue
            result = await self._send_webhook({
                "url": endpoint["url"],
                "payload": {**payload, "event": event},
                "secret": endpoint["secret"]
            })
            results.append({"name": endpoint["name"], **result})

        failed = [r["name"] for r in results if not r.get("sent")]
        return {
            "event": event,
            "triggered": len(results),
            "delivered": len(results) - len(failed),
            "results": results,
            **({"error": f"not delivered to {', '.join(failed)}"} if failed else {}),
            **({"status": "partial"} if failed and len(failed) < len(results) else {}),
        }

    async def _list_webhooks(self) -> Dict:
        """List registered webhooks"""
        async with kept(self._kept):
            endpoints = [dict(e) for e in self.endpoints.values()]
        return {
            "webhooks": [
                {"name": w["name"], "url": w["url"], "events": w["events"]}
                for w in endpoints
            ],
            "count": len(endpoints)
        }

    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["endpoints"] = len(self.endpoints)
        h["max_retries"] = self.max_retries
        return h
