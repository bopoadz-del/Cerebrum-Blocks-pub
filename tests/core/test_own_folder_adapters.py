"""An adapter that uses ``sys`` only to find the folder it carries is no more privileged than one that does not."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.block_capabilities import BlockCapabilities, sys_only_finds_own_folder
from app.core.block_validation import BlockValidationResult, BlockValidator, CertificationStore

ROOT = Path(__file__).resolve().parents[2]
OWN = """import sys
from pathlib import Path
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from kwork import run
"""
SIBLING = """import sys
from pathlib import Path
_HERE = Path(__file__).resolve().parent
for _other in (_HERE.parent / "other", _HERE / "block_registry" / "other"):
    if (_other / "kother").is_dir():
        if str(_other) not in sys.path:
            sys.path.insert(0, str(_other))
        break
from kother import run
"""
MORE = {
    "another module": OWN + "sys.modules.clear()\n",
    "a fixed place": "import sys\nsys.path.insert(0, '/srv/other')\n",
    "from the caller": OWN + "def run(folder):\n    sys.path.insert(0, folder)\n",
    "a parameter of the same name": OWN + "def run(_HERE):\n    sys.path.insert(0, _HERE)\n",
    "bound again": OWN + "_HERE = input()\nsys.path.insert(0, _HERE)\n",
    "bound by with": OWN + "with thing() as _HERE:\n    sys.path.insert(0, _HERE)\n",
    "another name for it": "import sys as s\ns.exit(0)\n",
    "a part of it": "from sys import modules\n",
    "handed on": OWN + "helper(sys)\n",
    "the path handed on": OWN + "helper(sys.path)\n",
    "up by text": "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).parent / '../..'))\n",
    "Path is not Path": OWN.replace("from pathlib import Path", "from mine import Path"),
    "file is not the file": "__file__ = '/x'\n" + OWN,
}


def _folder(root, source, imports):
    folder = root / "block_registry" / "carried"
    folder.mkdir(parents=True)
    (folder / "block.json").write_text(json.dumps({"id": "carried", "permissions": {"network": False, "filesystem": False, "imports": imports, "blocks": []}}), encoding="utf-8")
    (folder / "block.py").write_text(source, encoding="utf-8")
    return folder


@pytest.mark.parametrize("source", [OWN, SIBLING], ids=["its own", "a sibling's"])
def test_finding_the_folder_is_no_privilege_and_needs_no_word_on_the_card(tmp_path, source):
    folder = _folder(tmp_path, source, ["sys"])
    caps = BlockCapabilities.from_registry("carried", tmp_path / "block_registry")
    assert caps.is_safe_for_in_process and caps.imports == []
    validator = BlockValidator(certification_store_path=tmp_path / "c.json")
    assert validator._scan_ast(folder, {"imports": []}) == []


@pytest.mark.parametrize("source", MORE.values(), ids=MORE)
def test_anything_more_is(tmp_path, source):
    folder = _folder(tmp_path, source, ["sys"])
    assert not BlockCapabilities.from_registry("carried", tmp_path / "block_registry").is_safe_for_in_process
    if "sys as s" in source or "import sys\n" in source:
        assert any("'sys'" in r for r in BlockValidator(certification_store_path=tmp_path / "c.json")._scan_ast(folder, {"imports": []}))


def test_every_adapter_of_the_store_that_imports_sys_only_finds_its_folder():
    more = []
    for adapter in sorted((ROOT / "block_registry").glob("*/block.py")):
        tree = ast.parse(adapter.read_text(encoding="utf-8"))
        if any(isinstance(n, ast.Import) and any(a.name == "sys" for a in n.names) for n in ast.walk(tree)) and not sys_only_finds_own_folder(tree):
            more.append(adapter.parent.name)
    assert more == []


def test_a_real_privilege_beside_it_still_counts():
    assert BlockCapabilities.from_registry("recommendation_template").privileged_imports == ["os"]
    assert not BlockCapabilities.from_registry("database").is_safe_for_in_process


SAVES = """
import sys
from pathlib import Path
from app.core.block_validation import BlockValidationResult, CertificationStore
store = CertificationStore(Path(sys.argv[1]))
for i in range(60):
    store.save_result(BlockValidationResult(f"{sys.argv[2]}-{i}", "1", "p", "passed"))
"""


def test_processes_that_start_in_one_folder_do_not_take_each_others_temp_file(tmp_path):
    file = tmp_path / "certs.json"
    started = [subprocess.Popen([sys.executable, "-c", SAVES, str(file), str(n)], cwd=ROOT, stderr=subprocess.PIPE, text=True) for n in range(3)]
    assert [(p.communicate(timeout=120)[1][-300:], p.returncode) for p in started] == [("", 0)] * 3
    assert len(CertificationStore(file)._results) >= 60
    assert [p.name for p in tmp_path.iterdir()] == ["certs.json"]


def test_a_result_that_cannot_be_written_down_is_still_the_result(tmp_path, monkeypatch):
    folder = _folder(tmp_path, OWN, [])
    validator = BlockValidator(certification_store_path=tmp_path / "c.json")

    def full(result: BlockValidationResult) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(validator.certification_store, "save_result", full)
    assert validator.validate_block(folder).block_id == "carried"
