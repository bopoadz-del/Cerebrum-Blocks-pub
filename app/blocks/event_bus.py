"""Event Bus Block - Request/Response messaging between blocks

A subscriber is a Python function, and a function is in no file: a subscription lives in this bus object, in this program.
The adapter's run() keeps one bus for the program, so what one call subscribes the next one reaches. Another program, or
this one after a restart, has no subscribers; each publish says how many it reached. An event that reached nobody is not
delivered later.
"""

import asyncio
import inspect
import logging
import time
import uuid
from typing import Any, Dict, Optional
from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)


class EventBusBlock(UniversalBlock):
    """Async block-to-block messaging with request/response pattern."""

    name = "event_bus"
    version = "1.0.0"
    description = (
        "Event bus inside one program: publish to functions that subscribed in it, request and response with a timeout. "
        "Subscriptions are in memory and end with the program; an event nobody hears is not kept for later."
    )
    layer = 5
    tags = ["interface", "messaging", "events", "core"]
    requires = []

    default_config = {
        "default_timeout": 30,
        "max_pending": 1000
    }

    # How long a request waits for its response is the caller's to choose;
    # the pending/history cap is a resource limit.
    call_config_keys = ("default_timeout",)

    ACTIONS = ("publish", "subscribe", "request", "respond", "get_topology")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('get_topology',)
    MAX_TIMEOUT = 300

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"topic": "chat.response", "payload": {}}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "status", "type": "text", "label": "Status"},
                {"name": "topic", "type": "text", "label": "Topic"},
                {"name": "correlation_id", "type": "text", "label": "Correlation ID"},
                {"name": "delivered", "type": "number", "label": "Delivered"},
            ],
        },
        "params": [
            {
                "name": "action",
                "type": "select",
                "label": "Action",
                "options": list(ACTIONS),
                "default": "publish",
            },
            {"name": "default_timeout", "type": "number", "label": "Default Timeout", "default": 30},
        ],
        "quick_actions": [
            {"icon": "📢", "label": "Publish Event", "prompt": '{"topic":"chat.response","payload":{}}'},
            {"icon": "📋", "label": "Topology", "prompt": "Get event bus topology"},
        ],
    }

    def __init__(self, hal_block=None, config=None):
        super().__init__(hal_block, config)
        self._subscribers = {}  # topic -> [handlers]
        self._pending = {}      # correlation_id -> asyncio.Future
        self._event_history = []

    @staticmethod
    def _refuse(error: str, **extra) -> Dict:
        return {"status": "error", "error": error, **extra}

    @staticmethod
    def _field(name: str, input_data: Any, params: Dict, default: Any = None) -> Any:
        """A request field from params first, then the input object."""
        if params.get(name) is not None:
            return params[name]
        if isinstance(input_data, dict) and input_data.get(name) is not None:
            return input_data[name]
        return default

    @staticmethod
    def _topic_problem(topic: Any) -> Optional[str]:
        if not isinstance(topic, str) or not topic.strip():
            return "topic required (a non-empty string)"
        if "*" in topic[:-1]:
            return "'*' is only allowed as the last character of a topic pattern"
        return None

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if input_data is not None and not isinstance(input_data, dict):
            return self._refuse(
                f"event_bus input must be an object (got {type(input_data).__name__})"
            )
        action = params.get("action")
        if not action and isinstance(input_data, dict):
            action = input_data.get("action")
        action = action or "publish"
        if action == "publish":
            return await self._publish(input_data, params)
        elif action == "subscribe":
            return await self._subscribe(input_data, params)
        elif action == "request":
            return await self._request(input_data, params)
        elif action == "respond":
            return await self._respond(input_data, params)
        elif action == "get_topology":
            return self._get_topology()
        return self._refuse(f"Unknown action: {action}", valid_actions=list(self.ACTIONS))

    async def _publish(self, input_data: Dict, params: Dict) -> Dict:
        topic = self._field("topic", input_data, params)
        problem = self._topic_problem(topic)
        if problem:
            return self._refuse(problem)
        if topic.endswith("*"):
            return self._refuse("publish to a concrete topic, not a pattern")
        payload = self._field("payload", input_data, params, {})
        correlation_id = self._field("correlation_id", input_data, params)
        if correlation_id is not None and (not isinstance(correlation_id, str) or not correlation_id):
            return self._refuse("correlation_id must be a non-empty string")

        cid = correlation_id or str(uuid.uuid4())[:16]
        event = {
            "topic": topic,
            "correlation_id": cid,
            "payload": payload,
            "timestamp": time.time()
        }
        self._event_history.append(event)
        if len(self._event_history) > self.config.get("max_pending", 1000):
            self._event_history.pop(0)

        # Notify subscribers
        handlers = list(self._subscribers.get(topic, []))
        for sub_topic, sub_handlers in self._subscribers.items():
            if sub_topic.endswith("*") and topic.startswith(sub_topic[:-1]):
                handlers.extend(sub_handlers)

        # Delivered: the handler took it and ended without an error, an async one too.
        taken = await asyncio.gather(*(self._hand(handler, event) for handler in handlers))
        delivered = sum(taken)
        failed = len(taken) - delivered

        return {
            "status": "success",
            "published": True,
            "topic": topic,
            "correlation_id": cid,
            "delivered": delivered,
            "handler_errors": failed,
        }

    @staticmethod
    async def _hand(handler: Any, event: Dict) -> bool:
        try:
            out = handler(event)
            if inspect.isawaitable(out):
                await out
            return True
        except Exception:
            logger.exception("event_bus: handler raised on topic=%s", event["topic"])
            return False

    async def _subscribe(self, input_data: Dict, params: Dict) -> Dict:
        topic = self._field("topic", input_data, params)
        problem = self._topic_problem(topic)
        if problem:
            return self._refuse(problem)
        handler = self._field("handler", input_data, params)
        if not callable(handler):
            # A subscription is an in-process callable; a JSON value cannot
            # receive events, so registering one would only pretend.
            return self._refuse(
                "handler must be a callable (subscriptions are in-process; "
                "a JSON caller cannot receive events)"
            )
        self._subscribers.setdefault(topic, []).append(handler)
        return {
            "status": "success",
            "subscribed": True,
            "topic": topic,
            "total_subscribers": len(self._subscribers[topic]),
            "lives": "in this bus, in this program: not kept over a restart, not known to another program",
        }

    async def _request(self, input_data: Dict, params: Dict) -> Dict:
        target_block = self._field("target_block", input_data, params)
        if not isinstance(target_block, str) or not target_block.strip():
            return self._refuse("target_block required (a non-empty string)")
        payload = self._field("payload", input_data, params, {})
        timeout = self._field("timeout", input_data, params, self.config.get("default_timeout", 30))
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
                or not 0 < timeout <= self.MAX_TIMEOUT:
            return self._refuse(f"timeout must be a number of seconds in (0, {self.MAX_TIMEOUT}]")
        if len(self._pending) >= self.config.get("max_pending", 1000):
            return self._refuse("too many pending requests", pending=len(self._pending))

        correlation_id = str(uuid.uuid4())[:16]
        future = asyncio.get_event_loop().create_future()
        self._pending[correlation_id] = future

        async def ask() -> Dict:
            published = await self._publish({}, {
                "topic": f"request.{target_block}",
                "payload": {
                    "from": self.name,
                    "cid": correlation_id,
                    "payload": payload
                },
                "correlation_id": correlation_id
            })
            if published.get("delivered", 0) == 0:
                # Nobody is listening: waiting out the timeout would only delay
                # the same answer.
                why = "every responder failed on" if published.get("handler_errors") else "no responder subscribed to"
                return self._refuse(f"{why} request.{target_block}", correlation_id=correlation_id)
            return {"status": "success", "correlation_id": correlation_id, "response": await future}

        try:
            return await asyncio.wait_for(ask(), timeout=timeout)
        except asyncio.TimeoutError:
            return {
                "status": "error",
                "error": "timeout",
                "correlation_id": correlation_id,
                "timeout_after": timeout
            }
        finally:
            self._pending.pop(correlation_id, None)

    async def _respond(self, input_data: Dict, params: Dict) -> Dict:
        correlation_id = self._field("correlation_id", input_data, params) \
            or self._field("cid", input_data, params)
        if not isinstance(correlation_id, str) or not correlation_id:
            return self._refuse("correlation_id required (a non-empty string)")
        response = self._field("response", input_data, params, {})
        future = self._pending.pop(correlation_id, None)
        if future and not future.done():
            # The request may wait in another call's loop, in another thread: only through that loop is it woken.
            try:
                future.get_loop().call_soon_threadsafe(lambda: future.done() or future.set_result(response))
            except RuntimeError:  # that loop has ended: nobody waits any more
                return self._refuse("Unknown correlation_id", correlation_id=correlation_id)
            return {"status": "success", "delivered": True, "correlation_id": correlation_id}
        return self._refuse("Unknown correlation_id", correlation_id=correlation_id)

    def _get_topology(self) -> Dict:
        return {
            "status": "success",
            "topics": list(self._subscribers.keys()),
            "subscriber_counts": {t: len(h) for t, h in self._subscribers.items()},
            "pending_requests": len(self._pending),
            "event_history": len(self._event_history)
        }
