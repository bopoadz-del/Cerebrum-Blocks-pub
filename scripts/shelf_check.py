#!/usr/bin/env python3
"""What a pull request to the shelf is held to.

``cards``: every ``block_registry/<id>/block.json`` is a JSON object whose id is
its folder's name and whose signature and digests verify.

``tests --base REF``: the test files of what changed since REF, one a line: a
changed test file, a test file that imports a changed ``app`` module, and a test
file that names a block or a pack whose folder changed.

``images --base REF``: for each pack changed since REF that carries a Dockerfile,
a line with the folder its image is built in and the Dockerfile. The pack's
release gate runs inside that build. No block, pack or file is named here.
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
#: Where the Store's packs stand.
PACKS = "block_store/packs"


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
    blocks |= {path.split("/")[2] for path in changed if path.startswith(PACKS + "/") and path.count("/") > 2}
    names = re.compile("|".join(rf"[\"']{re.escape(b)}[\"']" for b in sorted(blocks))) if blocks else None
    picked = []
    for path in sorted((root / "tests").rglob("test_*.py")):
        relative = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        if relative in changed or _imports(source) & modules or (names and names.search(source)):
            picked.append(relative)
    return picked


def images_for(changed: list[str], root: Path) -> list[tuple[str, str]]:
    """The image of each changed pack that carries a Dockerfile: the folder it is built in, and the Dockerfile.

    A Dockerfile whose every COPY source stands in the pack's own folder is built there; any other copies from
    the Store, and is built in its root."""
    found = []
    for name in sorted({path.split("/")[2] for path in changed if path.startswith(PACKS + "/") and path.count("/") > 2}):
        pack = root / PACKS / name
        try:
            dockerfile = pack / json.loads((pack / "manifest.json").read_text(encoding="utf-8"))["dockerfile"]
            lines = dockerfile.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError, KeyError, TypeError):
            continue
        sources = [source for line in lines if line.startswith("COPY ") and "--from=" not in line for source in line.split()[1:-1]]
        own = bool(sources) and all(source != "." and list(pack.glob(source)) for source in sources)
        found.append(((pack if own else root).relative_to(root).as_posix(), dockerfile.relative_to(root).as_posix()))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    ask = parser.add_subparsers(dest="ask", required=True)
    ask.add_parser("cards")
    ask.add_parser("tests").add_argument("--base", required=True)
    ask.add_parser("images").add_argument("--base", required=True)
    args = parser.parse_args(argv)
    if args.ask == "cards":
        faults = card_faults(ROOT)
        print("\n".join(faults) if faults else "every card is whole and signed")
        return 1 if faults else 0
    diff = subprocess.run(["git", "diff", "--name-only", f"{args.base}...HEAD"], cwd=ROOT, check=True,
                          capture_output=True, text=True)
    if args.ask == "images":
        picked = ["\t".join(image) for image in images_for(diff.stdout.splitlines(), ROOT)]
    else:
        picked = tests_for(diff.stdout.splitlines(), ROOT)
    if picked:
        print("\n".join(picked))
    return 0


if __name__ == "__main__":
    sys.exit(main())
