"""ST-3 (ORDERS 0815Z B5): canned figures become data inputs with a source,
and per-product publish scripts give way to the generic publisher."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# -- one generic publisher -------------------------------------------------------------------


def test_a_domain_kit_is_published_by_the_generic_publisher():
    manifest = json.loads((ROOT / "block_store/kits/automotive/manifest.json").read_text(encoding="utf-8"))
    script = manifest["source"]["publish_script"]
    assert script == "scripts/publish_kit.py"
    run = subprocess.run([sys.executable, str(ROOT / script), "--domain", "automotive", "--check"],
                         capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.parametrize("slug", ["acme/widgets", "someone-else/fork"])
def test_publisher_identity_comes_from_the_repository_not_a_literal(slug):
    sys.path.insert(0, str(ROOT / "scripts"))
    import publish_kit

    ident = publish_kit.repo_identity({"GITHUB_REPOSITORY": slug})
    assert ident == {"owner": slug.split("/")[0], "repo": f"https://github.com/{slug}"}
    m = publish_kit._build_manifest("automotive", ident)
    assert m["author"] == slug.split("/")[0] and m["source"]["repo"] == ident["repo"]


def _git_checkout(tmp_path, name, origin):
    d = tmp_path / name
    d.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    if origin:
        subprocess.run(["git", "remote", "add", "origin", origin], cwd=d, check=True)
    return d


@pytest.mark.parametrize("origin,slug", [
    ("https://github.com/acme/widgets.git", "acme/widgets"),
    ("git@github.com:someone-else/fork", "someone-else/fork"),
])
def test_repo_identity_parses_the_git_origin(tmp_path, origin, slug):
    sys.path.insert(0, str(ROOT / "scripts"))
    import publish_kit

    ident = publish_kit.repo_identity({}, checkout=_git_checkout(tmp_path, "c", origin))
    assert ident == {"owner": slug.split("/")[0], "repo": f"https://github.com/{slug}"}


@pytest.mark.parametrize("origin", [None, "https://gitlab.example/acme/widgets.git"])
def test_repo_identity_raises_without_env_or_github_origin(tmp_path, origin):
    sys.path.insert(0, str(ROOT / "scripts"))
    import publish_kit

    with pytest.raises(RuntimeError, match="cannot determine the repository owner"):
        publish_kit.repo_identity({}, checkout=_git_checkout(tmp_path, "c", origin))


@pytest.mark.parametrize("slug", ["acme/widgets", "someone-else/fork"])
def test_stamp_identity_regenerates_author_and_repo(tmp_path, slug):
    sys.path.insert(0, str(ROOT / "scripts"))
    import publish_kit

    m = tmp_path / "manifest.json"
    m.write_text((ROOT / "block_store/kits/automotive/manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    out = publish_kit.stamp_identity(m, publish_kit.repo_identity({"GITHUB_REPOSITORY": slug}))
    on_disk = json.loads(m.read_text(encoding="utf-8"))
    assert on_disk == out
    assert on_disk["author"] == slug.split("/")[0]
    assert on_disk["source"]["repo"] == f"https://github.com/{slug}"
    assert on_disk["source"]["publish_script"] == "scripts/publish_kit.py"


def test_publisher_carries_no_owner_handle_and_manifest_matches_the_repo():
    text = (ROOT / "scripts/publish_kit.py").read_text(encoding="utf-8")
    manifest = json.loads((ROOT / "block_store/kits/automotive/manifest.json").read_text(encoding="utf-8"))
    assert '"author": "' not in text and "github.com/" + manifest["author"] not in text
    assert manifest["source"]["repo"] == "https://github.com/" + manifest["author"] + "/Cerebrum-Blocks"
