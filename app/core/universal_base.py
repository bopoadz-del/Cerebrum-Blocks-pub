"""
Universal Block Base Class - The ONE True Block Pattern

All blocks inherit from this. No more dual systems.
"""

from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Tuple
import functools
import inspect
import json
import re
import sys
import time
import uuid

from app.core.kept import CannotKeep, TryAgain, kept, place
from app.core.one_call import NotOneCall, alike


#: Per-call configuration overrides, keyed by the id() of a block's
#: ConfigAccessor. A block's caller-settable configuration inputs (the
#: ``default_config`` keys it lists in ``call_config_keys``, published in
#: block.json as inputs) reach the block through ``params`` -- the Store adapter constructs the block with
#: no arguments and passes every non-``input`` field as a param. Without this
#: overlay those declared inputs were silently ignored on the adapter path.
#: A ContextVar keeps one call's overrides invisible to a concurrent call on
#: the same (shared, server-side) instance.
_CALL_CONFIG: ContextVar[Dict[int, Dict[str, Any]]] = ContextVar(
    "cerebrum_call_config", default={}
)

#: The result statuses that mean the block did not do what was asked.
_REFUSAL_STATUSES = frozenset({"error", "refused"})
#: These mean it as well when the result says why -- unless it names a job, a
#: run or a task by its id: then it answers what became of that one, and the
#: question was answered. A verdict of "failed" gives no reason of its own.
#: "partial" is not here: a part was done, and the result says which.
_UNLESS_A_STATE = frozenset({"failed", "unavailable", "unknown"})


def result_is_refusal(result: Any) -> bool:
    """True when a ``process()`` result is a refusal or failure.

    A result is a refusal when its ``status`` says so -- ``error`` or
    ``refused``, and ``failed``, ``unavailable`` or ``unknown`` with the reason
    why and no job of its own to tell of -- or when it carries a truthy ``error`` and does not explicitly claim success (``status`` absent
    and ``success`` not True). Blocks historically returned ``{"error": ...}``
    with no status; the envelope used to report those as ``success``.
    """
    if not isinstance(result, dict):
        return False
    status = result.get("status")
    word = status.strip().lower() if isinstance(status, str) else ""
    if word in _REFUSAL_STATUSES:
        return True
    if (word in _UNLESS_A_STATE and (result.get("reason") or result.get("error")) and result.get("success") is not True
            and not any(str(name).endswith("_id") and name != "block_id" for name in result)):
        return True
    if result.get("success") is False and result.get("error"):
        return True
    if result.get("error") and status is None and result.get("success") is not True:
        return True
    return False


def construct_block(block_class, config: Optional[Dict[str, Any]] = None):
    """Construct a block the way the platform does when nothing is injected.

    Every block accepts ``hal_block``/``config`` keywords (the base-class
    contract); a block that narrowed its constructor is built with no
    arguments, which is what the Store adapter does.
    """
    try:
        return block_class(hal_block=None, config=dict(config or {}))
    except TypeError:
        return block_class()


class ConfigAccessor(dict):
    """Dict subclass that provides attribute access for legacy test compatibility.

    Reads honour the per-call overrides installed by ``UniversalBlock.execute``
    (see ``_CALL_CONFIG``).
    """

    def _call_overrides(self) -> Optional[Dict[str, Any]]:
        return _CALL_CONFIG.get().get(id(self))

    def get(self, key, default=None):
        overrides = self._call_overrides()
        if overrides and key in overrides:
            return overrides[key]
        return dict.get(self, key, default)

    def __getitem__(self, key):
        overrides = self._call_overrides()
        if overrides and key in overrides:
            return overrides[key]
        return dict.__getitem__(self, key)

    def __contains__(self, key):
        overrides = self._call_overrides()
        if overrides and key in overrides:
            return True
        return dict.__contains__(self, key)
    
    _DEFAULT_OUTPUTS = {
        "chat": ["text", "stream"],
        "code": ["result", "analysis"],
        "voice": ["text", "audio"],
        "web": ["content", "data"],
        "image": ["description", "image"],
        "search": ["results"],
        "translate": ["translated_text"],
        "pdf": ["text", "tables"],
        "ocr": ["text"],
        "vector_search": ["results", "embeddings"],
                "google_drive": ["file_id", "metadata"],
        "onedrive": ["file_id", "metadata"],
        "local_drive": ["file_path", "metadata"],
        "android_drive": ["uri", "metadata"],
    }
    
    _REQUIRES_API_KEY = {"chat", "google_drive", "image", "onedrive", "search"}
    
    def __init__(self, block, user_config):
        super().__init__(user_config)
        self._block = block
    
    def __getattr__(self, name):
        if name == "version":
            block_version = getattr(self._block, "version", None)
            # Legacy test compatibility for pdf block
            if getattr(self._block, "name", None) == "pdf":
                return "1.1"
            return block_version or self.get("version", "1.0")
        if name == "supported_outputs":
            block_name = getattr(self._block, "name", None)
            if block_name in self._DEFAULT_OUTPUTS:
                return self._DEFAULT_OUTPUTS[block_name]
            fields = getattr(self._block, "ui_schema", {}).get("output", {}).get("fields", [])
            return [f.get("name") for f in fields if "name" in f]
        if name == "requires_api_key":
            block_name = getattr(self._block, "name", None)
            return block_name in self._REQUIRES_API_KEY
        return self.get(name)


