"""A block that carries its whole code: the folder its card names is signed, file by file."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core.block_package import PackageError, package_files
from app.core.publisher_registry import (
    BlockSigner,
    BlockVerifier,
    PublisherRegistry,
    base64,
)

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def signed(tmp_path):
    """Two unlike blocks signed by one publisher: one carries a package, one does not."""
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    registry = PublisherRegistry(path=tmp_path / "publishers.json")
    registry.register("maker", "Maker", "maker@example.org", base64.b64encode(raw).decode("ascii"), "reviewed")
    for name, card in (("whole", {"package": "engine"}), ("thin", {})):
        block = tmp_path / name
        (block / "engine" / "parts").mkdir(parents=True)
        (block / "block.json").write_text(json.dumps({"id": name, **card}), encoding="utf-8")
        (block / "block.py").write_text("X = 1\n", encoding="utf-8")
        (block / "engine" / "__init__.py").write_text("", encoding="utf-8")
        (block / "engine" / "parts" / "page.html").write_bytes(b"<p>one</p>\n")
        BlockSigner.sign_block(block, "maker", key)
    verifier = BlockVerifier(registry=registry)
    return tmp_path, lambda name: verifier.verify_block(tmp_path / name)


def test_the_folder_a_card_names_is_signed_and_no_other(signed):
    root, verify = signed
    digests = {n: set(json.loads((root / n / "block.json").read_text(encoding="utf-8"))["digests"]) for n in ("whole", "thin")}
    assert digests["thin"] == {"block.json", "block.py"}
    assert digests["whole"] == digests["thin"] | {"engine/__init__.py", "engine/parts/page.html"}
    assert verify("whole")["verified"] and verify("thin")["verified"]


@pytest.mark.parametrize("change", ["changed", "added", "taken away", "card"])
def test_any_change_to_the_package_breaks_its_signature(signed, change):
    root, verify = signed
    page = root / "whole" / "engine" / "parts" / "page.html"
    if change == "changed":
        page.write_text("<p>two</p>\n", encoding="utf-8")
    elif change == "added":
        page.with_name("new.py").write_text("", encoding="utf-8")
    elif change == "taken away":
        page.unlink()
    else:
        card = root / "whole" / "block.json"
        card.write_text(json.dumps({k: v for k, v in json.loads(card.read_text(encoding="utf-8")).items() if k != "package"}), encoding="utf-8")
    assert verify("whole")["verified"] is False
    assert verify("thin")["verified"] is True


def test_line_ends_and_what_a_run_leaves_behind_change_nothing(signed):
    root, verify = signed
    page = root / "whole" / "engine" / "parts" / "page.html"
    page.write_bytes(page.read_bytes().replace(b"\n", b"\r\n"))
    (root / "whole" / "engine" / "__pycache__").mkdir()
    (root / "whole" / "engine" / "__pycache__" / "a.cpython-311.pyc").write_bytes(b"x")
    (root / "whole" / "engine" / "b.pyc").write_bytes(b"x")
    assert verify("whole")["verified"] is True


@pytest.mark.parametrize("named,said", [
    ("../thin", "must be the name of a folder"), ("engine/parts", "must be the name of a folder"), (["engine"], "must be the name of a folder"),
    ("missing", "has no such folder"), ("block", "has no such folder"), ("empty", "holds no files"),
])
def test_a_package_that_cannot_be_carried_is_refused(signed, named, said):
    root, verify = signed
    (root / "whole" / "empty").mkdir()
    with pytest.raises(PackageError, match=said):
        package_files(root / "whole", {"package": named})
    card = root / "whole" / "block.json"
    card.write_text(json.dumps({**json.loads(card.read_text(encoding="utf-8")), "package": named}), encoding="utf-8")
    answer = verify("whole")
    assert answer["verified"] is False and said in answer["reason"]


def test_a_certificate_lists_every_file_of_the_package(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "app" / "core").mkdir(parents=True)
    for name in ("scripts/certificates.py", "app/core/block_package.py"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    block = tmp_path / "block_registry" / "whole"
    (block / "engine").mkdir(parents=True)
    for name, text in (("block.json", '{"id": "whole", "package": "engine"}'), ("block.py", ""), ("engine/a.py", ""), ("engine/b.py", "")):
        (block / name).write_text(text, encoding="utf-8")
    checks = ("does_its_job", "refuses_bad_input", "is_real", "runs_outside_the_store", "of_its_kind")

    def told(*names):
        files = [f"block_registry/whole/{name}" for name in names]
        script = (
            "import json,sys; sys.path.insert(0,'scripts'); import certificates as c; "
            f"r={{'schema':c.SCHEMA,'id':'whole','kind':'block','verdict':'pass','level':'pilot','testing':{{'ran':6,'passed':6,'not_covered':[]}},"
            f"'grading':dict.fromkeys({checks!r},'pass'),'limits':[],'reason':'','files':{files!r},'packages':[],'needs_account':[],"
            f"'content_hash':c.content_hash(c.ROOT,{files!r}),'tested_by':'one','graded_by':'one','graded_at':'2026-12-23'}}; print(c.write(c.ROOT,[r]))"
        )
        return subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.strip()

    assert "does not list 1 files of the block's package, block_registry/whole/engine/b.py first" in told("block.py", "engine/a.py")
    assert told("block.py", "engine/a.py", "engine/b.py") == "[]"
