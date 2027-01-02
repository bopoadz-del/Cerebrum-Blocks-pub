"""scripts/certificates.py: each item of the Store holds its own certificate."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app.core.publisher_registry import BlockSigner

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("certificates", REPO / "scripts" / "certificates.py")
cert = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cert)

ITEMS = {
    "block": ("alpha", "block_registry/alpha/block.py", "block_registry/alpha/certificate.json"),
    "kit": ("beta", "block_store/kits/beta/manifest.json", "block_store/kits/beta/certificate.json"),
    "kernel": ("gamma", "block_store/kits/universal_kernel/wave9/gamma/code.py",
               "block_store/kits/universal_kernel/wave9/gamma/certificate.json"),
    "pack": ("delta", "domain_packs/delta/pack.json", "domain_packs/delta/certificate.json"),
    "container": ("epsilon", "app/containers/epsilon.py", "app/containers/epsilon.certificate.json"),
    "store_container": ("zeta", "block_store/containers/zeta.py", "block_store/containers/zeta.certificate.json"),
}


@pytest.fixture()
def store(tmp_path):
    for _name, code, _where in ITEMS.values():
        (tmp_path / code).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / code).write_text(f"# {code}\n", encoding="utf-8")
    return tmp_path


def _record(root, kind, **changes):
    name, code, _ = ITEMS[kind]
    record = {
        "schema": cert.SCHEMA, "about": cert.ABOUT, "id": name, "kind": kind, "verdict": "pass", "level": "pilot",
        "testing": {"ran": 6, "passed": 6, "not_covered": []}, "grading": dict.fromkeys(cert.CHECKS, "pass"), "limits": [], "reason": "",
        "files": [code], "packages": [], "needs_account": [], "content_hash": cert.content_hash(root, [code]),
        "tested_by": "one", "graded_by": "one", "graded_at": "2026-12-23",
    }
    return {**record, **changes}


@pytest.mark.parametrize("kind", list(ITEMS))
def test_a_certificate_stands_with_its_item_and_ends_when_its_code_changes(store, kind):
    _, code, where = ITEMS[kind]
    # The Store's block holds its own certificate too: a block without one is a fault of its own.
    assert cert.write(store, [_record(store, kind)] + ([] if kind == "block" else [_record(store, "block")])) == []
    assert json.loads((store / where).read_text(encoding="utf-8"))["verdict"] == "pass"
    assert cert.certificate_faults(store) == []
    (store / code).write_text("# changed\n", encoding="utf-8")
    assert cert.certificate_faults(store) == [
        f"{where}: has ended: its code changed after it was given (grade it again, or run drop-ended)"]
    (store / code).unlink()
    (store / code).parent.joinpath("other.py").write_text("", encoding="utf-8")
    assert all("no longer in the Store" in f for f in cert.certificate_faults(store))


@pytest.mark.parametrize("change,said", [
    ({"verdict": "good"}, "has verdict 'good'"),
    ({"schema": "v0"}, "is not schema"),
    ({"level": "production"}, "passes for level 'production'"),
    ({"level": None}, "passes for level None"),
    ({"testing": {"ran": 5, "passed": 5, "not_covered": []}}, "fewer than 6 tests run"),
    ({"testing": {"ran": 9, "passed": 8, "not_covered": []}}, "one that did not pass"),
    ({"testing": {"ran": 9, "passed": 9}}, "does not say in 'testing' what was not covered"),
    ({"testing": {"ran": 9, "passed": 9, "not_covered": ["the export"]}}, "passes in full and names something"),
    ({"files": ["block_registry/alpha/block.json"]}, "does not list the block's own block.py"),
    ({"files": ["block_registry/alpha/block.py", "app/blocks/__init__.py"]}, "which changes with every other block"),
    ({"testing": {"ran": 5}}, "says no count of tests"),
    ({"testing": {"ran": True, "passed": True}}, "says no count of tests"),
    ({"grading": {}}, "does not grade each of"),
    ({"grading": {**dict.fromkeys(cert.CHECKS, "pass"), "is_real": "fail"}}, "passes with a check that did not"),
    ({"verdict": "pass_with_limits"}, "names none"),
    ({"verdict": "fail", "level": None}, "is fail and gives no reason"),
    ({"verdict": "not_run", "level": "pilot", "reason": "needs account"}, "names a level and does not pass"),
    ({"files": []}, "lists no files"),
    ({"test_set": ["q1"]}, "has 'test_set', which a certificate does not hold"),
])
def test_a_record_that_is_no_certificate_is_refused_and_nothing_is_written(store, change, said):
    faults = cert.write(store, [_record(store, "kit"), _record(store, "block", **change)])
    assert [f for f in faults if said in f and f.startswith("alpha: ")], faults
    assert not (store / ITEMS["kit"][2]).exists() and not (store / ITEMS["block"][2]).exists()


@pytest.mark.parametrize("change", [
    {"verdict": "pass_with_limits", "limits": ["reads the first 50 pages"],
     "grading": {**dict.fromkeys(cert.CHECKS, "pass"), "of_its_kind": "not_run"}},
    {"verdict": "not_run", "level": None, "reason": "needs account", "testing": {"ran": 0, "passed": 0, "not_covered": ["all of it"]}},
    {"verdict": "fail", "level": None, "reason": "accepts an empty file", "testing": {"ran": 6, "passed": 5, "not_covered": []}},
])
def test_what_is_not_a_plain_pass_is_held_too(store, change):
    assert cert.write(store, [_record(store, "block", **change)]) == []
    assert cert.certificate_faults(store) == []


@pytest.mark.parametrize("kind,other", [("block", "kit"), ("pack", "block")])
def test_a_certificate_put_with_another_item_is_named(store, kind, other):
    cert.write(store, [_record(store, kind)])
    (store / ITEMS[other][2]).write_text((store / ITEMS[kind][2]).read_text(encoding="utf-8"), encoding="utf-8")
    assert [f for f in cert.certificate_faults(store) if "does not stand with it" in f]
    lost = _record(store, kind, id="nowhere")
    if kind == "block":
        (store / "block_registry/nowhere").mkdir()
        (store / "block_registry/nowhere/block.py").write_text("", encoding="utf-8")
        lost["files"] = ["block_registry/nowhere/block.py"]
        lost["content_hash"] = cert.content_hash(store, lost["files"])
        (store / "block_registry/nowhere/block.py").unlink()
        (store / "block_registry/nowhere").rmdir()
    assert f"nowhere: the Store holds no {kind} of that name" in cert.write(store, [lost])


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_the_hash_is_the_same_whatever_the_line_ends(tmp_path, ending):
    (tmp_path / "a.py").write_bytes(f"x = 1{ending}y = 2{ending}".encode())
    (tmp_path / "b.py").write_bytes(b"x = 1\ny = 2\n")
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "a.py").write_bytes(b"x = 1\ny = 2\n")
    assert cert.content_hash(tmp_path, ["a.py"]) == cert.content_hash(tmp_path / "c", ["a.py"])
    assert cert.content_hash(tmp_path, ["a.py"]) != cert.content_hash(tmp_path, ["b.py"])


@pytest.mark.parametrize("before,after", [('{"verdict": "fail"}', '{"verdict": "pass"}'), ("{}", "{ }")])
def test_a_blocks_certificate_is_under_its_signature(tmp_path, before, after):
    (tmp_path / "block.json").write_text('{"id": "alpha"}', encoding="utf-8")
    bare = BlockSigner._compute_digests(tmp_path)
    (tmp_path / "certificate.json").write_text(before, encoding="utf-8")
    held = BlockSigner._compute_digests(tmp_path)
    assert "certificate.json" not in bare and "certificate.json" in held
    (tmp_path / "certificate.json").write_text(after, encoding="utf-8")
    assert BlockSigner._compute_digests(tmp_path) != held


@pytest.mark.parametrize("kind,said", [("block", "Certified by an outside body"), ("kit", "")])
def test_every_certificate_says_what_it_is_in_the_stores_words(store, kind, said):
    """Whoever writes the record, the certificate says it is an internal check by
    an AI lane; one that says anything else is refused where it stands."""
    assert cert.write(store, [_record(store, kind, about=said)]) == []
    path = store / ITEMS[kind][2]
    held = json.loads(path.read_text(encoding="utf-8"))
    assert held["about"] == cert.ABOUT and "not a certification by an outside body" in held["about"]
    path.write_text(json.dumps({**held, "about": said}), encoding="utf-8")
    assert "does not say what a certificate is" in cert.certificate_faults(store)[0]


def test_every_certificate_the_store_holds_is_good():
    assert cert.certificate_faults(REPO) == []


# Two worlds: each its own blocks, and one of them loses its certificate.
@pytest.mark.parametrize("names, lost", [(("alpha", "omega"), "omega"), (("north", "south", "east"), "north")])
def test_check_fails_when_a_blocks_certificate_is_deleted(tmp_path, names, lost):
    records = []
    for name in names:
        (tmp_path / "block_registry" / name).mkdir(parents=True)
        (tmp_path / "block_registry" / name / "block.py").write_text(f"# {name}\n", encoding="utf-8")
        code = f"block_registry/{name}/block.py"
        records.append({
            "schema": cert.SCHEMA, "about": cert.ABOUT, "id": name, "kind": "block", "verdict": "pass", "level": "pilot",
            "testing": {"ran": 6, "passed": 6, "not_covered": []}, "grading": dict.fromkeys(cert.CHECKS, "pass"), "limits": [],
            "reason": "", "files": [code], "packages": [], "needs_account": [], "content_hash": cert.content_hash(tmp_path, [code]),
            "tested_by": "one", "graded_by": "one", "graded_at": "2026-12-23",
        })
    assert cert.write(tmp_path, records) == [] and cert.certificate_faults(tmp_path) == []
    (tmp_path / "block_registry" / lost / "certificate.json").unlink()
    assert cert.certificate_faults(tmp_path) == [f"block_registry/{lost}: holds no certificate"]


def test_a_block_that_never_had_a_certificate_is_a_fault(tmp_path):
    (tmp_path / "block_registry" / "fresh").mkdir(parents=True)
    (tmp_path / "block_registry" / "fresh" / "block.py").write_text("# fresh\n", encoding="utf-8")
    (tmp_path / "block_registry" / "README.md").write_text("not a block\n", encoding="utf-8")
    (tmp_path / "block_registry" / "__pycache__").mkdir()
    assert cert.certificate_faults(tmp_path) == ["block_registry/fresh: holds no certificate"]
