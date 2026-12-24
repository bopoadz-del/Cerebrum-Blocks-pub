"""The two causes of most faults of 24 December, settled once in the shared base."""
from __future__ import annotations

import asyncio
import subprocess
import sys
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.core.kept import CannotKeep, pack, unpack
from app.core.universal_base import UniversalBlock

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Job:
    name: str
    due: datetime
    cost: Decimal = Decimal("0")
    tries: list = field(default_factory=list)


class Jobs(UniversalBlock):
    name = "test_jobs"
    keeps = ("_jobs", "_count")
    one_call = True

    def __init__(self, hal_block=None, config=None):
        super().__init__(hal_block, config)
        self._jobs, self._count = {}, 0

    async def process(self, input_data, params=None):
        action = (params or {}).get("action")
        if action == "add":
            self._count += 1
            self._jobs[self._count] = Job(input_data["name"], datetime(2026, 1, 1, tzinfo=timezone.utc), Decimal("1.10"), [("a", 1)])
            if input_data["name"] == "breaks":
                raise RuntimeError("in the middle")
            await asyncio.sleep(0)
        return {"status": "success", "names": [j.name for j in self._jobs.values()], "count": self._count, "saw": dict(input_data or {})}


def say(block, inside=None, **beside):
    return asyncio.run(block.execute(inside, beside))


def test_the_next_call_and_the_next_program_know_what_was_saved(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert say(Jobs(), {"name": "one"}, action="add")["status"] == "success"
    assert say(Jobs(), {"name": "two"}, action="add")["result"]["names"] == ["one", "two"]
    fresh = Jobs()
    assert say(fresh, {}, action="list")["result"]["names"] == ["one", "two"] and "kept" not in say(fresh, {}, action="list")["result"]
    assert fresh._jobs[1] == Job("one", datetime(2026, 1, 1, tzinfo=timezone.utc), Decimal("1.10"), [("a", 1)])
    code = "import sys; sys.path.insert(0, sys.argv[1]); from tests.test_shared_base_keeps_and_agrees import Jobs, say; print(say(Jobs(), {}, action='list')['result']['count'])"
    out = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, cwd=ROOT)
    assert out.stdout.strip() == "2", out.stderr


def test_a_call_that_breaks_saves_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    block = Jobs()
    assert say(block, {"name": "breaks"}, action="add")["status"] == "error"
    assert say(block, {"name": "good"}, action="add")["result"] == {"status": "success", "names": ["good"], "count": 1, "saw": {"name": "good", "action": "add"}}


def test_many_callers_at_once_lose_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    async def all_at_once():
        return await asyncio.gather(*(Jobs().execute({"name": f"n{i}"}, {"action": "add"}) for i in range(25)))

    assert all(a["status"] == "success" for a in asyncio.run(all_at_once()))
    assert say(Jobs(), {}, action="list")["result"]["count"] == 25


@pytest.mark.parametrize("inside", [{}, {"name": "x"}])
def test_in_memory_it_says_so(monkeypatch, inside):
    monkeypatch.delenv("DATA_DIR", raising=False)
    assert "in memory only" in say(Jobs(), inside, action="list")["result"]["kept"]


@pytest.mark.parametrize("inside,beside", [({"limit": 1000}, {"limit": 10}), ({"action": "add", "name": "x"}, {"action": "list"}), ({"rate": 0}, {"rate": 10})])
def test_a_request_does_not_change_what_the_program_said(inside, beside):
    answer = say(Jobs(), inside, **beside)
    assert answer["status"] == "error" and next(iter(beside)) in answer["result"]["error"]


def test_what_stands_beside_the_input_is_not_dropped():
    assert say(Jobs(), {"name": "x"}, action="list", limit=3)["result"]["saw"] == {"name": "x", "action": "list", "limit": 3}


@pytest.mark.parametrize("value", [
    {1: "a", ("x", 2): {"b"}}, defaultdict(list, {"k": [1]}), deque([1, 2], maxlen=3), b"\x00\xff", frozenset({"q"}), Decimal("0.10"), [None, True, 1.5, {"\u0000kept": "no"}],
])
def test_what_goes_in_comes_out(value):
    out = unpack(pack(value))
    assert out == value and type(out) is type(value)


@pytest.mark.parametrize("value", [object(), lambda: 1, {"f": open}])
def test_what_is_no_plain_value_is_refused_not_dropped(value):
    with pytest.raises(CannotKeep):
        pack(value)


class OwnWords(Jobs):
    """Many blocks answer through an ``execute`` of their own and never pass the base's."""

    name = "test_own_words"

    async def execute(self, input_data, params=None):
        return await self.process(input_data, params or {})

    async def process(self, input_data, params=None):
        return {**await super().process(input_data, params), "own": True}


@pytest.mark.parametrize("name", ["one", "two"])
def test_a_block_with_its_own_execute_does_not_go_past_it(tmp_path, monkeypatch, name):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert say(OwnWords(), {"name": name}, action="add")["own"] is True
    assert say(OwnWords(), {}, action="list")["names"] == [name]
    refused = say(OwnWords(), {"action": "add", "name": "x"}, action="list")
    assert refused["status"] == "error" and "action" in refused["error"]
    assert say(OwnWords(), {}, action="list")["count"] == 1


def test_a_block_that_calls_another_keeps_both(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    class Outer(Jobs):
        name = "test_outer"

        async def process(self, input_data, params=None):
            inner = await Jobs().execute({"name": "inner"}, {"action": "add"})
            assert inner["status"] == "success"
            return await super().process(input_data, params)

    say(Outer(), {"name": "outer"}, action="add")
    assert say(Outer(), {"name": "again"}, action="add")["result"]["names"] == ["outer", "again"]
    assert say(Jobs(), {}, action="list")["result"]["names"] == ["inner", "inner"]


@pytest.mark.parametrize("threads,calls", [(8, 80), (3, 30)])
def test_callers_in_many_threads_lose_nothing(tmp_path, monkeypatch, threads, calls):
    """In one thread every caller waits its turn; in several, a look at the lock held up another's COMMIT."""
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with ThreadPoolExecutor(threads) as pool:
        answers = list(pool.map(lambda i: say(Jobs(), {"name": f"n{i}"}, action="add"), range(calls)))
    assert [a["result"] for a in answers if a["status"] != "success"] == []
    assert say(Jobs(), {}, action="list")["result"]["count"] == calls


@pytest.mark.parametrize("name", ["api_key", "client_secret", "access_token"])
def test_an_answer_does_not_repeat_a_secret(name):
    assert "s3cret-value" not in str(say(Jobs(), {}, action="list", **{name: "s3cret-value"})["metadata"])


@pytest.mark.parametrize("inside,beside,name", [
    ({"figures": {"quantity": 10}}, {"figures": {"rate": 100}}, None),
    ({"figures": {"quantity": 10, "rate": 1}}, {"figures": {"rate": 100}}, "figures.rate"),
    ({"limits": {"high": {"max": 9}}}, {"limits": {"high": {"max": 4}}}, "limits.high.max"),
])
def test_in_a_group_each_field_is_looked_at_by_itself(inside, beside, name):
    answer = say(Jobs(), inside, action="list", **beside)
    if name is None:
        assert "code" not in answer["result"]
        assert answer["result"]["saw"]["figures"] == {"quantity": 10, "rate": 100}
    else:
        assert answer["status"] == "error" and name in answer["result"]["error"]
