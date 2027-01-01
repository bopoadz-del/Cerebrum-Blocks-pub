"""ST-3 (ORDERS 0815Z B5): canned figures become data inputs with a source,
and per-product publish scripts give way to the generic publisher."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KNOWLEDGE = ROOT / "app" / "knowledge"


def _write(tmp_path, name, doc):
    p = tmp_path / name
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


# -- ppm_licensing_resolver markets ----------------------------------------------------------


def test_no_market_data_is_shipped_and_without_the_product_s_every_market_is_refused(monkeypatch):
    from app.blocks import ppm_licensing_resolver as ppm

    assert not (KNOWLEDGE / "ppm_markets.json").exists()
    assert not hasattr(ppm, "DEMO_MARKETS") and not hasattr(ppm, "MARKETS_PATH")
    monkeypatch.delenv("PPM_MARKETS_PATH", raising=False)
    for market in ("uae", "generic", "zz"):
        with pytest.raises(ppm.GuardError) as e:
            ppm.guard_request(market=market)
        assert e.value.code == "market_data_missing"


@pytest.mark.parametrize("demo,unsupported", [(["m1", "m2"], ["m9"]), (["zz"], [])])
def test_market_sets_load_from_any_file(tmp_path, demo, unsupported):
    from app.blocks.ppm_licensing_resolver import load_markets

    p = _write(tmp_path, "m.json", {"source": {"origin": "o"}, "demo_markets": demo,
                                    "unsupported_markets": unsupported})
    d, u, src = load_markets(p)
    assert d == set(demo) and u == set(unsupported) and src["origin"] == "o"


@pytest.mark.parametrize("doc,msg", [
    ({"demo_markets": ["a"]}, "no source record"),
    ({"source": {"origin": "o"}, "demo_markets": []}, "no demo markets"),
    ({"source": {"origin": "o"}, "demo_markets": ["a"], "unsupported_markets": ["a"]}, "both demo and unsupported"),
    ({"source": {"origin": "o"}, "demo_markets": "uae"}, "must be a list"),
    ({"source": {"origin": "o"}, "demo_markets": ["a"], "unsupported_markets": "ksa"}, "must be a list"),
    ({"source": {"origin": "o"}, "demo_markets": ["a", ""]}, "blank or non-string"),
    ({"source": {"origin": "o"}, "demo_markets": ["a", "  "]}, "blank or non-string"),
    ({"source": {"origin": "o"}, "demo_markets": ["a", 7]}, "blank or non-string"),
])
def test_bad_market_files_are_refused(tmp_path, doc, msg):
    from app.blocks.ppm_licensing_resolver import load_markets

    with pytest.raises(ValueError, match=msg):
        load_markets(_write(tmp_path, "m.json", doc))


def test_the_guard_reads_a_substituted_markets_file(tmp_path):
    from app.blocks.ppm_licensing_resolver import GuardError, guard_request

    p = _write(tmp_path, "m.json", {"source": {"origin": "o"}, "demo_markets": ["zz"],
                                    "unsupported_markets": ["uae"]})
    guard_request(market="zz", markets_path=p, demo_only=True)
    with pytest.raises(GuardError) as e:
        guard_request(market="uae", markets_path=p)
    assert e.value.code == "market_unsupported"
    # another product's file says the opposite, so the outcome is the file's, not a literal's
    q = _write(tmp_path, "n.json", {"source": {"origin": "o"}, "demo_markets": ["uae"],
                                    "unsupported_markets": ["zz"]})
    guard_request(market="uae", markets_path=q)
    with pytest.raises(GuardError):
        guard_request(market="zz", markets_path=q)


def _rules():
    from tests import ppm_market_data

    return ppm_market_data.MARKETS["markets"]


def _scope_file(tmp_path, **over):
    doc = {"source": {"origin": "o", "evidence_class": "B"}, "demo_markets": ["atl", "atl_city", "generic"],
           "unsupported_markets": ["mu"],
           "market_aliases": {"atl_city": "atl", "mu": "mu"},
           "market_labels": {"atl": "Atlantis", "mu": "Mu", "generic": "generic"},
           "markets": {"atl": _rules()["uae"], "generic": _rules()["generic"]}}
    doc.update(over)
    return _write(tmp_path, "m.json", doc)


@pytest.mark.parametrize("allowed,refused", [("zz", "uae"), ("uae", "zz")])
def test_the_default_guard_reads_markets_path_not_literals(tmp_path, monkeypatch, allowed, refused):
    from app.blocks import ppm_licensing_resolver as ppm

    p = _write(tmp_path, "m.json", {"source": {"origin": "o"}, "demo_markets": [allowed],
                                    "unsupported_markets": [refused]})
    monkeypatch.setenv("PPM_MARKETS_PATH", str(p))
    ppm.guard_request(market=allowed)
    with pytest.raises(ppm.GuardError) as e:
        ppm.guard_request(market=refused)
    assert e.value.code == "market_unsupported"


def test_guard_messages_are_generated_from_the_market_data(tmp_path, monkeypatch):
    from app.blocks.ppm_licensing_resolver import GuardError, guard_request
    from tests import ppm_market_data

    p = _scope_file(tmp_path)
    with pytest.raises(GuardError) as e:
        guard_request(market="mu", markets_path=p)
    assert e.value.message == "Mu is unsupported and stripped. Supported markets: Atlantis and generic only."
    with pytest.raises(GuardError) as e:
        guard_request(market="uae", markets_path=p)
    assert e.value.message == "Supported markets: Atlantis and generic only."
    with pytest.raises(GuardError) as e:
        guard_request(market="zz", markets_path=p, demo_only=True)
    assert (e.value.code, e.value.message) == ("market_not_demo_geography", "Pilot demo fixtures are Atlantis + generic only.")
    ppm_market_data.use(monkeypatch, tmp_path, name="theirs.json")
    with pytest.raises(GuardError) as e:
        guard_request(market="ksa")
    assert e.value.message == "KSA is unsupported and stripped. Supported markets: UAE and generic only."


def test_router_aliases_and_packs_come_from_the_market_data(tmp_path, monkeypatch):
    from app.blocks.ppm_licensing_resolver import GuardError, MarketRouter
    from tests import ppm_market_data

    router = MarketRouter(_scope_file(tmp_path))
    assert router.normalize("atl_city") == "atl" and router.normalize("generic") == "generic"
    with pytest.raises(GuardError):
        router.normalize("dubai")
    assert router.licensing_pack("atl_city")["licenses"] == _rules()["uae"]["licensing"]["licenses"]
    assert router.ppm_pack("atl")["duties"] == _rules()["uae"]["ppm"]["duties"]
    assert router.licensing_pack("generic")["licenses"] == _rules()["generic"]["licensing"]["licenses"]
    # another product's data maps its own names to its own rules
    ppm_market_data.use(monkeypatch, tmp_path, name="theirs.json")
    theirs = MarketRouter()
    assert theirs.normalize("Sharjah") == "uae" and theirs.ppm_pack("dubai")["tasks"] == _rules()["uae"]["ppm"]["tasks"]
    assert theirs.ppm_pack("generic")["duties"] != _rules()["uae"]["ppm"]["duties"]


@pytest.mark.parametrize("kind, action", [("ppm", "ppm_pack"), ("licensing", "licensing_pack")])
def test_a_market_the_data_gives_no_rules_for_is_refused(tmp_path, kind, action):
    from app.blocks.ppm_licensing_resolver import GuardError, MarketRouter

    other = "licensing" if kind == "ppm" else "ppm"
    p = _scope_file(tmp_path, markets={"atl": {other: _rules()["uae"][other]}})
    for market in ("atl", "generic"):
        with pytest.raises(GuardError) as e:
            getattr(MarketRouter(p), action)(market)
        assert e.value.code == "market_data_missing" and kind in e.value.message


def test_resolver_source_has_no_emirate_list_or_uae_branch():
    text = (ROOT / "app/blocks/ppm_licensing_resolver.py").read_text(encoding="utf-8")
    assert '== "uae"' not in text and '"sharjah"' not in text and '"ajman"' not in text
    assert "KSA is unsupported" not in text and "UAE and generic only" not in text
    # no market's rules stand in the code: no licence, duty or task of any market
    for word in ('"UAE-', '"GEN-', '"STAT-', '"PPM-CD', "civil_defense", "DTCM", "Domain Encoding Sheet"):
        assert word not in text, word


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
