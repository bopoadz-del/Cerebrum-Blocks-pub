"""scripts/pack_level_from_ci.py: a pack's level is what the Store's own check did with its image."""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("pack_level_from_ci", REPO / "scripts" / "pack_level_from_ci.py")
levels = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(levels)


def _store(tmp_path, name, body):
    """A store with one pack, committed, and its certificate tied to the pack's files; the commit."""
    pack = tmp_path / "block_store" / "packs" / name
    files = {pack / "manifest.json": json.dumps({"dockerfile": "Dockerfile"}), pack / "Dockerfile": body}
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t.invalid", "-c", "core.autocrlf=false"]
    for step in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "x"]):
        subprocess.run([*git, *step], check=True)
    listed = sorted(p.relative_to(tmp_path).as_posix() for p in files)
    record = {"files": listed, "content_hash": levels.certificates.content_hash(tmp_path, listed), "level": "prototype",
              "tested_by": "someone", "graded_by": "someone", "testing": {"ran": 6, "passed": 6, "not_covered": ["A real model."]}}
    (pack / "certificate.json").write_text(json.dumps(record), encoding="utf-8")
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def _github(commit, jobs):
    """GitHub's answers for one run: its commit, its jobs as {id: (how it ended, its log)}."""
    def fetch(path):
        if path.endswith("/logs"):
            return jobs[int(path.split("/")[2])][1]
        if "/jobs" in path:
            return json.dumps({"jobs": [{"id": i, "conclusion": ended} for i, (ended, _) in jobs.items()]})
        return json.dumps({"head_sha": commit})
    return fetch


@pytest.mark.parametrize(("name", "body", "run"), [("one", "FROM a\n", "71"), ("two", "FROM b\nRUN gate\n", "9000")])
def test_a_pack_whose_image_a_run_built_is_a_pilot_and_names_the_run(tmp_path, name, body, run):
    commit = _store(tmp_path, name, body)
    log = f"docker build -f block_store/packs/{name}/Dockerfile block_store/packs/{name}\nok\n"
    record, why = levels.level(tmp_path, name, run, _github(commit, {4: ("success", "tests\n"), 5: ("success", log)}))
    assert record["level"] == "pilot" and record["tested_by"] == f"someone{levels.RUN}{run} on commit {commit}"
    assert record["graded_by"] == "someone" and record["testing"]["not_covered"] == ["A real model."] and "job 5" in why
    again, _ = levels.level(tmp_path, name, run, _github(commit, {5: ("success", log)}))
    assert again["tested_by"] == record["tested_by"]


@pytest.mark.parametrize(("name", "body"), [("one", "FROM a\n"), ("two", "FROM b\nRUN gate\n")])
@pytest.mark.parametrize("what", ["failed", "another pack", "not built", "changed since"])
def test_a_pack_no_run_built_as_it_stands_is_a_prototype_and_says_so(tmp_path, name, body, what):
    commit = _store(tmp_path, name, body)
    pack = tmp_path / "block_store" / "packs" / name
    held = json.loads((pack / "certificate.json").read_text())
    held.update(level="pilot", tested_by=f"someone{levels.RUN}3 on commit abc")
    log = f"docker build -f block_store/packs/{name}/Dockerfile .\n"
    jobs = {"failed": {5: ("failure", log)}, "another pack": {5: ("success", log.replace(name, name + "_b"))}, "not built": {5: ("success", "tests\n")},
            "changed since": {5: ("success", log)}}[what]
    if what == "changed since":
        (pack / "Dockerfile").write_text(body + "RUN more\n", encoding="utf-8")
        held["content_hash"] = levels.certificates.content_hash(tmp_path, held["files"])
    (pack / "certificate.json").write_text(json.dumps(held), encoding="utf-8")
    record, why = levels.level(tmp_path, name, "8", _github(commit, jobs))
    assert record["level"] == "prototype" and record["tested_by"] == "someone" and "8" in why
    assert [line.startswith(levels.NO_IMAGE) for line in record["testing"]["not_covered"]] == [False, True]
    again, _ = levels.level(tmp_path, name, "8", _github(commit, jobs))
    assert again["testing"]["not_covered"] == record["testing"]["not_covered"]
