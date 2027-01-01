#!/usr/bin/env python3
"""Copies the universal kernel harness into the block ``kernel_harness``, file for file, and its pack with it.

    python scripts/copy_from_harness.py <clone of universal-kernel-harness> [--commit origin/main]

The files are read from the commit, not from the folder, so nothing that is not in it comes along. Beside the copy it
writes the commit (``HARNESS_COMMIT``) and what each file was there (``HARNESS_DIGESTS.json``);
tests/blocks/test_kernel_harness_is_the_harness.py holds the copy to that. A change is made in the harness and copied.

The pack in ``block_store/packs`` is the one the harness builds of itself, with its own ``scripts/build_store_pack.py``
as it stands in the same commit, so the block and the pack are never of two versions;
tests/packs/test_kernel_harness_server_pack.py holds the pack to the block. The build takes the setuptools that the
harness's ``requirements-build.lock`` names, in a Python that the harness's ``pyproject.toml`` takes: run this with it.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

BLOCK = Path(__file__).resolve().parents[1] / "block_registry" / "kernel_harness"
PACKAGE = "kharness"
#: This Store's own file in the package: how a block takes one call. It is no part of the harness.
OWN = "onecall.py"
PACKS = BLOCK.parents[1] / "block_store" / "packs"
#: The harness's own script that builds its pack, by its place in the harness.
BUILDS_THE_PACK = "scripts/build_store_pack.py"
#: This Store's own file in a pack: what it found when it tried it. It is no part of what the harness builds.
OWN_IN_A_PACK = "certificate.json"


def digest(body: bytes) -> str:
    """The sha256 of a file with LF line ends, as a certificate takes it: a checkout may have turned them."""
    return hashlib.sha256(body.replace(b"\r\n", b"\n")).hexdigest()


def files_at(source: Path, commit: str) -> dict[str, bytes]:
    """The package as it stands in a commit, with the licence it is under, by path in the block."""
    tar = subprocess.run(["git", "-C", str(source), "archive", commit, PACKAGE, "LICENSE"], check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        found = {m.name: archive.extractfile(m).read() for m in archive if m.isfile()}
    return {(name if name.startswith(PACKAGE + "/") else f"{PACKAGE}/{name}"): body for name, body in found.items()}


def copy(source: Path, commit: str, block: Path = BLOCK) -> str:
    sha = subprocess.run(["git", "-C", str(source), "rev-parse", f"{commit}^{{commit}}"], check=True, capture_output=True, text=True).stdout.strip()
    files, own = files_at(source, sha), (block / PACKAGE / OWN).read_bytes()
    if f"{PACKAGE}/{OWN}" in files:
        raise SystemExit(f"the harness has a file {OWN} of its own now, and it would write over this Store's")
    shutil.rmtree(block / PACKAGE)
    for name, body in {**files, f"{PACKAGE}/{OWN}": own}.items():
        (block / name).parent.mkdir(parents=True, exist_ok=True)
        (block / name).write_bytes(body)
    digests = {name: digest(body) for name, body in sorted(files.items())}
    (block / "HARNESS_DIGESTS.json").write_text(json.dumps(digests, indent=2) + "\n", encoding="utf-8", newline="\n")
    (block / "HARNESS_COMMIT").write_text(sha + "\n", encoding="utf-8", newline="\n")
    return sha


def copy_pack(source: Path, commit: str, packs: Path = PACKS) -> Path:
    """The pack the harness builds of itself at a commit, in the place of the one held. The Store's own file stays."""
    sha = subprocess.run(["git", "-C", str(source), "rev-parse", f"{commit}^{{commit}}"], check=True, capture_output=True, text=True).stdout.strip()
    with tempfile.TemporaryDirectory() as tmp:
        tar = subprocess.run(["git", "-C", str(source), "archive", sha], check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
            archive.extractall(Path(tmp) / "harness", filter="data")
        out = Path(tmp) / "out"
        subprocess.run([sys.executable, str(Path(tmp) / "harness" / BUILDS_THE_PACK), "--out", str(out)], check=True)
        [built] = [p for p in out.iterdir() if p.is_dir()]
        if (built / OWN_IN_A_PACK).exists():
            raise SystemExit(f"the harness's pack has a file {OWN_IN_A_PACK} of its own now, and it would write over this Store's")
        held = packs / built.name
        own = (held / OWN_IN_A_PACK).read_bytes() if (held / OWN_IN_A_PACK).is_file() else None
        if held.exists():
            shutil.rmtree(held)
        shutil.copytree(built, held)
        if own is not None:
            (held / OWN_IN_A_PACK).write_bytes(own)
    return held


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("source", type=Path)
    parser.add_argument("--commit", default="origin/main")
    args = parser.parse_args()
    sha = copy(args.source, args.commit)
    print(f"copied {sha}")
    print(f"built {copy_pack(args.source, sha).relative_to(BLOCK.parents[1]).as_posix()} from it")


if __name__ == "__main__":
    main()
