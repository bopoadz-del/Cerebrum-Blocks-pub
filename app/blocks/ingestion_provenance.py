"""Ingestion Provenance — factory provenance payload + content hash tree,
ported from <private-repo> ``cerebrum_product_kernel/provenance.py``.

build_provenance and hash_tree are ported as-is; a ``record`` action adds
page/sheet/row provenance metadata for ingested documents so the donor's
page/sheet/row labelling survives extraction.

The labels are kept in a file under DATA_DIR (or ``store_path``). ``hash_tree``
reads the folder the product says beside the input; a root that came in the
input must be inside the folder the product names.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, List

from app.core.own_answer import own_answer
from app.core.product_folder import path_of
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "ingestion_provenance", "status": status, "result": result, "error": error, "detail": detail}


def build_provenance(*, product_id, blueprint_id, factory_commit, blocks_commit, plan, inputs_hash) -> Dict[str, Any]:
    return {
        "blueprint_id": blueprint_id,
        "blocks_commit": blocks_commit,
        "factory": "<private-repo>",
        "factory_commit": factory_commit,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "inputs_hash": inputs_hash,
        "kernel_version": "1.0.0",
        "plan": plan,
        "product_id": product_id,
        "schema": "factory_provenance.v1",
    }


def tree_files(root: str, ignore_names: set = None) -> List[Path]:
    """The files of a folder that count, by path. A name is ignored below the root, never in the way to it."""
    ignore = ignore_names or {".git", "__pycache__", "provenance.json", ".pytest_cache"}
    root_path = Path(root)
    if not root_path.is_dir():
        raise ValueError(f"not a directory: {root}")
    files = [p for p in sorted(root_path.rglob("*")) if p.is_file() and not any(part in ignore for part in p.relative_to(root_path).parts)]
    for p in files:
        if root_path.resolve() not in p.resolve().parents:
            raise ValueError(f"{p.relative_to(root_path).as_posix()} is a link that leads out of the folder")
    return files


def hash_tree(root: str, ignore_names: set = None) -> str:
    """SHA-256 over every file by path: its name, then its content, each with its length before it ("5:a.txt3:one"), so
    that no two trees run together into the same bytes."""
    h = hashlib.sha256()
    files = tree_files(root, ignore_names)
    if not files:
        raise ValueError("no file to hash: the folder is empty, or every file in it is ignored")
    for path in files:
        for part in (path.relative_to(root).as_posix().encode(), path.read_bytes()):
            h.update(b"%d:" % len(part) + part)
    return h.hexdigest()


class IngestionProvenanceBlock(UniversalBlock):
    """Ingestion provenance ported from <private-repo>: factory provenance
    payloads, content hash trees, page/sheet/row source labelling."""

    name = "ingestion_provenance"
    version = "1.0.0"
    description = (
        "Ingestion provenance ported from <private-repo> cerebrum_product_kernel/"
        "provenance.py: factory provenance payloads, SHA-256 content hash trees, and "
        "page/sheet/row source labels for ingested documents, kept in a file under DATA_DIR. "
        "A root that came in the input is hashed only inside the folder the product names."
    )
    layer = 3
    tags = ["provenance", "ingestion", "steward", "audit"]
    requires = []

    default_config = {}
    keeps = ("_labels",)

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "record_source", "source": "boq.xlsx", "page": null, "sheet": "Sheet1", "row_start": 2, "row_end": 9}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._labels: List[Dict[str, Any]] = []

    async def process(self, input_data, params=None):
        if not isinstance(input_data, dict):
            return _envelope(
                "error",
                error=f"input must be an object (got {type(input_data).__name__})",
            )
        return await self._act(input_data, params)

    @only_what_is_said(keep=("plan",))
    async def _act(self, input_data, params=None):
        beside = {k: v for k, v in (params or {}).items() if v is not None}
        payload = {**input_data, **beside}
        action = str(payload.get("action", "build")).lower()
        try:
            if action == "build":
                # build_provenance requires these identity fields; without them
                # the payload is an empty provenance, so refuse rather than
                # emitting a record with every field blank.
                required = ("product_id", "blueprint_id", "factory_commit", "blocks_commit", "inputs_hash")
                missing = [k for k in required if not str(payload.get(k, "")).strip()]
                if missing:
                    return _envelope(
                        "error",
                        error="build requires non-empty fields: " + ", ".join(missing),
                        detail={"missing": missing},
                    )
                prov = build_provenance(
                    product_id=str(payload.get("product_id", "")),
                    blueprint_id=str(payload.get("blueprint_id", "")),
                    factory_commit=str(payload.get("factory_commit", "")),
                    blocks_commit=str(payload.get("blocks_commit", "")),
                    plan=payload.get("plan", {}),
                    inputs_hash=str(payload.get("inputs_hash", "")),
                )
                return _envelope("ok", {"provenance": prov})
            if action == "hash_tree":
                root = path_of(self, "root", input_data, beside)
                ignored = set(payload.get("ignore") or []) or None
                digest = hash_tree(str(root), ignore_names=ignored)
                every, counted = sum(1 for p in root.rglob("*") if p.is_file()), len(tree_files(str(root), ignored))
                return _envelope("ok", {"digest": digest, "of": "sha256 of each file's name and content, each with its length before it", "files": counted, "files_ignored": every - counted})
            if action in ("record_source", "record"):
                label = {
                    "source": str(payload.get("source", "")),
                    "page": payload.get("page"),
                    "sheet": payload.get("sheet"),
                    "row_start": payload.get("row_start"),
                    "row_end": payload.get("row_end"),
                    "recorded_at": time.time(),
                }
                if not label["source"]:
                    return _envelope("error", error="source is required")
                self._labels.append(label)
                return _envelope("ok", {"label": label})
            if action == "list_labels":
                return _envelope("ok", {"labels": list(self._labels)})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["build", "hash_tree", "record_source", "list_labels"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        return await own_answer(self, input_data, params)
