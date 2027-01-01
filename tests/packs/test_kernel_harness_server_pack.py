"""The kernel_harness_server pack is the block's harness, built: one version, the same files, and an image that starts."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BLOCK = ROOT / "block_registry" / "kernel_harness"
PACK = ROOT / "block_store" / "packs" / "kernel_harness_server"

spec = importlib.util.spec_from_file_location("copy_from_harness_for_the_pack", ROOT / "scripts" / "copy_from_harness.py")
copier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(copier)


def _manifest() -> dict:
    return json.loads((PACK / "manifest.json").read_text(encoding="utf-8"))


def _wheel() -> Path:
    [wheel] = PACK.glob("*.whl")
    return wheel


def _version_of(source: str) -> str:
    return re.search(r'^__version__ = "([^"]+)"$', source, re.M).group(1)


def test_the_pack_is_of_the_blocks_version():
    block = _version_of((BLOCK / "kharness" / "__init__.py").read_text(encoding="utf-8"))
    with zipfile.ZipFile(_wheel()) as wheel:
        built = _version_of(wheel.read("kharness/__init__.py").decode())
    assert _manifest()["version"] == block == built == _wheel().name.split("-")[1]


def test_the_wheel_holds_the_blocks_harness_file_for_file():
    """What the block's copy was held to in the harness's commit is what the pack was built from."""
    listed = json.loads((BLOCK / "HARNESS_DIGESTS.json").read_text(encoding="utf-8"))
    with zipfile.ZipFile(_wheel()) as wheel:
        inside = {name: copier.digest(wheel.read(name)) for name in wheel.namelist() if name.startswith("kharness/")}
        [licence] = [name for name in wheel.namelist() if name.endswith("/licenses/LICENSE")]
        inside["kharness/LICENSE"] = copier.digest(wheel.read(licence))
    assert inside == listed
    assert copier.digest((PACK / "LICENSE").read_bytes()) == listed["kharness/LICENSE"]


def test_the_pack_holds_all_its_image_is_built_from():
    manifest = _manifest()
    assert (manifest["schema"], manifest["type"], manifest["id"]) == ("store_pack.v1", "pack", PACK.name)
    for part in ("entrypoint", "release_gate", "dockerfile"):
        assert (PACK / manifest[part]).is_file(), part
    name, digest = re.fullmatch(r"kharness @ file:///build/(\S+) --hash=sha256:(\w+)\n", (PACK / "wheel.lock").read_text()).groups()
    assert name == _wheel().name and digest == hashlib.sha256(_wheel().read_bytes()).hexdigest()
    copied = re.findall(r"^COPY (.+) \S+$", (PACK / manifest["dockerfile"]).read_text(encoding="utf-8"), re.M)
    assert copied and all(list(PACK.glob(source)) for line in copied for source in line.split())


def test_the_release_gate_passes_on_what_the_wheel_holds(tmp_path):
    """The gate the image build runs, on the wheel's own files: an empty company starts twice and ships nothing."""
    with zipfile.ZipFile(_wheel()) as wheel:
        wheel.extractall(tmp_path / "site")
    launcher = tmp_path / "bin" / "kharness"
    launcher.parent.mkdir()
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m kharness "$@"\n')
    launcher.chmod(0o755)
    env = {"PATH": f"{launcher.parent}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path), "PYTHONPATH": str(tmp_path / "site")}
    done = subprocess.run([sys.executable, str(PACK / _manifest()["release_gate"])], env=env, capture_output=True, text=True, check=False, timeout=80)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("ok: first start") == done.stdout.count("ok: second start") >= 1 and "FAILED" not in done.stdout


BUILDS = """import argparse, json, pathlib
p = argparse.ArgumentParser(); p.add_argument("--out", type=pathlib.Path); out = p.parse_args().out / "{name}"
out.mkdir(parents=True)
(out / "manifest.json").write_text(json.dumps({{"id": "{name}", "version": pathlib.Path(__file__).parents[1].joinpath("VERSION").read_text().strip()}}))
"""


@pytest.mark.parametrize(("name", "version"), [("some_pack", "1.2.3"), ("other", "9.0")])
def test_a_built_pack_is_the_commits_and_keeps_this_stores_own_file(tmp_path, name, version):
    source, packs = tmp_path / "harness", tmp_path / "packs"
    for path, text in {source / copier.BUILDS_THE_PACK: BUILDS.format(name=name), source / "VERSION": version + "\n",
                       packs / name / copier.OWN_IN_A_PACK: "{}\n", packs / name / "gone.whl": "old"}.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git = ["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@t.invalid", "-c", "core.autocrlf=false"]
    for step in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "x"]):
        subprocess.run([*git, *step], check=True)
    (source / "VERSION").write_text("not committed\n")
    held = copier.copy_pack(source, "HEAD", packs)
    assert held == packs / name and {p.name for p in held.iterdir()} == {"manifest.json", copier.OWN_IN_A_PACK}
    assert json.loads((held / "manifest.json").read_text())["version"] == version
    assert (held / copier.OWN_IN_A_PACK).read_text() == "{}\n"
