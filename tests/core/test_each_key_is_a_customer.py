"""Two API keys from the environment are two customers. Before, neither had an id and both were ``apikey:anonymous``: one
read the audit record of the other, and what it had put in memory."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import app.dependencies as server
from app.core.auth import APIKeyAuth, HTTPAuthorizationCredentials, key_id
from app.core.trust_scope import server_scope
from app.main import app

KEYS = ("yard-key-0001", "road-key-0002")


def _known(key):
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=key)


@pytest.fixture
def ask(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    for name, key in zip(("YARD", "ROAD"), KEYS):
        monkeypatch.setenv(f"CEREBRUM_API_KEY_{name}", key)
    monkeypatch.setattr(server, "block_instances", server._Instances())
    server.auth_manager.reload()
    client = TestClient(app)

    def post(key, block, given):
        answer = client.post("/execute", json={"block": block, "input": given}, headers={"Authorization": f"Bearer {key}"})
        assert answer.status_code == 200, answer.text[:300]
        return answer.json()["result"]

    yield post
    monkeypatch.undo()
    server.auth_manager.reload()


def test_one_key_does_not_read_the_audit_record_of_another(ask):
    ask(KEYS[0], "audit", {"action": "log", "event": "opened the safe"})
    assert ask(KEYS[1], "audit", {"action": "query"})["count"] == 0
    mine = ask(KEYS[0], "audit", {"action": "query"})
    assert mine["count"] == 1 and "opened the safe" in json.dumps(mine) and KEYS[0] not in json.dumps(mine)


def test_one_key_does_not_read_what_another_put_in_memory(ask):
    ask(KEYS[0], "memory", {"action": "set", "key": "plan", "value": "north gate"})
    assert "north gate" in json.dumps(ask(KEYS[0], "memory", {"action": "get", "key": "plan"}))
    assert "north gate" not in json.dumps(ask(KEYS[1], "memory", {"action": "get", "key": "plan"}))


def test_a_key_is_the_same_customer_after_a_new_start_and_its_id_shows_nothing_of_it(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "one"))
    monkeypatch.setenv("CEREBRUM_API_KEY_YARD", KEYS[0])
    monkeypatch.setenv("CEREBRUM_MASTER_KEY", "1234")
    first = {key: APIKeyAuth().validate_key(_known(key))["id"] for key in (KEYS[0], "1234", "cb_dev_key")}
    key_id.cache_clear()
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "two"))
    assert first == {key: APIKeyAuth().validate_key(_known(key))["id"] for key in first} and len(set(first.values())) == 3
    for key, found in first.items():
        assert len(found) == 24 and key not in found and server_scope({"id": found})["tenant_id"] == f"apikey:{found}"
