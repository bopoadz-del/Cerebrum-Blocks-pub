"""Estate bearer-auth tests — bad-input guards + issue/resolve round-trip."""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("ENV", "test")

from app.blocks.estate_bearer_auth import EstateBearerAuthBlock


def _b():
    return EstateBearerAuthBlock(hal_block=None, config={"pepper": "test-pepper-value"})


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Bad input: a bare value previously crashed (`'int' object has no attribute
# 'get'`) because `data = input_data or {}` let a non-dict through to .get().
# ---------------------------------------------------------------------------

def test_refuses_bare_number():
    assert _run(_b().process(12345))["status"] == "error"


def test_refuses_bare_string():
    assert _run(_b().process("not-a-payload"))["status"] == "error"


def test_refuses_list_input():
    assert _run(_b().process([1, 2, 3]))["status"] == "error"


def test_issue_then_resolve_round_trip():
    b = _b()
    issued = _run(b.process({
        "action": "issue",
        "principal_id": "p1", "tenant_id": "t1", "estate_id": "e1",
        "role": "viewer", "estate_role": "curator",
    }))
    assert issued["status"] == "ok"
    token = issued["token"]
    resolved = _run(b.process({
        "action": "resolve",
        "authorization": "Bearer " + token,
        "tenant_id": "t1", "estate_id": "e1",
    }))
    assert resolved["status"] == "ok"
    assert resolved["principal_id"] == "p1"
    assert resolved["estate_role"] == "curator"


def test_resolve_rejects_garbage_token():
    b = _b()
    r = _run(b.process({
        "action": "resolve",
        "authorization": "Bearer deadbeef",
        "tenant_id": "t1", "estate_id": "e1",
    }))
    assert r["status"] == "error"
    assert r.get("code") == 401
