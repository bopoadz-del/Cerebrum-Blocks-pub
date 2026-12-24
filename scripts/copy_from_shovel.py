#!/usr/bin/env python3
"""Copies the Shovel's construction code into the block ``construction_v2``.

    python scripts/copy_from_shovel.py <folder of the Shovel> [--words <file>] [--check]

It follows the imports from the construction container, with every formula package beside it, and writes each file at the
place it has in the Shovel under ``block_registry/construction_v2/shovel/``. A code line is changed in one way only: a
module ``app.x`` is imported as ``shovel.app.x``. Run it again after the Shovel moves; ``--check`` only says what differs.

What needs the Shovel's server is not followed and not copied (``SERVER``); a call that comes to such an import fails
there and the block says so. A package file that would load the whole platform is left empty (``EMPTY``), and a line that
loads a server module early and uses nothing of it (``WARM_UP``) is left out.

``--words`` is a JSON file of its owner's, never in this repository: {"a word that must not be public": "the neutral one"}.
The script says in which files it replaced how many, not which. Of the rate card only the cells that name a published
source are copied; the others were taken from bills of real projects.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "block_registry" / "construction_v2" / "shovel"
START = ("app.containers.construction", "app.blocks.primavera_parser", "app.blocks.historical_benchmark")
#: The block's own door to the copy. It stands in the same folder, because a card names one folder as its code; it is not the Shovel's.
DOOR = "kconstruction"
#: Every module of these packages: the registry looks them up in the folder, no import names them.
FORMULAS = ("app/agents/base/formulas", "app/agents/hats/*/formulas")
#: The project store, the chat, the document index, a model, a drive, a picture reader and the web server.
SERVER = (
    "app.agents.answer_exit", "app.agents.runtime", "app.blocks.document_engine", "app.blocks.safety_world_detector", "app.document_engine", "app.core.agent_memory",
    "app.core.cde", "app.core.construction_learning", "app.core.input_adapter", "app.core.llm_client",
    "app.core.projects", "app.core.rag.retrieval_worker", "app.core.rag.retriever", "app.core.rag.vector_store", "app.dependencies",
    "app.infra", "app.core.doc_index", "app.core.extract_isolated", "app.core.redis_client",
)
EMPTY = ("app/__init__.py", "app/agents/__init__.py", "app/blocks/__init__.py", "app/containers/__init__.py", "app/core/__init__.py", "app/core/rag/__init__.py")
DATA = ("app/data/procedures/procedures_db.json", "app/knowledge/construction_kb.json", "app/prompts/construction_expert.txt", "config/rate_card.json",
        "tests/hand_values/*.json")
CARD = "app/lib/data/boq_rate_card.json"
IMPORT = re.compile(r"""(?m)^(\s*(?:from|import)\s+)app(?=\.)|(?<=["'])app(?=\.agents\.(?:base|hats)\b)""")

WARM_UP = re.compile(r"(?m)^from (app\.\w+) import (\w+) as _\2  # noqa: F401\n")


def module_file(root: Path, name: str) -> str | None:
    base = Path(*name.split("."))
    return next((p.as_posix() for p in (base.with_suffix(".py"), base / "__init__.py") if (root / p).is_file()), None)


def imported(root: Path, file: str) -> set[str]:
    package, names = Path(file).parent.parts, set()
    for node in ast.walk(ast.parse((root / file).read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = ".".join([*package[:len(package) - node.level + 1], *([node.module] if node.module else [])]) if node.level else node.module or ""
            names |= {base, *(f"{base}.{a.name}" for a in node.names)}
    return {n for n in names if n.split(".")[0] == "app"}


def files_of(root: Path) -> list[str]:
    todo, found = [module_file(root, m) for m in START], set()
    todo += [p.relative_to(root).as_posix() for pattern in FORMULAS for p in root.glob(f"{pattern}/*.py")]
    while todo:
        file = todo.pop()
        if file is None or file in found:
            continue
        found.add(file)
        todo += [p.as_posix() + "/__init__.py" for p in Path(file).parents if (root / p / "__init__.py").is_file()]
        if file not in EMPTY:
            todo += [module_file(root, m) for m in imported(root, file) if not any(m == s or m.startswith(s + ".") for s in SERVER)]
    return sorted(found)


def written(root: Path, file: str) -> str:
    if file in EMPTY:
        return ""
    text = (root / file).read_text(encoding="utf-8-sig")
    if file == CARD:
        card = json.loads(text)
        cards = {asset: {money: [c for c in cells if c.get("source")] for money, cells in by.items()} for asset, by in card["cards"].items()}
        cards = {asset: kept for asset, by in cards.items() if (kept := {money: cells for money, cells in by.items() if cells})}
        count = sum(len(cells) for by in cards.values() for cells in by.values())
        return json.dumps({"_meta": {"source": "published reference cells only, each with its source", "cells": count}, "cards": cards}, indent=1) + "\n"
    if not file.endswith(".py"):
        return text
    text = WARM_UP.sub(lambda m: "" if f"{m.group(1)}.{m.group(2)}" in SERVER else m.group(0), text)
    return IMPORT.sub(lambda m: (m.group(1) or "") + "shovel.app", text)


def neutral(text: str, words: dict[str, str]) -> tuple[str, int]:
    count = 0
    for word in sorted(words, key=len, reverse=True):
        text, n = re.subn(r"(?<![A-Za-z0-9])" + re.escape(word) + r"(?![A-Za-z0-9])", lambda _m, w=words[word]: w, text)
        count += n
    return text, count


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("source", type=Path)
    ap.add_argument("--words", type=Path)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    root = args.source.resolve()
    if module_file(root, START[0]) is None:
        ap.error("there is no construction container in that folder")
    words = json.loads(args.words.read_text(encoding="utf-8")) if args.words else {}
    files = files_of(root) + [CARD] + [p.relative_to(root).as_posix() for pattern in DATA for p in sorted(root.glob(pattern))]
    out = {"__init__.py": ""}
    for file in files:
        out[file], replaced = neutral(written(root, file), words)
        if replaced:
            print(f"replaced {replaced} in {file}")
    if args.check:
        there = {p.relative_to(HERE).as_posix(): p.read_text(encoding="utf-8") for p in HERE.rglob("*") if p.is_file() and not {"__pycache__", DOOR} & set(p.parts)}
        differs = sorted(f for f in {*out, *there} if out.get(f) != there.get(f))
        print("\n".join(differs) or f"{len(out)} files are as in the Shovel")
        return bool(differs)
    for old in HERE.iterdir() if HERE.exists() else ():
        if old.name != DOOR:
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    for file, text in out.items():
        (HERE / file).parent.mkdir(parents=True, exist_ok=True)
        (HERE / file).write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(out)} files, {sum(t.count(chr(10)) for t in out.values())} lines")
    return 0


if __name__ == "__main__":
    sys.exit(main())
