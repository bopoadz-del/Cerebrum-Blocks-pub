#!/usr/bin/env python3
"""
Automatically generate block_registry entries for existing Cerebrum platform blocks.

Scans app/blocks/ via BLOCK_REGISTRY, extracts metadata, and generates:
  - block_registry/<name>/block.json
  - block_registry/<name>/block.py   (thin adapter)
  - block_registry/<name>/Dockerfile

Run from repository root:
    python scripts/generate_block_registry.py
    python scripts/generate_block_registry.py --build-files        # every entry buildable
    python scripts/generate_block_registry.py --check-build-files  # report, write nothing
"""

import os
import sys
import json
import inspect
import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure project root is on path
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.blocks import BLOCK_REGISTRY, get_all_blocks
from app.core.universal_base import UniversalBlock, UniversalContainer


REGISTRY_ROOT = Path(__file__).resolve().parent.parent / "block_registry"
POC_BLOCKS = [
    "chat", "pdf", "ocr", "construction", "web",
    "search", "image", "code", "memory", "auth",
]


def _type_from_ui(ui_type: str) -> str:
    mapping = {
        "text": "string",
        "file": "file",
        "url": "string",
        "json": "json",
        "audio": "file",
        "image": "file",
        "pdf": "file",
        "number": "number",
        "boolean": "boolean",
    }
    return mapping.get(ui_type, "string")


def _widget_from_ui(ui_type: str) -> str:
    mapping = {
        "text": "text",
        "file": "file",
        "url": "text",
        "json": "json",
        "audio": "file",
        "image": "file",
        "pdf": "file",
        "number": "number",
    }
    return mapping.get(ui_type, "text")


def extract_inputs(block_class) -> List[Dict[str, Any]]:
    """Derive inputs from ui_schema and default_config."""
    inputs = []
    ui_schema = getattr(block_class, "ui_schema", {}) or {}
    default_config = getattr(block_class, "default_config", {}) or {}

    # Primary input from ui_schema.input
    ui_input = ui_schema.get("input", {})
    if ui_input:
        input_type = _type_from_ui(ui_input.get("type", "text"))
        inputs.append({
            "name": "input",
            "type": input_type,
            "required": False,
            "description": ui_input.get("placeholder", "Block input"),
        })

    # Explicit workflow params from ui_schema.params
    for param in ui_schema.get("params", []) or []:
        if not isinstance(param, dict) or not param.get("name"):
            continue
        param_type = param.get("type", "string")
        mapped = {
            "boolean": "boolean",
            "number": "number",
            "json": "json",
            "select": "string",
            "file": "file",
            "text": "string",
        }.get(param_type, "string")
        entry = {
            "name": param["name"],
            "type": mapped,
            "required": False,
            "description": param.get("label", param["name"]),
        }
        if "default" in param:
            entry["default"] = param["default"]
        if param.get("options"):
            entry["options"] = param["options"]
        inputs.append(entry)

    # Params from default_config become configurable inputs (legacy path)
    existing = {item["name"] for item in inputs}
    for key, value in default_config.items():
        if key in existing:
            continue
        param_type = "string"
        if isinstance(value, bool):
            param_type = "boolean"
        elif isinstance(value, int):
            param_type = "number"
        elif isinstance(value, float):
            param_type = "number"
        elif isinstance(value, dict):
            param_type = "json"
        elif isinstance(value, list):
            param_type = "array"

        inputs.append({
            "name": key,
            "type": param_type,
            "required": False,
            "default": value,
            "description": f"Configuration parameter: {key}",
        })

    return inputs


def extract_outputs(block_class) -> List[Dict[str, Any]]:
    """Derive outputs from ui_schema.output.fields."""
    outputs = []
    ui_schema = getattr(block_class, "ui_schema", {}) or {}
    ui_output = ui_schema.get("output", {})
    fields = ui_output.get("fields", [])

    if fields:
        for field in fields:
            outputs.append({
                "name": field.get("name", "result"),
                "type": field.get("type", "json"),
                "description": field.get("label", ""),
            })
    else:
        outputs.append({"name": "result", "type": "json"})

    return outputs


