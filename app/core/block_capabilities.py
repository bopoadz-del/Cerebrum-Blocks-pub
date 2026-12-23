"""Capability model for block permissions (Track B Phase 4).

Parses a block manifest ``permissions`` dict into a structured capability
object and decides whether a block is safe to run in-process.
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Set


# Imports that are forbidden by the static validator unless explicitly declared.
# Blocks declaring any of these need out-of-process execution.
PRIVILEGED_MODULES: Set[str] = {
    "os",
    "subprocess",
    "socket",
    "requests",
    "urllib",
    "pickle",
    "ctypes",
    "sys",
    "importlib",
}


def sys_only_finds_own_folder(tree: ast.AST) -> bool:
    """True when all an adapter does with ``sys`` is put a folder found from its own ``__file__`` on ``sys.path``.

    A block that carries its code in a folder beside ``block.py`` needs that
    much to be loaded from wherever a product puts it, and it is no privilege.
    Any other use of ``sys``, another name for it, or a path that does not come
    from ``__file__`` is one. Read from the source, so the answer does not
    rest on what the card says of itself.
    """
    own = {"__file__"}

    def comes_from_file(node: ast.AST) -> bool:
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        texts = [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        return bool(names & own) and names <= own | {"Path", "str"} and not any(".." in t or t[:1] in "/\\" or ":" in t for t in texts)

    nodes = list(ast.walk(tree))
    elsewhere = {n.arg for n in nodes if isinstance(n, ast.arg)} | {n.name for n in nodes if isinstance(n, ast.ExceptHandler) and n.name}
    elsewhere |= {n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if (getattr(node, "module", None), alias.name, alias.asname) != ("pathlib", "Path", None):
                    elsewhere.add(alias.asname or alias.name)
    stored = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    if {"__file__", "Path", "str", "sys"} & (stored | elsewhere - {"sys"}):
        return False
    for _ in range(3):  # a name made from a name made from __file__
        bound: Dict[str, List[bool]] = {name: [False] for name in elsewhere}
        counted: Set[int] = set()
        for node in nodes:
            if isinstance(node, ast.Assign):
                pairs = [(target, comes_from_file(node.value)) for target in node.targets]
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                parts = node.iter.elts if isinstance(node.iter, (ast.Tuple, ast.List)) else [node.iter]
                pairs = [(node.target, bool(parts) and all(comes_from_file(p) for p in parts))]
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and node.value is not None:
                pairs = [(node.target, isinstance(node, ast.AnnAssign) and comes_from_file(node.value))]
            else:
                continue
            for target, fine in pairs:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name):
                        counted.add(id(name))
                        bound.setdefault(name.id, []).append(fine)
        for node in nodes:  # bound in any other way: with, a comprehension, a match
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and id(node) not in counted:
                bound.setdefault(node.id, []).append(False)
        own |= {name for name, fine in bound.items() if all(fine)}

    allowed: Set[int] = set()
    seen = False
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "sys":
                    if alias.name != "sys" or alias.asname:
                        return False
                    seen = True
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "sys":
            return False
        elif isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn)):
            allowed.add(id(node.comparators[0]))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("insert", "append")
                and node.args and not node.keywords and comes_from_file(node.args[-1])):
            allowed.add(id(node.func.value))
    paths = {id(n.value) for n in nodes if isinstance(n, ast.Attribute) and n.attr == "path" and id(n) in allowed}
    return seen and all(id(n) in paths for n in nodes if isinstance(n, ast.Name) and n.id == "sys")


@dataclass(frozen=True)
class BlockCapabilities:
    """Runtime capabilities declared by a block manifest."""

    network: bool = False
    filesystem: bool | List[str] = False
    imports: List[str] = field(default_factory=list)
    blocks: List[str] = field(default_factory=list)
    publisher_tier: Optional[str] = None

    @property
    def has_network(self) -> bool:
        """Return True if the block is allowed network access."""
        return bool(self.network)

    @property
    def has_filesystem(self) -> bool:
        """Return True if the block is allowed filesystem access."""
        return bool(self.filesystem)

    @property
    def privileged_imports(self) -> List[str]:
        """Return declared imports that require elevated capabilities."""
        return [imp for imp in self.imports if imp.split(".")[0] in PRIVILEGED_MODULES]

    @property
    def is_safe_for_in_process(self) -> bool:
        """Return True when the block can run inside the main API process.

        A block is considered safe only when it declares no network access, no
        filesystem access, no privileged imports, and no cross-block access.
        """
        if self.has_network or self.has_filesystem:
            return False
        if self.privileged_imports:
            return False
        if self.blocks:
            return False
        return True

    @property
    def must_run_out_of_process(self) -> bool:
        """Return True when this block must run outside the main process.

        Tiers override capability declarations:
          - community / revoked: always sandboxed
          - reviewed: capability-based (safe = in-process, unsafe = sandbox)
          - certified: pilot-proven; never forced to sandbox
          - unknown / None: capability-based, but unknown non-core blocks are
            resolved to "community" at load time
        """
        if self.publisher_tier in ("community", "revoked"):
            return True
        if self.publisher_tier == "certified":
            return False
        if self.publisher_tier == "reviewed":
            return not self.is_safe_for_in_process
        return not self.is_safe_for_in_process

    def allows_block_access(self, name: str) -> bool:
        """Return True if the block is permitted to access another block."""
        return name in self.blocks

    @classmethod
    def from_manifest(cls, manifest: Dict[str, Any]) -> "BlockCapabilities":
        """Parse capabilities from a block manifest.

        ``publisher_tier`` is NOT read from the manifest; it is a platform
        assertion set by ``app.blocks`` after consulting the publisher registry
        and certification store.
        """
        permissions = manifest.get("permissions") or {}
        network = bool(permissions.get("network", False))
        filesystem = permissions.get("filesystem", False)
        if filesystem is not False and not isinstance(filesystem, (bool, list)):
            filesystem = False
        imports = permissions.get("imports", []) or []
        blocks = permissions.get("blocks", []) or []
        return cls(
            network=network,
            filesystem=filesystem,
            imports=list(imports),
            blocks=list(blocks),
        )

    @classmethod
    def from_registry(cls, block_name: str, registry_root: Path | None = None) -> "BlockCapabilities":
        """Load capabilities from ``block_registry/<name>/block.json``.

        Returns a default (safe) capability object if the manifest is missing
        or unreadable. A card names ``sys`` when its adapter imports it; when
        all that is for is to find the block's own folder it is no privilege
        and is left out here.
        """
        if registry_root is None:
            registry_root = Path(__file__).resolve().parents[2] / "block_registry"
        manifest_path = registry_root / block_name / "block.json"
        if not manifest_path.exists():
            return cls()
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return cls()
        caps = cls.from_manifest(manifest)
        if "sys" in caps.imports:
            try:
                tree = ast.parse((manifest_path.parent / "block.py").read_text(encoding="utf-8"))
            except (OSError, SyntaxError, ValueError):
                return caps
            if sys_only_finds_own_folder(tree):
                caps = replace(caps, imports=[name for name in caps.imports if name != "sys"])
        return caps
