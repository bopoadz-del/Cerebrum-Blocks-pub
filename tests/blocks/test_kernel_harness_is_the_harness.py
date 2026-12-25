"""The harness in the block is the harness: a file edited here, added or left out is not what its own repository tested."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BLOCK = ROOT / "block_registry" / "kernel_harness"

spec = importlib.util.spec_from_file_location("copy_from_harness", ROOT / "scripts" / "copy_from_harness.py")
copier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(copier)


def drift(block: Path) -> list[str]:
    """The files of the block's harness that are not as they were in the harness's commit."""
    listed = json.loads((block / "HARNESS_DIGESTS.json").read_text(encoding="utf-8"))
    there = {p.relative_to(block).as_posix(): p for p in (block / "kharness").rglob("*")
             if p.is_file() and "__pycache__" not in p.parts}
    changed = [name for name, want in listed.items() if name not in there or copier.digest(there[name].read_bytes()) != want]
    return sorted([*changed, *(set(there) - set(listed) - {f"kharness/{copier.OWN}"})])


def test_every_file_is_the_harness_as_it_was_copied():
    assert drift(BLOCK) == []
    assert re.fullmatch(r"[0-9a-f]{40}\n", (BLOCK / "HARNESS_COMMIT").read_text(encoding="utf-8"))
    assert (BLOCK / "kharness" / copier.OWN).is_file()


@pytest.mark.parametrize("name", ["kharness/exitchecks.py", "kharness/ui/index.html"])
def test_a_file_edited_added_or_left_out_is_named(tmp_path, name):
    here = tmp_path / "kernel_harness"
    shutil.copytree(BLOCK, here, ignore=shutil.ignore_patterns("__pycache__"))
    file, body = here / name, (here / name).read_bytes()
    file.write_bytes(body + b" ")
    assert drift(here) == [name]
    file.write_bytes(body)
    added = file.with_name("added.py")
    added.write_text("")
    assert drift(here) == [added.relative_to(here).as_posix()]
    added.unlink()
    file.unlink()
    assert drift(here) == [name]


@pytest.mark.parametrize(("name", "body"), [("doors.py", "A = 1\n"), ("ui/page.html", "<p>5</p>\n")])
def test_a_copy_is_the_commit_and_keeps_this_stores_own_file(tmp_path, name, body):
    source, block = tmp_path / "harness", tmp_path / "block"
    for path, text in {source / "kharness" / name: body, source / "LICENSE": "ours\n", block / "kharness" / copier.OWN: "own = 1\n",
                       block / "kharness" / "gone.py": "old = 1\n"}.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    git = ["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@t.invalid", "-c", "core.autocrlf=false"]
    for step in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "x"]):
        subprocess.run([*git, *step], check=True)
    (source / "kharness" / name).write_text("not committed")
    sha = copier.copy(source, "HEAD", block)
    assert (block / "HARNESS_COMMIT").read_text() == sha + "\n"
    there = {p.relative_to(block / "kharness").as_posix(): p.read_bytes().decode() for p in (block / "kharness").rglob("*") if p.is_file()}
    assert there == {name: body, "LICENSE": "ours\n", copier.OWN: "own = 1\n"}
    assert drift(block) == []