def extract_ui_schema(block_class) -> List[Dict[str, Any]]:
    """Derive ui_schema widgets from inputs."""
    widgets = []
    ui_schema = getattr(block_class, "ui_schema", {}) or {}
    ui_input = ui_schema.get("input", {})
    default_config = getattr(block_class, "default_config", {}) or {}

    # Main input widget
    if ui_input:
        widgets.append({
            "name": "input",
            "widget": _widget_from_ui(ui_input.get("type", "text")),
            "label": ui_input.get("placeholder", "Input"),
        })

    for param in ui_schema.get("params", []) or []:
        if not isinstance(param, dict) or not param.get("name"):
            continue
        param_type = param.get("type", "text")
        widget = {
            "boolean": "toggle",
            "number": "number",
            "json": "json",
            "select": "select",
            "file": "file",
        }.get(param_type, "text")
        entry = {
            "name": param["name"],
            "widget": widget,
            "label": param.get("label", param["name"].replace("_", " ").title()),
        }
        if param.get("options"):
            entry["options"] = param["options"]
        widgets.append(entry)

    existing = {w["name"] for w in widgets}
    # Config param widgets (legacy fallback)
    for key, value in default_config.items():
        if key in existing:
            continue
        widget = "text"
        if isinstance(value, bool):
            widget = "toggle"
        elif isinstance(value, int):
            widget = "number"
        elif isinstance(value, float):
            widget = "number"
        elif isinstance(value, dict):
            widget = "json"
        elif isinstance(value, list):
            widget = "json"

        widgets.append({
            "name": key,
            "widget": widget,
            "label": key.replace("_", " ").title(),
        })

    return widgets


def generate_block_json(block_name: str, block_class) -> Optional[Dict[str, Any]]:
    """Generate block.json manifest from block class metadata."""
    if issubclass(block_class, UniversalContainer):
        return None  # Skip containers

    name = getattr(block_class, "name", block_name)
    version = getattr(block_class, "version", "1.0.0")
    description = getattr(block_class, "description", f"{name} block")
    author = getattr(block_class, "author", "Cerebrum Team")
    tags = getattr(block_class, "tags", [])

    inputs = extract_inputs(block_class)
    outputs = extract_outputs(block_class)
    ui_schema = extract_ui_schema(block_class)

    manifest = {
        "id": name,
        "name": name.replace("_", " ").title(),
        "version": version,
        "author": author or "Cerebrum Team",
        "description": description,
        "layer": getattr(block_class, "layer", 3),
        "requires": getattr(block_class, "requires", []) or [],
        "inputs": inputs,
        "outputs": outputs,
        "execution": {
            "type": "docker",
            "image": f"ghcr.io/cerebrum-blocks/{name}:latest",
        },
        "ui_schema": ui_schema,
        "tags": tags,
        "trust_tier": "platform",
    }

    return manifest


ADAPTER_TEMPLATE = '''#!/usr/bin/env python3
"""
Auto-generated adapter for Cerebrum block: {block_id}
Wraps app.blocks.{block_id} into a synchronous run() function.
"""

import asyncio
from app.blocks import get_block


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        return pool.submit(asyncio.run, coro).result()


def run(**kwargs):
    """
    Execute the {block_id} block.
    Accepts keyword args matching the block's inputs/params.
    Returns the standardized block result payload.
    """
    block_cls = get_block("{block_id}")
    instance = block_cls()

    input_data = kwargs.get("input", kwargs)
    params = {{k: v for k, v in kwargs.items() if k != "input"}}

    envelope = _run_async(instance.execute(input_data, params))
    if envelope.get("status") == "error":
        inner = envelope.get("result", {{}})
        message = inner.get("error") if isinstance(inner, dict) else str(inner)
        raise RuntimeError(message or "{block_id} block failed")

    return envelope.get("result", envelope)
'''

#: The per-block image every registry entry builds from: the shared base
#: image (block_registry/Dockerfile.base, which carries run.py and app/) plus
#: the block's own manifest and adapter.
STANDARD_DOCKERFILE = '''FROM cerebrum-block-base:latest

WORKDIR /app
COPY block.json block.py ./
# run.py is provided by cerebrum-block-base:latest
ENTRYPOINT ["python", "/app/run.py"]
'''


def generate_block_adapter(block_name: str, block_class=None) -> str:
    """Generate block.py: the standard adapter around ``get_block(block_name)``.

    ``get_block`` (not ``BLOCK_REGISTRY[...]``) so registry-only blocks --
    present in block_registry/ but not booted into the in-process registry --
    resolve inside the standalone container too.
    """
    return ADAPTER_TEMPLATE.format(block_id=block_name)


def generate_dockerfile(block_name: str) -> str:
    """Generate per-block Dockerfile."""
    return STANDARD_DOCKERFILE


def registry_entries(root: Path = None) -> List[Path]:
    """Every block_registry/<id>/ folder that declares a block (has block.json)."""
    root = Path(root or REGISTRY_ROOT)
    return sorted(
        d for d in root.iterdir()
        if d.is_dir() and (d / "block.json").is_file()
    )


