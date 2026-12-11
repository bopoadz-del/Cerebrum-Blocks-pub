"""Every block_registry entry must be buildable into its per-block image.

A registry entry's image is ``FROM cerebrum-block-base`` plus ``COPY
block.json block.py``; an entry without its Dockerfile (or without the
block.py the Dockerfile copies) cannot be built, so the Store publishes a
block nobody can run. The build files are generated at source by
``scripts/generate_block_registry.py --build-files``; this test fails the
moment any entry lacks one, and checks the generator itself agrees.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "block_registry"


def _entries():
    return sorted(d for d in REGISTRY.iterdir() if d.is_dir() and (d / "block.json").is_file())


def _generator():
    spec = importlib.util.spec_from_file_location(
        "generate_block_registry", ROOT / "scripts" / "generate_block_registry.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_registry_entry_has_a_dockerfile():
    missing = [d.name for d in _entries() if not (d / "Dockerfile").is_file()]
    assert not missing, f"registry entries with no Dockerfile (unbuildable): {missing}"


def test_every_registry_entry_has_the_adapter_its_dockerfile_copies():
    missing = [d.name for d in _entries() if not (d / "block.py").is_file()]
    assert not missing, f"registry entries with no block.py adapter: {missing}"
    no_run = [
        d.name for d in _entries()
        if "def run" not in (d / "block.py").read_text(encoding="utf-8", errors="replace")
    ]
    assert not no_run, f"adapters without run(): {no_run}"


def test_every_dockerfile_builds_from_the_block_base_image():
    bad = []
    for d in _entries():
        text = (d / "Dockerfile").read_text(encoding="utf-8")
        if "FROM cerebrum-block-base" not in text or "block.json" not in text or "block.py" not in text:
            bad.append(d.name)
        if 'ENTRYPOINT ["python", "/app/run.py"]' not in text:
            bad.append(d.name)
    assert not bad, f"Dockerfiles that do not build the standard block image: {sorted(set(bad))}"


def test_generator_reports_no_missing_build_files():
    gen = _generator()
    assert gen.missing_build_files(REGISTRY) == {}


def test_generator_writes_the_standard_files_for_a_new_entry(tmp_path):
    gen = _generator()
    entry = tmp_path / "auth"
    entry.mkdir()
    (entry / "block.json").write_text(json.dumps({"id": "auth"}), encoding="utf-8")
    assert gen.missing_build_files(tmp_path) == {"auth": ["block.py", "Dockerfile"]}

    report = gen.ensure_build_files(tmp_path)
    assert report == {"auth": ["block.py", "Dockerfile"]}
    assert (entry / "Dockerfile").read_text(encoding="utf-8") == gen.STANDARD_DOCKERFILE
    adapter = (entry / "block.py").read_text(encoding="utf-8")
    assert 'get_block("auth")' in adapter and "def run" in adapter
    assert gen.missing_build_files(tmp_path) == {}


def test_generator_refuses_an_adapter_around_nothing(tmp_path):
    gen = _generator()
    entry = tmp_path / "no_such_block_anywhere"
    entry.mkdir()
    (entry / "block.json").write_text(json.dumps({"id": entry.name}), encoding="utf-8")
    report = gen.ensure_build_files(tmp_path)
    assert report[entry.name] == ["block.py:UNRESOLVED", "Dockerfile"]
    assert not (entry / "block.py").exists()


def _dockerignored(rel: str) -> bool:
    import fnmatch

    ignore = ROOT / ".dockerignore"
    if not ignore.is_file():
        return False
    excluded = False
    for raw in ignore.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        pattern = line[1:] if negate else line
        if fnmatch.fnmatch(rel, pattern) or rel == pattern or rel.startswith(pattern.rstrip("/") + "/"):
            excluded = not negate
    return excluded


def test_base_image_copies_only_files_present_in_its_build_context():
    """``Dockerfile.base`` is built with the repository root as context
    (scripts/build_all_images.sh); every COPY source must exist there and
    survive .dockerignore, or the base image -- and with it every block
    image -- cannot be built."""
    script = (ROOT / "scripts" / "build_all_images.sh").read_text(encoding="utf-8")
    assert 'Dockerfile.base" -t cerebrum-block-base:latest "$REPO_ROOT"' in script
    missing = []
    for line in (REGISTRY / "Dockerfile.base").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if not parts or parts[0].upper() != "COPY" or any(p.startswith("--from") for p in parts):
            continue
        for src in (p for p in parts[1:-1] if not p.startswith("--")):
            rel = src.rstrip("/")
            if not (ROOT / rel).exists() or _dockerignored(rel):
                missing.append(src)
    assert not missing, f"Dockerfile.base COPY sources absent from the build context: {missing}"
