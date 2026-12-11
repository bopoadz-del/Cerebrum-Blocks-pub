#!/usr/bin/env python3
"""Derive a block's Store manifest contract from its code.

``block_registry/<id>/block.json`` is what the Store shows a caller and what
the sandbox reads for permissions. Hand-edited manifests drifted from the
code: versions that were never bumped, required inputs nobody declared,
"Configuration parameter" inputs the block never reads per call, outputs the
block never produces, ``network: false`` on blocks that open sockets, and a
bare ``credential/env`` read that names no variable.

This script rebuilds the contract fields from the code itself:

* ``version`` and ``layer`` -- the block class attributes.
* ``inputs`` -- the ``input`` payload, the ``input_schema`` fields (required
  flags from ``required_fields`` / JSON-schema ``required``), the dispatch
  key (``action`` or ``operation``) with the class's ``ACTIONS`` /
  ``OPERATIONS`` as options, the call-time ``params.get(...)`` keys of a
  typed block, and exactly the ``call_config_keys`` the block lets a caller
  override per call. A hand-written input survives only when the block's
  code reads that key from its input; a key that is only block
  configuration (``default_config``) and not a ``call_config_key`` is
  dropped, because a caller passing it changes nothing.
* ``outputs`` -- the ``output_schema`` fields; for a block without one, the
  declared outputs that the module actually produces as result keys
  (``result`` stands for the whole payload).
* ``permissions.network`` / ``permissions.filesystem`` -- a static scan of
  the module for socket, HTTP, SMTP, Redis and file access.
  ``permissions.blocks`` -- the sibling blocks the code wires or resolves by
  name.
* ``reads`` -- one ``{"kind": "credential", "scope": "env:NAME"}`` entry per
  secret environment variable the module (or a helper it imports for the
  purpose) reads.
* ``execution``, ``ui_schema``, ``tags``, ``requires`` -- filled from the
  class where the manifest lacks them; ``ui_schema`` has one widget per
  input.

``digests`` and ``signature`` are not touched: re-signing needs the
publisher key and is done by the ``re-sign`` workflow.

Usage::

    python scripts/sync_block_contract.py --check     # exit 1 on drift
    python scripts/sync_block_contract.py --write     # rewrite manifests
    python scripts/sync_block_contract.py --write chat queue
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import inspect
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_ROOT = ROOT / "block_registry"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: The blocks published to the Store whose manifests this script owns.
STORE_BLOCKS: Tuple[str, ...] = (
    "auth", "chat", "config", "context_broker", "event_bus", "failover",
    "monitoring", "notification", "orchestrator", "queue", "skills",
    "storage", "traffic_manager", "vector", "vector_search", "workflow",
    "pdf", "ocr", "formula_executor_v2", "knowledge", "image", "finance_v2",
    "hotel_v2", "retail_v2", "legal_v2", "medical_v2",
    "medical_ehr_connector", "pharma_v2", "aviation_v2", "education_v2",
)

# -- static scan vocabulary -------------------------------------------------

#: Top-level modules whose import means the code talks to the network.
NETWORK_MODULES = frozenset({
    "httpx", "requests", "aiohttp", "urllib3", "smtplib", "aiosmtplib",
    "redis", "socket", "websockets", "http", "ftplib", "paramiko",
})
NETWORK_DOTTED = ("urllib.request",)

#: Imports that mean file access.
FILESYSTEM_MODULES = frozenset({
    "aiofiles", "tempfile", "shutil", "fitz", "pdfplumber", "docx",
    "openpyxl", "pytesseract", "PyPDF2", "pypdf", "zipfile",
})
#: Calls that mean file access. ``open`` counts as builtin or through an
#: image/PDF library; the ``os`` calls only through ``os``/``os.path``; the
#: path-object calls have names nothing else uses.
OPEN_RECEIVERS = frozenset({"", "Image", "fitz", "pdfplumber", "io", "PIL.Image"})
OS_FILESYSTEM_CALLS = frozenset({
    "remove", "unlink", "makedirs", "mkdir", "listdir", "rename", "rmdir",
    "scandir", "getsize", "exists", "isfile", "isdir",
})
PATH_FILESYSTEM_CALLS = frozenset({
    "read_text", "write_text", "read_bytes", "write_bytes", "iterdir",
    "rglob", "load_workbook",
})

#: An environment variable that holds a secret (credential) rather than a
#: plain setting. A URL that embeds credentials (SMTP_URL, a webhook URL)
#: is itself a secret.
SECRET_ENV = re.compile(
    r"(^|_)(API_KEY|KEY|TOKEN|SECRET|PASS|PASSWORD|CLIENT_SECRET)$"
    r"|WEBHOOK_URL$|^SMTP_URL$"
)

#: Helper modules a block uses to reach a credentialed service; their env
#: reads (and network use) are the block's. Framework modules are deliberately not
#: here -- importing the base class does not make a block read every env
#: var the base class mentions.
CREDENTIAL_HELPERS = frozenset({"app.core.llm_config", "app.core.llm_client"})

#: Widgets by manifest type.
WIDGETS = {
    "string": "text", "text": "text", "markdown": "textarea",
    "number": "number", "integer": "number", "boolean": "toggle",
    "file": "file", "json": "json", "object": "json", "array": "json",
    "list": "json", "any": "json",
}

JSON_TYPES = {
    "string": "string", "number": "number", "integer": "number",
    "boolean": "boolean", "object": "json", "array": "array",
}


# -- code facts ------------------------------------------------------------


def _load_class(block_id: str):
    logging.disable(logging.WARNING)
    try:
        from app.blocks import get_block
        cls = get_block(block_id)
    finally:
        logging.disable(logging.NOTSET)
    if cls is None:
        raise SystemExit(f"{block_id}: no block class")
    return cls


def _module_source(cls) -> Tuple[str, Path]:
    path = Path(inspect.getsourcefile(cls))
    return path.read_text(encoding="utf-8"), path


def _helper_sources(tree: ast.AST) -> List[str]:
    """Sources of the credential helpers a module imports, in any import form
    (``from app.core.llm_client import chat``, ``from app.core import
    llm_client``, ``import app.core.llm_client``)."""
    modules: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        else:
            continue
        modules += [n for n in names if n in CREDENTIAL_HELPERS and n not in modules]
    sources = []
    for module in modules:
        spec = importlib.util.find_spec(module)
        if spec and spec.origin:
            sources.append(Path(spec.origin).read_text(encoding="utf-8"))
    return sources


def _str_arg(call: ast.Call) -> Optional[str]:
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value
    return None


def _dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$")

#: Base classes whose call-time ``params`` reads are framework plumbing, not
#: options of any one block.
FRAMEWORK_MODULES = frozenset({"app.core.universal_base", "app.core.typed_block"})

_CONFIG_RECEIVERS = ("self.config", "self.default_config", "config", "default_config",
                     "os.environ", "self._config")


def scan_module(source: str) -> Dict[str, Any]:
    """Static facts about one block module."""
    tree = ast.parse(source)
    facts: Dict[str, Any] = {
        "network": False, "filesystem": False, "env": set(),
        "data_keys": set(), "param_keys": set(), "produced": set(),
        "resolved": set(), "fallbacks": {}, "reads_by_name": {},
        "field_tables": set(),
    }

    def read_from(receiver: ast.AST, key: str) -> None:
        if isinstance(receiver, ast.Name):
            facts["reads_by_name"].setdefault(receiver.id, set()).add(key)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in NETWORK_MODULES or alias.name in NETWORK_DOTTED:
                    facts["network"] = True
                if top in FILESYSTEM_MODULES:
                    facts["filesystem"] = True
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            if top in NETWORK_MODULES or node.module in NETWORK_DOTTED:
                facts["network"] = True
            if top in FILESYSTEM_MODULES:
                facts["filesystem"] = True
            if node.module == "app.core.url_guard":
                facts["network"] = True
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            receiver = _dotted(func.value) if isinstance(func, ast.Attribute) else ""
            key = _str_arg(node)
            if ((name == "open" and receiver in OPEN_RECEIVERS)
                    or (name in OS_FILESYSTEM_CALLS and receiver in ("os", "os.path"))
                    or name in PATH_FILESYSTEM_CALLS):
                facts["filesystem"] = True
            if name in ("getenv", "_env") or (name == "get" and receiver == "os.environ"):
                # ``_env(env, "NAME")`` helpers take the mapping first.
                env_key = key or next((a.value for a in node.args if isinstance(a, ast.Constant)
                                       and isinstance(a.value, str)), None)
                if env_key:
                    facts["env"].add(env_key)
            elif name == "get" and key is not None:
                if isinstance(func, ast.Attribute):
                    read_from(func.value, key)
                if receiver not in _CONFIG_RECEIVERS:
                    facts["data_keys"].add(key)
                if receiver == "params":
                    facts["param_keys"].add(key)
            elif name == "resolve_block" and key:
                facts["resolved"].add(key)
        elif isinstance(node, ast.Subscript):
            sl = node.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                receiver = _dotted(node.value)
                if receiver == "os.environ":
                    facts["env"].add(sl.value)
                elif receiver not in _CONFIG_RECEIVERS:
                    if isinstance(node.ctx, ast.Store):
                        facts["produced"].add(sl.value)
                    else:
                        facts["data_keys"].add(sl.value)
                        read_from(node.value, sl.value)
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            # ``x.get("operation") or ... or "route"``: the literal the code
            # falls back to when the caller leaves the key out.
            last = node.values[-1]
            if isinstance(last, ast.Constant) and isinstance(last.value, str):
                for value in node.values[:-1]:
                    if (isinstance(value, ast.Call) and getattr(value.func, "attr", None) == "get"
                            and _str_arg(value)):
                        facts["fallbacks"].setdefault(_str_arg(value), last.value)
        elif isinstance(node, ast.Compare):
            if (isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)
                    and any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops)):
                facts["data_keys"].add(node.left.value)
                for comparator in node.comparators:
                    read_from(comparator, node.left.value)
        elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id.endswith("_FIELDS") for t in node.targets):
            # A field-name table the code iterates over the input with.
            if isinstance(node.value, (ast.Tuple, ast.List, ast.Set)):
                table = {e.value for e in node.value.elts
                         if isinstance(e, ast.Constant) and isinstance(e.value, str)}
                facts["data_keys"] |= table
                facts["field_tables"] |= table
        elif isinstance(node, ast.Dict):
            for k in node.keys:
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    facts["produced"].add(k.value)
    # An env name chosen in the same statement as the read (``key = "A" if
    # os.getenv("A") else "B"; os.getenv(key)``) is read too.
    for stmt in ast.walk(tree):
        if not isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.Return, ast.Expr)):
            continue
        sub = list(ast.walk(stmt))
        if any(isinstance(n, ast.Call) and (getattr(n.func, "attr", None) in ("getenv", "_env")
                                            or getattr(n.func, "id", None) in ("getenv",))
               for n in sub):
            facts["env"] |= {n.value for n in sub if isinstance(n, ast.Constant)
                             and isinstance(n.value, str) and _ENV_NAME.match(n.value)}
    # ``op = params.get("operation") ...`` then ``op = op or "analyze"``: the
    # variable carries the key, so its fallback literal is the key's default.
    carriers: Dict[str, str] = {}
    for stmt in ast.walk(tree):
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)):
            keys = [_str_arg(n) for n in ast.walk(stmt.value) if isinstance(n, ast.Call)
                    and getattr(n.func, "attr", None) == "get" and _str_arg(n)]
            if keys:
                carriers.setdefault(stmt.targets[0].id, keys[0])
    for node in ast.walk(tree):
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            last = node.values[-1]
            if isinstance(last, ast.Constant) and isinstance(last.value, str):
                for value in node.values[:-1]:
                    if isinstance(value, ast.Name) and value.id in carriers:
                        facts["fallbacks"].setdefault(carriers[value.id], last.value)
    for helper in _helper_sources(tree):
        helper_facts = scan_module(helper)
        facts["env"] |= helper_facts["env"]
        # A helper that reaches a service over the network does so for the block.
        facts["network"] = facts["network"] or helper_facts["network"]
    return facts


def inherited_param_keys(cls) -> Set[str]:
    """``params.get`` keys read by the block's own (non-framework) bases."""
    keys: Set[str] = set()
    for base in cls.__mro__[1:]:
        module = getattr(base, "__module__", "")
        if not module.startswith("app.") or module in FRAMEWORK_MODULES:
            continue
        try:
            source = inspect.getsource(sys.modules[module])
        except (KeyError, OSError, TypeError):
            continue
        keys |= scan_module(source)["param_keys"]
    return keys


