#!/usr/bin/env python3
"""What a pull request to the shelf is held to.

``cards``: every ``block_registry/<id>/block.json`` is a JSON object whose id is
its folder's name and whose signature and digests verify.

``tests --base REF``: the test files of what changed since REF, one a line: a
changed test file, a test file that imports a changed ``app`` module, and a test
file that names a block whose folder changed. No block or file is named here.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def card_faults(root: Path) -> list[str]:
    """Every card that is not whole, or that does not verify, with its reason."""
    from app.core.publisher_registry import BlockVerifier, PublisherRegistry

    verifier = BlockVerifier(registry=PublisherRegistry(path=root / "data" / "publishers.json"))
    faults: list[str] = []
    for card in sorted((root / "block_registry").glob("*/block.json")):
        name = card.parent.name
        try:
            data = json.loads(card.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            faults.append(f"{name}: the card cannot be read ({exc})")
            continue
        if not isinstance(data, dict) or data.get("id") != name:
            faults.append(f"{name}: the card's id is not its folder's name")
            continue
        result = verifier.verify_block(block_path=card.parent)
        if result.get("verified") is not True:
            faults.append(f"{name}: {result.get('reason')}")
    return faults


def _imports(source: str) -> set[str]:
    """The ``app`` modules a file imports at any depth, each with the names it
    takes from them, as either may be the module's own file."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
    return {name for name in found if name.split(".")[0] == "app"}


def _module(path: str) -> str:
    parts = path[: -len(".py")].split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def tests_for(changed: list[str], root: Path) -> list[str]:
    """The test files of the changed paths, in path order."""
    modules = {_module(path) for path in changed if path.startswith("app/") and path.endswith(".py")}
    blocks = {path.split("/")[1] for path in changed if path.startswith("block_registry/") and path.count("/") > 1}
    names = re.compile("|".join(rf"[\"']{re.escape(b)}[\"']" for b in sorted(blocks))) if blocks else None
    picked = []
    for path in sorted((root / "tests").rglob("test_*.py")):
        relative = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        if relative in changed or _imports(source) & modules or (names and names.search(source)):
            picked.append(relative)
    return picked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    ask = parser.add_subparsers(dest="ask", required=True)
    ask.add_parser("cards")
    ask.add_parser("tests").add_argument("--base", required=True)
    args = parser.parse_args(argv)
    if args.ask == "cards":
        faults = card_faults(ROOT)
        print("\n".join(faults) if faults else "every card is whole and signed")
        return 1 if faults else 0
    diff = subprocess.run(["git", "diff", "--name-only", f"{args.base}...HEAD"], cwd=ROOT, check=True,
                          capture_output=True, text=True)
    picked = tests_for(diff.stdout.splitlines(), ROOT)
    if picked:
        print("\n".join(picked))
    return 0


if __name__ == "__main__":
    sys.exit(main())
