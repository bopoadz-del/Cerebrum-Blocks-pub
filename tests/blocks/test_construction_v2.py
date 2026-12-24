"""construction_v2 is the Shovel's construction code. One invented project goes through the block from its quantities to its
handover, each step fed by the ones before it, and every answer is what the Shovel itself gave for the same project
(``tests/fixtures/construction_v2_project.json``, made by the file beside it)."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_whole_project_as_the_shovel_answers_it(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    run = _load("construction_v2_folder", ROOT / "block_registry" / "construction_v2" / "block.py").run
    story = _load("construction_v2_project", ROOT / "tests" / "fixtures" / "construction_v2_project.py")
    said = story.project(lambda action, **fields: run(action=action, **fields), tmp_path)
    shovel = json.loads(story.EXPECTED.read_text(encoding="utf-8"))
    assert list(said) and said.keys() == shovel.keys()
    assert {step: answer for step, answer in said.items() if answer != shovel[step]} == {}
