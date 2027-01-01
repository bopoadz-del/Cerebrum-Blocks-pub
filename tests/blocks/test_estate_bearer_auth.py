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


# ---------------------------------------------------------------------------
# No token, no principal: what a request says it is proves nothing.
# ---------------------------------------------------------------------------

import pytest  # noqa: E402

WORLDS = [("t-north", "e-hall", "ana"), ("t-south", "e-yard", "bo")]


@pytest.mark.parametrize("tenant, estate, who", WORLDS)
@pytest.mark.parametrize("role", ["admin", "curator"])
def test_a_role_said_without_a_token_is_refused(tenant, estate, who, role):
    b = _b()
    _run(b.process({"action": "issue", "principal_id": who, "tenant_id": tenant, "estate_id": estate, "role": role, "estate_role": role}))
    said = {"principal_id": who, "tenant_id": tenant, "estate_id": estate, "role": role, "estate_role": role}
    for where in ({"principal": said}, {"principal": said, "authorization": ""}):
        out = _run(b.process({"action": "authorize", "tenant_id": tenant, "estate_id": estate, "require_curator": True, **where}))
        assert out["status"] == "error" and out["code"] == 401 and "principal" not in out, out


@pytest.mark.parametrize("tenant, estate, who", WORLDS)
def test_the_token_still_says_who_it_is(tenant, estate, who):
    b = _b()
    issued = _run(b.process({"action": "issue", "principal_id": who, "tenant_id": tenant, "estate_id": estate, "estate_role": "curator"}))
    token = issued.get("token") or issued.get("access_token")
    out = _run(b.process({"action": "authorize", "authorization": f"Bearer {token}", "tenant_id": tenant, "estate_id": estate,
                          "require_curator": True, "principal": {"principal_id": "someone-else", "role": "admin"}}))
    assert out["status"] == "ok" and out["principal"]["principal_id"] == who, out
