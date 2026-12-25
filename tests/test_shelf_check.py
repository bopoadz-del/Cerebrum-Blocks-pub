"""scripts/shelf_check.py: what a pull request to the shelf is held to."""
from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("shelf_check", REPO / "scripts" / "shelf_check.py")
shelf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shelf)
CARDS = sorted(p.parent.name for p in (REPO / "block_registry").glob("*/block.json"))


def _shelf_of(tmp_path, *names):
    (tmp_path / "data").mkdir()
    shutil.copy(REPO / "data" / "publishers.json", tmp_path / "data")
    for name in names:
        shutil.copytree(REPO / "block_registry" / name, tmp_path / "block_registry" / name)
    return tmp_path


@pytest.mark.parametrize("name", [CARDS[0], CARDS[-1]])
def test_a_card_is_refused_when_its_file_id_or_text_is_changed(tmp_path, name):
    root = _shelf_of(tmp_path, *[n for n in (CARDS[0], CARDS[-1])])
    assert shelf.card_faults(root) == []
    code, card = (root / "block_registry" / name / f for f in ("block.py", "block.json"))
    whole = code.read_bytes(), card.read_bytes()
    code.write_bytes(whole[0] + b"\n# changed\n")
    assert len(shelf.card_faults(root)) == 1 and shelf.card_faults(root)[0].startswith(f"{name}: ")
    code.write_bytes(whole[0])
    card.write_text(json.dumps({**json.loads(whole[1]), "id": "another"}), encoding="utf-8")
    assert shelf.card_faults(root) == [f"{name}: the card's id is not its folder's name"]
    card.write_text("{", encoding="utf-8")
    assert "cannot be read" in shelf.card_faults(root)[0]


TREE = {
    "tests/test_a.py": "from app.blocks.alpha import AlphaBlock\n",
    "tests/deep/test_b.py": "def test():\n    from app.core import helper\n",
    "tests/test_c.py": "NAME = 'gamma'\n",
    "tests/test_d.py": "import os\n",
}


@pytest.mark.parametrize("changed,picked", [
    (["app/blocks/alpha.py"], ["tests/test_a.py"]),
    (["app/core/helper.py"], ["tests/deep/test_b.py"]),
    (["app/core/__init__.py"], ["tests/deep/test_b.py"]),
    (["block_registry/gamma/block.json"], ["tests/test_c.py"]),
    (["tests/test_d.py", "app/blocks/alpha.py"], ["tests/test_a.py", "tests/test_d.py"]),
    (["README.md", "block_registry/README.md"], []),
    (["block_store/packs/gamma/manifest.json"], ["tests/test_c.py"]),
    (["block_store/packs/README.md"], []),
])
def test_only_the_tests_of_what_changed_are_picked(tmp_path, changed, picked):
    for path, text in TREE.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    assert shelf.tests_for(changed, tmp_path) == picked


def _started_by(name):
    document = yaml.safe_load((REPO / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    return set(document.get("on", document.get(True)))


@pytest.mark.parametrize("name", ["ci.yml", "docker-publish.yml", "lane2-conformance.yml", "neutral-platform.yml", "deploy-aws.yml"])
def test_a_platform_check_is_started_by_hand_only(name):
    assert _started_by(name) == {"workflow_dispatch"}
    assert _started_by("shelf.yml") == {"pull_request", "workflow_dispatch"}


@pytest.mark.parametrize("copies,built_in", [
    ("COPY a.lock *.whl /build/\nCOPY scripts ./scripts", "block_store/packs/{name}"),
    ("COPY requirements.txt .\nCOPY . .", "."),
    ("COPY missing.txt /x", "."),
])
@pytest.mark.parametrize("name", ["one", "two"])
def test_a_changed_packs_image_is_built_where_its_dockerfile_copies_from(tmp_path, name, copies, built_in):
    pack = tmp_path / "block_store" / "packs" / name
    for path, text in {pack / "manifest.json": json.dumps({"dockerfile": "Dockerfile"}), pack / "Dockerfile": f"FROM x\n{copies}\n",
                       pack / "a.lock": "", pack / "k-1.whl": "", pack / "scripts" / "gate.py": "", tmp_path / "requirements.txt": "",
                       tmp_path / "block_store" / "packs" / "plain" / "manifest.json": "{}"}.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    changed = [f"block_store/packs/{name}/k-1.whl", "block_store/packs/plain/manifest.json", "block_store/packs/gone/x", "app/a.py"]
    assert shelf.images_for(changed, tmp_path) == [(built_in.format(name=name), f"block_store/packs/{name}/Dockerfile")]
    assert shelf.images_for(["app/a.py", "block_store/packs/README.md"], tmp_path) == []
