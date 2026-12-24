"""A block that is the operator's alone says so on its own card, and one place reads it.

Before: a list of names decided, and user_auth and migration were not on it. With an ordinary key anybody could list the
people of a product, take one's reset token and sign in as them, or run the operator's steps on the real database.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import dependencies
from app.core import security
from app.core.manifest_contract import operator_only_errors
from app.main import app

ROOT = Path(__file__).resolve().parents[2]
CARDS = {p.parent.name: json.loads(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "block_registry").glob("*/block.json"))}
OPERATORS = [name for name, card in CARDS.items() if card.get("operator_only")]
ORDINARY = {"tier": "standard", "user": "somebody"}


@pytest.fixture
def ask(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CEREBRUM_API_KEY_YARD", "yard-key-0001")
    dependencies.auth_manager.reload()
    client = TestClient(app)

    def post(path, body, key="yard-key-0001"):
        return client.post(path, json=body, headers={"Authorization": f"Bearer {key}"})

    yield post
    monkeypatch.undo()
    dependencies.auth_manager.reload()


@pytest.mark.parametrize("block,given", [
    ("user_auth", {"action": "people"}), ("migration", {"action": "migrate"}), ("migration", {"action": "status"}), ("auth", {"action": "create_key", "name": "x", "role": "admin"}),
    ("workbench", {"brief": "read it", "mutable_paths": ["."]}), ("local_drive", None), ("whatsapp_webhook", {"action": "status"}), ("sap_odata_connector", {"action": "status"})])
@pytest.mark.parametrize("path", ["/execute", "/v1/execute"])
def test_an_ordinary_key_does_not_reach_an_operators_block(ask, block, given, path):
    answer = ask(path, {"block": block, "input": given})
    assert answer.status_code == 403 and "restricted" in answer.text, answer.text[:300]
    assert ask(path, {"block": block, "input": given}, "cb_dev_key").status_code != 403


@pytest.mark.parametrize("name", OPERATORS)
def test_every_card_that_says_so_is_kept_at_each_door(name):
    assert security.is_restricted(name)
    with pytest.raises(security.HTTPException):
        security.enforce_block_access(name, ORDINARY)
    security.enforce_block_access(name, {"tier": "unlimited"})


def test_the_floor_stands_whatever_a_card_says(monkeypatch, tmp_path):
    for name, words in (("email", '{"operator_only": false}'), ("next_one", '{"operator_only": true}'), ("broken", "{"), ("odd", '{"operator_only": "no"}'),
                        ("open_one", '{"id": "open_one"}')):
        (tmp_path / name).mkdir()
        (tmp_path / name / "block.json").write_text(words, encoding="utf-8")
    monkeypatch.setattr(security, "_CARDS", tmp_path)
    asked = {name: security.is_restricted(name) for name in ("email", "next_one", "broken", "odd", "open_one", "not_there", "../next_one")}
    assert asked == {"email": True, "next_one": True, "broken": True, "odd": True, "open_one": False, "not_there": False, "../next_one": False}
    monkeypatch.setattr(security, "_OPENED", {"next_one"})
    assert security.is_restricted("next_one") is False  # what the operator has opened by name is open


@pytest.mark.parametrize("name", ["user_auth", "database"])
def test_a_block_that_stands_ready_is_not_handed_out_by_another_block(monkeypatch, name):
    """A workflow or a chain takes its steps' blocks from what stands ready: the operator's call before made it ready."""
    ready = dependencies._Instances({name: object(), "memory": object()})
    monkeypatch.setattr(security, "_in_request", security.contextvars.ContextVar("t", default=True))
    monkeypatch.setattr(security, "_current_auth", security.contextvars.ContextVar("a", default=ORDINARY))
    from app.blocks.workflow import WorkflowBlock

    block = WorkflowBlock()
    block._instance_cache = ready
    assert block.resolve_block("memory") is not None
    with pytest.raises(security.HTTPException):
        block.resolve_block(name)
    with security.as_the_server():
        assert ready.get(name) is not None
    with pytest.raises(security.HTTPException):
        ready.get(name)


def test_the_check_of_a_key_still_works_for_an_ordinary_key(ask, monkeypatch):
    monkeypatch.setattr(dependencies, "block_instances", dependencies._Instances())
    for _ in range(2):  # made for the first, there for the second
        assert ask("/v1/auth/validate", {"api_key": "nobody"}).status_code == 200
    assert ask("/v1/auth/keys", {"name": "x"}).status_code == 403


def whose_is_open(name, card, server_words):
    """A card names a database or a program, and nothing says whose it is: neither that it is the operator's, nor that
    the block is told by the server whose data it works on."""
    named = {part.get("kind") for key in ("reads", "writes") for part in card.get(key) or [] if part.get("scope") != "vector"}
    return bool(named & {"database", "subprocess"}) and not security.is_restricted(name) and server_words is not None and "tenant_id" not in server_words


@pytest.mark.parametrize("name", [n for n, card in CARDS.items() if any(p.get("kind") in ("database", "subprocess") and p.get("scope") != "vector" for k in ("reads", "writes") for p in card.get(k) or [])])
def test_a_block_with_a_database_or_a_program_says_whose_it_is(name):
    from app.blocks import get_block

    assert operator_only_errors(CARDS[name]) == []
    assert not whose_is_open(name, CARDS[name], getattr(get_block(name), "server_words", None))


@pytest.mark.parametrize("card,words,left_open", [
    ({"writes": [{"kind": "database", "scope": "sql"}]}, (), True), ({"reads": [{"kind": "subprocess", "scope": "x"}]}, ("user_id",), True),
    ({"writes": [{"kind": "database", "scope": "sql"}]}, ("tenant_id",), False), ({"writes": [{"kind": "database", "scope": "vector"}]}, (), False), ({}, (), False)])
def test_the_next_block_is_caught(card, words, left_open):
    assert whose_is_open("the_next_block", card, words) is left_open


def test_the_word_is_true_or_false():
    assert operator_only_errors({"operator_only": "yes"}) and not operator_only_errors({"operator_only": False}) and not operator_only_errors({})