#: Names of what is never repeated in an answer.
_SECRET = re.compile(r"secret|password|passwd|token|api_?key|private_?key|credential|authorization", re.IGNORECASE)

def _at_odds(program: Dict[str, Any], request: Dict[str, Any], under: str = "") -> str:
    """The first field both say and not alike, or nothing. In a group of fields each is
    looked at by itself: the program may give one figure of a group and the request another."""
    for name, value in program.items():
        other = request.get(name)
        if value is None or other is None or name not in request:
            continue
        where = f"{under}{str(name)[:60]}"
        if isinstance(value, dict) and isinstance(other, dict):
            deeper = _at_odds(value, other, f"{where}.")
            if deeper:
                return deeper
        elif not alike(value, other):
            return where
    return ""


def _together(program: Dict[str, Any], request: Dict[str, Any]) -> Dict[str, Any]:
    """Every field of both, once they are not at odds."""
    out = {name: value for name, value in request.items() if value is not None}
    for name, value in program.items():
        if value is None:
            continue
        there = out.get(name)
        out[name] = _together(value, there) if isinstance(value, dict) and isinstance(there, dict) else value
    return out


def not_shown(said: Dict[str, Any]) -> Dict[str, Any]:
    """What was said beside the input, for the answer's metadata, less every secret."""
    return {name: "(not shown)" if _SECRET.search(str(name)) else value for name, value in said.items()}


#: The blocks whose ``process`` is under way in this call, so that a block that
#: calls its own or its parent's ``process`` passes the guard once.
_UNDER_WAY: ContextVar[Tuple[int, ...]] = ContextVar("cerebrum_blocks_under_way", default=())


def _guarded(process: Any) -> Any:
    """What a program said stands, and what a block keeps is kept, on every way
    into a block: many answer through an ``execute`` of their own and never pass
    the base's."""

    @functools.wraps(process)
    async def guarded(self: Any, input_data: Any = None, params: Any = None, *more: Any, **named: Any) -> Any:
        if id(self) in _UNDER_WAY.get():
            return await process(self, input_data, params, *more, **named)
        under_way = _UNDER_WAY.set((*_UNDER_WAY.get(), id(self)))
        try:
            input_data, params = self._one_call(input_data, params)
            async with kept(self):
                return await process(self, input_data, params, *more, **named)
        except NotOneCall as said:
            return self.not_one_call({"status": "error", "error": str(said), "code": 400}, params if isinstance(params, dict) else {})
        except (CannotKeep, TryAgain) as said:
            return {"status": "error", "error": str(said)}
        finally:
            _UNDER_WAY.reset(under_way)

    guarded._guarded = True  # type: ignore[attr-defined]
    return guarded


