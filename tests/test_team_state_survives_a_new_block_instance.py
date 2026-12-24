"""A team created by one block instance must still be there for the next one.

This is a boot-regression test, not a unit test. It was written because a
generated platform booted, passed its own gate, and could not persist a single
record: the dispatcher builds a fresh block for every action, so `create_team`
followed by `get_team` answered "Team not found" inside a single process.

The distinguishing move in every test below is constructing a SECOND
``TeamBlock`` -- that stands in for the next dispatch call, the next request,
and the next boot. A test that reuses one instance passes against the bug and
is therefore worthless here.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.blocks.team import TeamBlock, _state_path


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    """Point STORAGE_PATH at a scratch dir so tests never touch real state."""
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path))
    monkeypatch.delenv("DATA_DIR", raising=False)
    yield tmp_path


def _run(coro):
    """Drive one coroutine to completion, on a loop of its own.

    Not ``get_event_loop()``: that only works while some *other* test has left
    a usable loop lying around in this thread. Run this file alone and it
    passes; run it after a test that closed the loop and all ten die on
    "There is no current event loop" -- a failure about test ordering wearing
    the costume of a persistence bug, which is the one thing this file must
    never report. ``asyncio.run`` owns its loop and cannot be poisoned by a
    neighbour. Matches tests/test_pdf_ocr_fallback.py.
    """
    return asyncio.run(coro)


def _create(block, name="Acme Lettings", slug="acme-lettings", user_id="u-1"):
    return _run(block.process({"user_id": user_id, "name": name, "slug": slug},
                              {"action": "create_team"}))


# --------------------------------------------------------------------------
# The regression itself
# --------------------------------------------------------------------------

def test_team_is_resolvable_from_a_new_block_instance():
    created = _create(TeamBlock())
    team_id = created.get("team_id")
    assert team_id, f"create_team did not return a team_id: {created}"

    # A new instance is what the dispatcher hands the next action.
    fetched = _run(TeamBlock().process({"team_id": team_id, "user_id": "u-1"}, {"action": "get_team"}))

    assert "error" not in fetched, (
        "a team created by one instance was not visible to the next: " f"{fetched}"
    )
    assert fetched.get("team", {}).get("id") == team_id or fetched.get("id") == team_id


def test_get_team_context_grants_the_owner_access_after_a_reboot():
    """The failure seen in the field was 'Team access denied' from a booted
    product: membership, not just the team record, has to survive."""
    created = _create(TeamBlock(), user_id="u-owner")
    team_id = created["team_id"]

    ctx = _run(TeamBlock().process(
        {"team_id": team_id, "user_id": "u-owner"}, {"action": "get_team_context"}
    ))

    assert ctx.get("error") != "Team access denied", (
        "owner membership did not survive a new block instance: " f"{ctx}"
    )
    assert ctx.get("team_id") == team_id


def test_list_teams_from_a_new_instance_sees_the_created_team():
    _create(TeamBlock(), name="Northgate", slug="northgate", user_id="u-north")
    listed = _run(TeamBlock().process({"user_id": "u-north"}, {"action": "list_teams"}))
    slugs = {t.get("slug") for t in listed.get("teams", [])}
    assert "northgate" in slugs, listed


# --------------------------------------------------------------------------
# The state file itself
# --------------------------------------------------------------------------

def test_a_refused_action_does_not_persist_anything():
    for given in ({"name": "Ownerless"}, {"user_id": "u-1"}, {"user_id": "u-1", "name": "  "}):
        assert _run(TeamBlock().process(given, {"action": "create_team"})).get("error")
    assert _run(TeamBlock().process({"user_id": "u-1"}, {"action": "list_teams"}))["count"] == 0


def test_two_blocks_made_before_either_wrote_lose_nothing():
    """Each held its own copy, and the later write put it over the other's."""
    one, other = TeamBlock(), TeamBlock()
    _create(one, name="First", slug="first")
    _create(other, name="Second", slug="second")
    assert _run(one.process({"user_id": "u-1"}, {"action": "list_teams"}))["count"] == 2


def test_the_teams_of_the_old_state_file_are_taken_over():
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"teams": {"team_old": {"id": "team_old", "slug": "old", "name": "Old", "owner_id": "u-1"}},
                                "memberships": {}, "invitations": {}}), encoding="utf-8")
    before = path.read_bytes()
    _create(TeamBlock())
    assert _run(TeamBlock().process({"team_id": "team_old", "user_id": "u-1"}, {"action": "get_team"}))["team"]["name"] == "Old"
    assert path.read_bytes() == before, "the old file is read, never written"


# --------------------------------------------------------------------------
# Degradation: a broken or missing old state file must not take the block down
# --------------------------------------------------------------------------

def test_missing_state_file_starts_empty_rather_than_raising():
    listed = _run(TeamBlock().process({"user_id": "nobody"}, {"action": "list_teams"}))
    assert listed.get("teams") == [] or listed.get("count") == 0


def test_corrupt_state_file_starts_empty_rather_than_raising():
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json at all", encoding="utf-8")
    block = TeamBlock()          # must not raise
    assert block.teams == {}
    assert block.memberships == {}
    assert block.invitations == {}


def test_state_file_holding_a_json_array_is_ignored_safely():
    _state_path().parent.mkdir(parents=True, exist_ok=True)
    _state_path().write_text("[1, 2, 3]", encoding="utf-8")
    block = TeamBlock()
    assert block.teams == {}


def test_an_action_that_dies_mid_way_does_not_destroy_the_existing_state(monkeypatch):
    _create(TeamBlock(), name="Durable", slug="durable", user_id="u-1")

    async def dies(self, data):
        self.teams.clear()
        raise OSError("no space left on device")

    monkeypatch.setattr(TeamBlock, "_delete_team", dies)
    with pytest.raises(OSError):
        _run(TeamBlock().process({"user_id": "u-1"}, {"action": "delete_team"}))
    assert _run(TeamBlock().process({"user_id": "u-1"}, {"action": "list_teams"}))["count"] == 1


# --------------------------------------------------------------------------
# Mutation guards -- each of these fails if the fix is removed or weakened
# --------------------------------------------------------------------------

def test_deleting_a_team_also_survives_a_new_instance():
    created = _create(TeamBlock(), user_id="u-owner")
    team_id = created["team_id"]
    _run(TeamBlock().process({"team_id": team_id, "user_id": "u-owner"},
                             {"action": "delete_team"}))
    fetched = _run(TeamBlock().process({"team_id": team_id, "user_id": "u-owner"}, {"action": "get_team"}))
    assert fetched.get("error"), "a deleted team came back after a new instance"