def missing_build_files(root: Path = None) -> Dict[str, List[str]]:
    """``{block_id: [missing file, ...]}`` for entries that cannot be built.

    A registry entry is buildable when it carries the three files its image
    is built from: block.json, the block.py adapter and the Dockerfile.
    """
    missing: Dict[str, List[str]] = {}
    for block_dir in registry_entries(root):
        gaps = [f for f in ("block.py", "Dockerfile") if not (block_dir / f).is_file()]
        if gaps:
            missing[block_dir.name] = gaps
    return missing


def ensure_build_files(root: Path = None, check_only: bool = False) -> Dict[str, List[str]]:
    """Write the standard Dockerfile / adapter wherever an entry lacks one.

    An adapter is written only when ``get_block(<id>)`` resolves to a real
    block class -- an adapter around nothing would build an image that fails
    on its first call. Returns ``{block_id: [files written or unresolved]}``.
    Existing files are never overwritten (they are inside the signed set).
    """
    from app.blocks import get_block

    report: Dict[str, List[str]] = {}
    for block_id, gaps in missing_build_files(root).items():
        block_dir = Path(root or REGISTRY_ROOT) / block_id
        done: List[str] = []
        for filename in gaps:
            if filename == "block.py":
                try:
                    resolved = get_block(block_id)
                except Exception:
                    resolved = None
                if resolved is None:
                    done.append("block.py:UNRESOLVED")
                    continue
                content = generate_block_adapter(block_id)
            else:
                content = generate_dockerfile(block_id)
            if not check_only:
                (block_dir / filename).write_text(content, encoding="utf-8")
            done.append(filename)
        report[block_id] = done
    return report


def generate_block(block_name: str, force: bool = False) -> bool:
    """Generate all files for a single block. Returns True if successful."""
    try:
        from app.blocks import get_block

        block_class = get_block(block_name)
        if block_class is None:
            raise KeyError(block_name)
    except Exception as e:
        print(f"  [!] SKIP {block_name}: import failed ({e})")
        return False

    if issubclass(block_class, UniversalContainer):
        print(f"  [C] SKIP {block_name}: container block")
        return False

    block_dir = REGISTRY_ROOT / block_name
    block_dir.mkdir(parents=True, exist_ok=True)

    # block.json
    manifest = generate_block_json(block_name, block_class)
    if manifest is None:
        return False

    json_path = block_dir / "block.json"
    if not json_path.exists() or force:
        with open(json_path, "w") as f:
            json.dump(manifest, f, indent=2)
        print(f"  [OK] {block_name}/block.json")
    else:
        print(f"  [SKIP] {block_name}/block.json (exists)")

    # block.py adapter
    adapter_path = block_dir / "block.py"
    if not adapter_path.exists() or force:
        with open(adapter_path, "w") as f:
            f.write(generate_block_adapter(block_name, block_class))
        print(f"  [OK] {block_name}/block.py")
    else:
        print(f"  [SKIP] {block_name}/block.py (exists)")

    # Dockerfile
    dockerfile_path = block_dir / "Dockerfile"
    if not dockerfile_path.exists() or force:
        with open(dockerfile_path, "w") as f:
            f.write(generate_dockerfile(block_name))
        print(f"  [OK] {block_name}/Dockerfile")
    else:
        print(f"  [SKIP] {block_name}/Dockerfile (exists)")

    return True


def main():
    REGISTRY_ROOT.mkdir(exist_ok=True)

    print("=" * 60)
    print("Cerebrum Block Registry Generator")
    print("=" * 60)

    force = "--force" in sys.argv
    if "--build-files" in sys.argv or "--check-build-files" in sys.argv:
        check_only = "--check-build-files" in sys.argv
        report = ensure_build_files(check_only=check_only)
        verb = "would write" if check_only else "wrote"
        unresolved = 0
        for block_id, files in sorted(report.items()):
            print(f"  {block_id}: {verb} {', '.join(files)}")
            unresolved += sum(1 for f in files if f.endswith(":UNRESOLVED"))
        print(f"{len(report)} registry entr(ies) lacked build files")
        if unresolved or (check_only and report):
            sys.exit(1)
        return
    argv = [arg for arg in sys.argv[1:] if arg not in {"--force", "--all"}]

    if "--all" in sys.argv:
        target_blocks = sorted(name for name in get_all_blocks().keys())
    elif argv:
        target_blocks = argv
    else:
        target_blocks = POC_BLOCKS

    print(f"\nGenerating {len(target_blocks)} blocks (force={force}):\n")

    generated = 0
    for name in target_blocks:
        print(f"--> {name}")
        if generate_block(name, force=force):
            generated += 1

    print(f"\n{'=' * 60}")
    print(f"Generated {generated}/{len(target_blocks)} blocks in {REGISTRY_ROOT}/")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