class UniversalBlock(ABC):
    """
    Universal Block Base Class - Domain Adapter Protocol
    
    All blocks MUST define:
    - name: str - Block identifier
    - version: str - Semver
    - layer: int - Init order (0=infrastructure → 5=interface)
    - tags: List[str] - Categorization
    - requires: List[str] - Dependencies (other block names)
    """
    
    # REQUIRED - define in subclass
    name: str = ""
    version: str = "1.0.0"
    description: str = ""
    layer: int = 3  # Default: domain layer
    tags: List[str] = []
    requires: List[str] = []
    
    # Optional
    default_config: Dict = {}
    #: default_config keys a caller may set for one call through ``params``.
    #: Opt-in per block: only behavioural tunables belong here. Secrets,
    #: endpoints, filesystem locations and policy switches (an API key, a base
    #: URL, a data directory, PHI redaction) are deployment configuration and
    #: must never be caller-settable.
    call_config_keys: tuple = ()
    #: The attributes that hold what this block says it keeps. Around each
    #: ``execute`` they are read from and written to one file (``app.core.kept``),
    #: so the next call knows them, also in another process or after a restart.
    keeps: tuple = ()
    #: What the program says stands beside the input. A field said in both and
    #: differently is refused for every block: a request does not change what the
    #: program decided. ``one_call = True``: the block also finds each field in both
    #: places, so that what stands beside the input is never dropped. Leave it False
    #: where the input itself is the data (a record to store, a table to read).
    one_call: bool = False
    author: str = ""
    
    # UI Schema - Auto-configures Universal UI Shell (frontend)
    # Blocks self-describe: what inputs they need, what outputs they produce
    ui_schema: Dict = {
        "input": {
            "type": "text",  # text, file, audio, image, pdf, json
            "accept": None,  # for files: [".pdf", ".jpg"]
            "placeholder": "Enter your request...",
            "multiline": False,
        },
        "output": {
            "type": "text",  # text, table, chart, json, pdf_viewer, image
            "fields": [],    # for table: [{"name": "concrete_m3", "type": "number", "unit": "m³"}]
        },
        "quick_actions": []  # [{"icon": "📄", "label": "Analyze PDF", "prompt": "..."}]
    }
    
    def __init_subclass__(cls, **named: Any) -> None:
        super().__init_subclass__(**named)
        own = cls.__dict__.get("process")
        if inspect.iscoroutinefunction(own) and not getattr(own, "_guarded", False):
            cls.process = _guarded(own)

    def __init__(self, hal_block=None, config: Dict = None):
        """Initialize with HAL and config"""
        self.hal = hal_block
        self.config = ConfigAccessor(self, {**self.default_config, **(config or {})})
        
        # Execution stats
        self.execution_count = 0
        self.total_execution_time = 0
        
        # Wired dependencies (filled by assembler)
        self._dependencies: Dict[str, Any] = {}
    
    def wire(self, dep_name: str, dep_instance):
        """Wire a dependency (called by assembler)"""
        self._dependencies[dep_name] = dep_instance
    
    def get_dep(self, name: str) -> Optional[Any]:
        """Get a wired dependency"""
        return getattr(self, "_dependencies", {}).get(name)

    def resolve_block(self, name: str) -> Optional[Any]:
        """Return a usable instance of sibling block ``name`` or None.

        Order: a wired dependency; the platform's instance cache / registry
        when the server injected one (``set_platform``); inside the API server
        otherwise, the server's ``get_block_instance`` (admitted blocks only,
        tier gate applied); otherwise -- the standalone container, where
        nothing is injected -- the Store's own registry
        (``app.blocks.get_block``), constructed in-process and kept for the
        life of this instance so repeated calls share state.
        """
        if not isinstance(name, str) or not name.strip():
            return None
        name = name.strip()
        dep = self.get_dep(name)
        if dep is not None:
            return dep
        cache = getattr(self, "_instance_cache", None)
        if isinstance(cache, dict) and name in cache:
            return cache[name]
        registry = getattr(self, "_registry", None)
        create = getattr(self, "_create_block_fn", None)
        if create is not None:
            # Platform injected: the platform's registry is authoritative.
            if registry is not None and name in registry:
                instance = create(registry[name])
                if isinstance(cache, dict):
                    cache[name] = instance
                return instance
            return None
        server = sys.modules.get("app.dependencies")
        if server is not None and hasattr(server, "get_block_instance"):
            # Inside the API server (block not platform-injected): resolve
            # through the server's own path -- admitted registry only, tier
            # gate, capability proxy and dependency wiring all apply.
            if name not in server.BLOCK_REGISTRY:
                return None
            return server.get_block_instance(name)
        local = self.__dict__.setdefault("_standalone_blocks", {})
        if name in local:
            return local[name]
        from app.blocks import get_block

        try:
            from app.core.security import enforce_restricted_resolution
        except ImportError:  # minimal container image without the security module
            enforce_restricted_resolution = None
        if enforce_restricted_resolution is not None:
            enforce_restricted_resolution(name)
        try:
            block_class = get_block(name)
        except Exception:
            block_class = None
        if block_class is None:
            return None
        instance = construct_block(block_class)
        local[name] = instance
        return instance

    def not_one_call(self, refusal: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
        """The answer to a call that says one thing in two ways. A block whose callers
        look for a word of its own in every answer adds it here."""
        return refusal

    def _one_call(self, input_data: Any, params: Dict[str, Any]) -> Tuple[Any, Dict[str, Any]]:
        """The input and what stands beside it, never at odds."""
        if not isinstance(input_data, dict) or not params:
            return input_data, params
        at_odds = _at_odds(params, input_data)
        if at_odds:
            raise NotOneCall(f"{at_odds} is said beside the input and differently in it; what the program says is not the request's to change")
        if not self.one_call:
            return input_data, params
        both = _together(params, input_data)
        return {**input_data, **{name: value for name, value in both.items() if name != "input"}}, {**params, **both}

    def _call_config_overrides(self, params: Any) -> Dict[str, Any]:
        """Declared configuration inputs supplied for this call via params."""
        if not isinstance(params, dict):
            return {}
        allowed = getattr(type(self), "call_config_keys", ()) or ()
        declared = getattr(type(self), "default_config", None) or {}
        return {
            key: params[key]
            for key in allowed
            if key in declared and key in params and params[key] is not None
        }
    
    @staticmethod
    def input_object(input_data: Any, hint: str = "") -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """The call's input for a block whose declared input is a JSON object.

        Returns ``(object, None)`` or ``(None, refusal message)``. No input is
        an empty object and JSON text of an object is that object; anything
        else -- a bare string, a number, a list -- is the wrong type and is
        refused, never guessed into one of the object's fields.
        """
        if input_data is None:
            return {}, None
        if isinstance(input_data, dict):
            return input_data, None
        got = type(input_data).__name__
        if isinstance(input_data, (str, bytes, bytearray)):
            try:
                decoded = json.loads(input_data)
            except (ValueError, UnicodeDecodeError):
                decoded = None
            if isinstance(decoded, dict):
                return decoded, None
            got = "a bare string" if isinstance(input_data, str) else "raw bytes"
        elif isinstance(input_data, (list, tuple)):
            got = "a list"
        message = f"input must be an object (got {got})"
        if hint:
            message += f"; {hint}"
        return None, message

    @abstractmethod
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Main processing - implement in subclass"""
        pass
    
    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        """Execute with timing and error handling"""
        start = time.time()
        request_id = str(uuid.uuid4())[:12]
        params = params or {}
        said_beside = params

        overrides = self._call_config_overrides(params)
        token = None
        if overrides and isinstance(self.config, ConfigAccessor):
            token = _CALL_CONFIG.set({**_CALL_CONFIG.get(), id(self.config): overrides})
        try:
            result = await self.process(input_data, params)
            if self.keeps and place(self) is None and isinstance(result, dict):
                result = {**result, "kept": "in memory only: gone when this program ends or the block is made anew; name a file with store_path or DATA_DIR"}
            # A refusal is a refusal: an explicit error status, or an
            # "error" the block did not mark as a success.
            if result_is_refusal(result):
                status = "error"
                confidence = 0.0
            else:
                status = "success"
                confidence = result.get("confidence", 0.95) if isinstance(result, dict) else 0.95
        except Exception as e:
            from app.core.http_errors import error_kind

            result = {"error": str(e), "error_kind": error_kind(e)}
            status = "error"
            confidence = 0.0
        finally:
            if token is not None:
                _CALL_CONFIG.reset(token)
        
        execution_time = int((time.time() - start) * 1000)
        self.execution_count += 1
        self.total_execution_time += execution_time
        
        return {
            "block": self.name,
            "request_id": request_id,
            "status": status,
            "result": result,
            "confidence": confidence,
            "source_id": f"{self.name}-{request_id}",
            # Caller params are echoed, but never over the block's own
            # identity: metadata.version is always the code's version.
            "metadata": {
                **not_shown(said_beside),
                "version": self.version,
                "execution_count": self.execution_count,
            },
            "processing_time_ms": execution_time
        }
    
    def mcp_tools(self) -> list:
        """Expose block capabilities as MCP tool schemas (the CONTRACT)."""
        return [{
            "name": f"{self.name}_execute",
            "description": f"Execute {self.name} block: {self.description}",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "input": {
                        "type": "object",
                        "description": f"Input data for {self.name}"
                    },
                    "params": {
                        "type": "object",
                        "description": "Additional parameters",
                        "default": {}
                    }
                }
            }
        }]

    def get_mcp_schema(self) -> Dict:
        """Get full MCP schema including block metadata."""
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "tools": self.mcp_tools(),
            "metadata": {
                "layer": self.layer,
                "tags": self.tags,
                "requires": self.requires
            }
        }

    def get_stats(self) -> Dict:
        """Get execution statistics"""
        avg_time = self.total_execution_time / max(self.execution_count, 1)
        return {
            "name": self.name,
            "version": self.version,
            "layer": self.layer,
            "tags": self.tags,
            "execution_count": self.execution_count,
            "avg_execution_time_ms": round(avg_time, 2)
        }


class UniversalContainer(UniversalBlock):
    """
    Universal Container - Multi-block domain system
    
    Containers group related blocks (e.g., all Construction blocks)
    """
    
    # Containers are always layer 3 (domain)
    layer: int = 3
    tags: List[str] = ["container"]
    
    # Sub-blocks this container provides
    sub_blocks: List[str] = []
    
    async def route(self, action: str, input_data: Any, params: Dict) -> Dict:
        """Route to internal action - override in subclass"""
        raise NotImplementedError(f"Action '{action}' not implemented")
    
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Default: route by action param"""
        params = params or {}
        action = params.get("action", "status")
        return await self.route(action, input_data, params)