def _input_aliases(tree: ast.AST, input_name: str) -> Set[str]:
    """Names that hold the block's input object: the input parameter, names
    assigned from it (``data = input_data or {}``, ``x = input_data if ...
    else {}``) and the parameters of the module's own functions it is passed
    to positionally (``self._send(data)`` -> ``_send(self, data)``)."""
    defs: Dict[str, List[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs.setdefault(node.name, [a.arg for a in node.args.args])

    def holds(expr: ast.AST, names: Set[str]) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in names
        if isinstance(expr, ast.BoolOp):
            return any(holds(v, names) for v in expr.values)
        if isinstance(expr, ast.IfExp):
            return holds(expr.body, names) or holds(expr.orelse, names)
        return False

    aliases = {input_name}
    while True:
        before = len(aliases)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and holds(node.value, aliases):
                aliases |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            elif isinstance(node, ast.Call):
                fname = (node.func.attr if isinstance(node.func, ast.Attribute)
                         else getattr(node.func, "id", None))
                params = defs.get(fname)
                if not params:
                    continue
                offset = 1 if params and params[0] in ("self", "cls") else 0
                for i, arg in enumerate(node.args):
                    if holds(arg, aliases) and i + offset < len(params):
                        aliases.add(params[i + offset])
        if len(aliases) == before:
            return aliases


def input_reads(cls, facts: Dict[str, Any]) -> Set[str]:
    """Keys the block's code reads from its input object -- ``.get``,
    subscript and ``in`` on the names that hold it (see ``_input_aliases``)
    in the block's module and its own (non-framework) base modules -- and the
    field-name tables (``*_FIELDS``) the code walks its input with."""
    try:
        names = [n for n in inspect.signature(cls.process).parameters
                 if n not in ("self", "cls")]
    except (TypeError, ValueError):
        return set()
    if not names:
        return set()
    sources = [_module_source(cls)[0]]
    for base in cls.__mro__[1:]:
        module = getattr(base, "__module__", "")
        if not module.startswith("app.") or module in FRAMEWORK_MODULES:
            continue
        try:
            sources.append(inspect.getsource(sys.modules[module]))
        except (KeyError, OSError, TypeError):
            continue
    keys = set(facts["field_tables"])
    for source in sources:
        tree = ast.parse(source)
        reads = scan_module(source)["reads_by_name"]
        for alias in _input_aliases(tree, names[0]):
            keys |= reads.get(alias, set())
    return keys


def default_dispatch(cls, key: str, facts: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The default the block itself applies: its ui_schema param default,
    ``DEFAULT_ACTION``, or the literal its code falls back to."""
    ui = getattr(cls, "ui_schema", None)
    for p in (ui.get("params") if isinstance(ui, dict) else None) or []:
        if isinstance(p, dict) and p.get("name") == key and isinstance(p.get("default"), str):
            return p["default"]
    if getattr(cls, "DEFAULT_ACTION", None):
        return cls.DEFAULT_ACTION
    return (facts or {}).get("fallbacks", {}).get(key)


def schema_fields(schema: Any) -> List[Tuple[str, bool, Optional[str]]]:
    """``(name, required, type)`` for a ``Schema`` object or a JSON schema."""
    if schema is None:
        return []
    required = getattr(schema, "required_fields", None)
    if required is not None:
        optional = getattr(schema, "optional_fields", None) or []
        return ([(f, True, None) for f in required]
                + [(f, False, None) for f in optional if f not in required])
    if isinstance(schema, dict):
        req = list(schema.get("required") or [])
        props = schema.get("properties") or {}
        out = [(f, True, JSON_TYPES.get((props.get(f) or {}).get("type"))) for f in req]
        out += [(f, False, JSON_TYPES.get((spec or {}).get("type")))
                for f, spec in props.items() if f not in req]
        return out
    return []


#: Keys of a ``ui_schema['input_fields']`` entry carried into the manifest.
FIELD_KEYS = ("options", "default", "actions", "required_for", "required_unless")


def input_fields(cls) -> List[Dict[str, Any]]:
    """Manifest inputs for the fields of the block's input object, from
    ``ui_schema['input_fields']``: name, type, required flag, description,
    and -- where the entry gives them -- options, default, the actions the
    field applies to (``actions``), the actions that need it
    (``required_for``) and the fields that stand in for it
    (``required_unless``)."""
    ui = getattr(cls, "ui_schema", None)
    entries = (ui.get("input_fields") if isinstance(ui, dict) else None) or []
    out = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        ftype = entry.get("type") or "json"
        field = {
            "name": entry["name"],
            "type": {"object": "json", "list": "array", "integer": "number"}.get(ftype, ftype),
            "required": bool(entry.get("required", False)),
            "description": entry.get("label") or entry.get("description") or _label(entry["name"]),
        }
        for key in FIELD_KEYS:
            if key in entry:
                field[key] = list(entry[key]) if isinstance(entry[key], tuple) else entry[key]
        out.append(field)
    return out


def dispatch(cls) -> Tuple[Optional[str], List[str]]:
    """The key a caller uses to pick what the block does, and its options."""
    for attr, key in (("ACTIONS", "action"), ("OPERATIONS", "operation")):
        options = getattr(cls, attr, None)
        if options:
            return key, list(options)
    return None, []


def _type_of(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "json"


def _label(name: str) -> str:
    return name.replace("_", " ").strip().title()


# -- derivation ------------------------------------------------------------


def derive(block_id: str, manifest: Dict[str, Any]) -> Dict[str, Any]:
    cls = _load_class(block_id)
    source, _ = _module_source(cls)
    facts = scan_module(source)
    old_inputs = {i.get("name"): i for i in manifest.get("inputs") or [] if isinstance(i, dict)}
    old_outputs_raw = manifest.get("outputs") or []
    if isinstance(old_outputs_raw, dict):
        old_outputs_raw = [{"name": k, **v} for k, v in old_outputs_raw.items()]
    old_outputs = {o.get("name"): o for o in old_outputs_raw if isinstance(o, dict)}
    defaults = dict(getattr(cls, "default_config", {}) or {})
    call_keys = list(getattr(cls, "call_config_keys", ()) or ())
    config_only = set(defaults) - set(call_keys)
    in_fields = schema_fields(getattr(cls, "input_schema", None))
    typed = bool(in_fields) or getattr(cls, "input_schema", None) is not None
    key, options = dispatch(cls)

    inputs: List[Dict[str, Any]] = []
    seen: Set[str] = set()

    def add(entry: Dict[str, Any]) -> None:
        if entry["name"] in seen:
            return
        seen.add(entry["name"])
        inputs.append(entry)

    def carried(name: str, **fallback: Any) -> Dict[str, Any]:
        old = old_inputs.get(name) or {}
        entry = {"name": name, "type": old.get("type") or fallback.get("type") or "json",
                 "required": False,
                 "description": old.get("description") or fallback.get("description") or _label(name)}
        if "default" in fallback:
            entry["default"] = fallback["default"]
        elif "default" in old and name not in config_only:
            entry["default"] = old["default"]
        return entry

    payload = carried("input", type="json",
                      description="The request payload; its fields may also be passed individually")
    add(payload)

    # The fields of the input object the block documents in
    # ``ui_schema['input_fields']`` -- declared only when its code reads them.
    for field in input_fields(cls):
        if field["name"] not in facts["data_keys"]:
            continue
        add(field)

    # An optional schema field is an input only when the code reads it -- a
    # field the shared schema lists but no code consumes is not a contract.
    read = input_reads(cls, facts) | facts["param_keys"] | inherited_param_keys(cls)
    for name, required, ftype in in_fields:
        if not required and name not in read:
            continue
        entry = carried(name, type=ftype or "json")
        entry["required"] = required
        if required:
            entry["description"] = entry["description"].replace("Configuration parameter: ", "")
        add(entry)

    if key:
        entry = carried(key, type="string",
                        description=f"What the block does; one of: {', '.join(options)}")
        entry["options"] = options
        entry["description"] = f"What the block does; one of: {', '.join(options)}"
        default = default_dispatch(cls, key, facts)
        if default in options:
            entry["default"] = default
        else:
            entry.pop("default", None)
        # Actions that take no input payload (their options come as params);
        # an orchestrated step selecting one does not consume the previous
        # step's output.
        free = [a for a in getattr(cls, "INPUT_FREE_ACTIONS", ()) or () if a in options]
        if free:
            entry["input_free"] = free
            entry["description"] += f"; take no input payload: {', '.join(free)}"
        else:
            entry.pop("input_free", None)
        add(entry)

    if typed:
        for name in sorted(facts["param_keys"] | inherited_param_keys(cls)):
            if name.startswith("_") or name in ("action", "operation"):
                continue
            add(carried(name, type="json",
                        description=f"Per-call option read by the block: {name}"))

    for name in call_keys:
        entry = carried(name, type=_type_of(defaults.get(name)),
                        description=f"Per-call override of the block setting '{name}'")
        entry["description"] = f"Per-call override of the block setting '{name}'"
        if name in defaults:
            entry["default"] = defaults[name]
        add(entry)

    # A hand-written input survives only when the code reads it as input.
    for name, old in old_inputs.items():
        if name in seen or not name or name in config_only:
            continue
        if name in facts["data_keys"]:
            entry = carried(name)
            if not typed:
                # No schema to take the flag from: keep the hand-written one.
                entry["required"] = bool(old.get("required", False))
            add(entry)

    # -- outputs
    out_fields = schema_fields(getattr(cls, "output_schema", None))
    outputs: List[Dict[str, Any]] = []
    if out_fields:
        for name, required, ftype in out_fields:
            old = old_outputs.get(name) or {}
            outputs.append({
                "name": name,
                "type": old.get("type") or ftype or "json",
                "required": required,
                "description": old.get("description") or _label(name),
            })
    else:
        for name, old in old_outputs.items():
            if name == "result" or name in facts["produced"]:
                outputs.append({"name": name, "type": old.get("type") or "json",
                                "required": bool(old.get("required", False)),
                                "description": old.get("description") or _label(name)})
        if not outputs:
            outputs.append({"name": "result", "type": "json", "required": True,
                            "description": "The block's result payload"})

    # -- permissions / reads
    requires = list(getattr(cls, "requires", []) or [])
    permissions = dict(manifest.get("permissions") or {})
    permissions["network"] = bool(facts["network"])
    permissions["filesystem"] = bool(facts["filesystem"])
    permissions["blocks"] = sorted(set(requires) | facts["resolved"])
    permissions.setdefault("imports", [])

    reads = [r for r in manifest.get("reads") or []
             if not (isinstance(r, dict) and r.get("kind") == "credential")]
    secrets = sorted(e for e in facts["env"] if SECRET_ENV.search(e))
    reads += [{"kind": "credential", "scope": f"env:{name}"} for name in secrets]
    if facts["network"] and not any(isinstance(r, dict) and r.get("kind") == "network" for r in reads):
        reads.append({"kind": "network", "scope": "http.outbound"})

    # -- assemble
    new = dict(manifest)
    new["version"] = str(getattr(cls, "version", manifest.get("version")))
    if getattr(cls, "layer", None) is not None:
        new["layer"] = cls.layer
    new["inputs"] = inputs
    new["outputs"] = outputs
    new["permissions"] = permissions
    new["reads"] = reads
    new["requires"] = requires
    new.setdefault("writes", [{"kind": "caller", "scope": "output"}])
    new.setdefault("never", [])
    new.setdefault("acceptance", [])
    if not new.get("tags"):
        new["tags"] = list(getattr(cls, "tags", []) or [])
    if not isinstance(new.get("execution"), dict) or not new["execution"].get("type"):
        new["execution"] = {"type": "docker", "image": f"ghcr.io/cerebrum-blocks/{block_id}:latest"}
    old_widgets = {w.get("name"): w for w in manifest.get("ui_schema") or []
                   if isinstance(w, dict)} if isinstance(manifest.get("ui_schema"), list) else {}
    widgets = []
    for entry in inputs:
        old = old_widgets.get(entry["name"]) or {}
        widget = {"name": entry["name"],
                  "label": old.get("label") or _label(entry["name"]),
                  "widget": "select" if entry.get("options") else
                            old.get("widget") or WIDGETS.get(entry["type"], "json")}
        if entry.get("options"):
            widget["options"] = entry["options"]
        widgets.append(widget)
    new["ui_schema"] = widgets
    return new


def manifest_path(block_id: str) -> Path:
    return REGISTRY_ROOT / block_id / "block.json"


def dump(manifest: Dict[str, Any]) -> str:
    return json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="report drift, exit 1 if any")
    mode.add_argument("--write", action="store_true", help="rewrite the manifests")
    parser.add_argument("blocks", nargs="*", help="block ids (default: the Store blocks)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    os.environ.setdefault("ENV", "test")

    drift = []
    for block_id in args.blocks or STORE_BLOCKS:
        path = manifest_path(block_id)
        current = json.loads(path.read_text(encoding="utf-8"))
        derived = derive(block_id, current)
        if dump(derived) != dump(current):
            drift.append(block_id)
            if args.write:
                path.write_text(dump(derived), encoding="utf-8", newline="\n")
    verb = "rewrote" if args.write else "drift in"
    print(f"{verb} {len(drift)} manifest(s): {', '.join(drift) or '-'}")
    return 1 if (args.check and drift) else 0


if __name__ == "__main__":
    raise SystemExit(main())
