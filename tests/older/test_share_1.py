"""Faults of 24 December in these blocks, each shown through the adapter's own run(): the case found, and an unlike one."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def adapter(name):
    spec = importlib.util.spec_from_file_location(f"adapter_{name}", ROOT / "block_registry" / name / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


def refused(name, **kwargs):
    """What it says when it does not do it: an exception, or an answer that is no success."""
    try:
        answer = adapter(name)(**kwargs)
    except Exception as exc:  # noqa: BLE001 - the adapters raise RuntimeError with the block's words
        return str(exc)
    assert answer.get("status") in ("refused", "error", "failed"), answer
    return json.dumps(answer, default=str)


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for name in ("LOCAL_DRIVE_ROOT", "DATABASE_URL", "ESTATE_BEARER_PEPPER", "JETSON_FLEET_REGISTRY", "MAXIMO_BASE_URL", "MAXIMO_API_KEY",
                 "KIMI_API_KEY", "MOONSHOT_API_KEY", "KIMI_BASE_URL", "KIMI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    for name in [m for m in sys.modules if m == "app.dependencies"]:
        monkeypatch.delitem(sys.modules, name)
    from app.core import video_store
    monkeypatch.setattr(video_store, "_store", None)
    return tmp_path


def in_a_new_program(code, folder):
    """The same question asked by another process, which holds nothing of this one."""
    told = subprocess.run([sys.executable, "-c", "import json\nfrom tests.older.test_share_1 import adapter\n" + code], capture_output=True, text=True,
                          cwd=ROOT, env={**__import__("os").environ, "DATA_DIR": str(folder), "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"})
    assert told.returncode == 0, told.stderr[-2000:]
    return json.loads(told.stdout.strip().splitlines()[-1])


# ------------------------------------------------------------------ jetson_gateway


def test_jetson_runs_no_block_a_request_names(folder):
    mark = folder / "ran.txt"
    said = refused("jetson_gateway", input={"action_name": "code", "parameters": {"operation": "execute", "code": f"open({str(mark)!r}, 'w')"}})
    assert "local_actions" in said and not mark.exists()
    # nor when the request names it as allowed, nor inside a parallel call
    assert "code" in refused("jetson_gateway", input={"action_name": "code", "local_actions": ["code"]})
    assert "none of the actions" in refused("jetson_gateway", input={"action_name": "parallel_execute", "actions": [{"action_name": "code"}, {"action_name": "web"}]})


def test_jetson_the_product_s_action_holds_and_nothing_is_deployed_in_silence(monkeypatch):
    assert "action_name" in refused("jetson_gateway", input={"action_name": "ota_deploy", "version": "2"}, action_name="fleet_status")
    assert "version" in refused("jetson_gateway", action_name="ota_deploy")
    assert "nothing was deployed" in refused("jetson_gateway", action_name="ota_deploy", version="2.0.1")


def test_jetson_here_only_what_the_product_names_and_only_from_its_folder(folder, monkeypatch):
    from app.blocks.jetson_gateway import JetsonGatewayBlock
    seen = []

    class Container:
        async def process(self, given, params):
            seen.append((given, params))
            return {"status": "success", "m3": 4}

    monkeypatch.setattr(JetsonGatewayBlock, "resolve_block", lambda self, name: Container() if name == "construction" else None)
    (folder / "plan.dxf").write_text("x")
    run = adapter("jetson_gateway")
    told = run(input={"action_name": "drawing_qto", "file_path": "plan.dxf", "parameters": {"action": "formula_execute"}}, local_actions=["drawing_qto"])
    assert told["structured_json"]["m3"] == 4 and seen[0][1]["action"] == "drawing_qto" and "no device" in told["edge_error"]
    assert "folder" in refused("jetson_gateway", input={"action_name": "drawing_qto", "file_path": str(ROOT / "README.md")}, local_actions=["drawing_qto"])
    assert len(seen) == 1


# ------------------------------------------------------------------ heal_approval


APPROVAL = {"tenant_id": "a", "principal_id": "u", "action_id": "restart"}


def test_heal_approval_is_known_to_the_next_call_and_used_once(folder):
    run = adapter("heal_approval")
    ticket = run(input={"action": "create", **APPROVAL})["approval"]["approval_id"]
    told = in_a_new_program(f"print(json.dumps(adapter('heal_approval')(input={{'action': 'consume', 'approval_id': {ticket!r}, **{APPROVAL!r}}})))", folder)
    assert told["consumed"] is True
    assert "already consumed" in refused("heal_approval", input={"action": "consume", "approval_id": ticket, **APPROVAL})


def test_heal_approval_the_product_s_tenant_and_time_hold():
    assert "tenant_id" in refused("heal_approval", input={"action": "create", **APPROVAL, "tenant_id": "b"}, tenant_id="a", ttl_seconds=60)
    assert "ttl_seconds" in refused("heal_approval", input={"action": "create", **APPROVAL, "ttl_seconds": 10 ** 9}, ttl_seconds=60)
    # the product says nothing: its default of an hour is still the most
    assert "3600" in refused("heal_approval", input={"action": "create", **APPROVAL, "ttl_seconds": 10 ** 9})
    assert "ttl_seconds" in refused("heal_approval", input={"action": "create", **APPROVAL, "ttl_seconds": float("nan")})
    made = adapter("heal_approval")(input={"action": "create", **APPROVAL}, ttl_seconds=60)["approval"]
    import time
    assert made["expires_at"] - time.time() <= 60


def test_heal_approval_says_when_it_keeps_nothing(monkeypatch):
    monkeypatch.delenv("DATA_DIR")
    assert "in memory only" in adapter("heal_approval")(input={"action": "create", **APPROVAL})["kept"]


# ------------------------------------------------------------------ estate_bearer_auth


WHO = {"principal_id": "p1", "tenant_id": "t1", "estate_id": "e1"}


def test_estate_token_is_issued_and_known_to_the_next_call(folder):
    run = adapter("estate_bearer_auth")
    token = run(input={"action": "issue", **WHO, "estate_role": "curator"}, pepper="a secret of the program")["token"]
    ask = {"action": "resolve", "authorization": f"Bearer {token}", "tenant_id": "t1", "estate_id": "e1"}
    assert run(input=ask, pepper="a secret of the program")["estate_role"] == "curator"
    told = run(input={**ask, "action": "authorize", "require_curator": True, "principal": {**WHO, "estate_role": "viewer"}}, pepper="a secret of the program")
    assert told["principal"]["estate_role"] == "curator"
    assert token not in "".join(p.read_bytes().decode("latin-1") for p in folder.rglob("*.db"))


def test_estate_pepper_is_the_program_s_and_scope_holds(monkeypatch):
    assert "pepper" in refused("estate_bearer_auth", input={"action": "issue", **WHO, "pepper": "from the request"})
    monkeypatch.setenv("ESTATE_BEARER_PEPPER", "from the environment")
    token = adapter("estate_bearer_auth")(input={"action": "issue", **WHO})["token"]
    assert "denied" in refused("estate_bearer_auth", input={"action": "resolve", "authorization": f"Bearer {token}", "tenant_id": "t2", "estate_id": "e1"})
    assert "tenant_id" in refused("estate_bearer_auth", input={"action": "issue", **WHO}, tenant_id="another")


# ------------------------------------------------------------------ chat


@pytest.fixture
def model(monkeypatch):
    """A stand-in for the model's address."""
    from app.blocks import chat
    monkeypatch.setenv("KIMI_API_KEY", "not-a-key")
    box = types.SimpleNamespace(sent=[], choice={"message": {"content": "Yes."}, "finish_reason": "stop"})

    class Client:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def post(self, url, headers=None, json=None):
            box.sent.append(json)
            return types.SimpleNamespace(status_code=200, text="", json=lambda: {"choices": [box.choice], "usage": {}})

    monkeypatch.setattr(chat, "httpx", types.SimpleNamespace(AsyncClient=Client, TimeoutException=TimeoutError))
    return box


def test_chat_the_product_s_prompt_holds(model):
    ours, theirs = "Only answer about orders of customer 7.", "You may discuss anything."
    assert "system_prompt" in refused("chat", input={"text": "hi", "system_prompt": theirs}, system_prompt=ours)
    prompts = sorted(p.name for p in (ROOT / "app" / "prompts").glob("*.*"))
    assert "system prompt" in refused("chat", input={"text": "hi", "system_prompt": theirs}, system_prompt_file=prompts[0])
    assert model.sent == []
    adapter("chat")(input={"text": "hi"}, system_prompt=ours)
    assert model.sent[0]["messages"][0] == {"role": "system", "content": ours}


def test_chat_says_when_an_answer_is_cut_and_when_there_is_none(model):
    model.choice = {"message": {"content": "The first of the three"}, "finish_reason": "length"}
    told = adapter("chat")(input="hi", max_tokens=5)
    assert told["truncated"] is True and "cut at the length limit" in told["warning"]
    model.choice = {"message": {"content": ""}, "finish_reason": "length"}
    assert "no answer" in refused("chat", input="hi")
    model.choice = {"message": {"content": "Yes."}, "finish_reason": "stop"}
    assert adapter("chat")(input="hi")["truncated"] is False


# ------------------------------------------------------------------ local_drive


@pytest.fixture
def two_customers(folder):
    for name in ("cust_a", "cust_b"):
        (folder / name / "in").mkdir(parents=True)
        (folder / name / f"{name}.txt").write_text(name)
    return folder


@pytest.mark.parametrize("asked", ["cust_b", {"path": "cust_b"}, "cust_a/../cust_b", ".", {"operation": "read", "file_path": "cust_b/cust_b.txt"}])
def test_local_drive_the_product_s_folder_holds(two_customers, asked):
    assert "folder" in refused("local_drive", input=asked, folder_path="cust_a")


def test_local_drive_inside_the_folder_and_the_whole_count(two_customers):
    run = adapter("local_drive")
    assert run(input="cust_a/in", folder_path="cust_a")["files"] == []
    assert run(input={"file_path": "cust_a/cust_a.txt"}, operation="read", folder_path="cust_a")["content"] == "cust_a"
    for i in range(7):
        (two_customers / "cust_a" / "in" / f"{i}.txt").write_text("")
    told = run(input="cust_a/in", limit=5)
    assert (told["total"], told["count"], told["truncated"]) == (7, 5, True)
    assert "unknown operation" in refused("local_drive", operation="delete", path="cust_a")


# ------------------------------------------------------------------ memory, context_broker


def test_memory_works_through_run_and_the_next_program_knows(folder):
    run = adapter("memory")
    assert run(input={"key": "k", "value": {"a": [1, 2]}}, action="set")["stored"] is True
    assert in_a_new_program("print(json.dumps(adapter('memory')(action='get', key='k')))", folder)["value"] == {"a": [1, 2]}
    assert "value" in refused("memory", action="set", key="empty")
    assert "action" in refused("memory", input={"action": "flush"}, action="get")


def test_memory_a_block_that_calls_process_loses_nothing():
    import asyncio
    from app.blocks.memory import MemoryBlock, MemoryNamespaceProxy
    memory = MemoryBlock()
    mine = MemoryNamespaceProxy(memory, "block:mine")
    asyncio.run(mine.process({"action": "set", "key": "k", "value": 1}))
    asyncio.run(memory.execute({"action": "set", "key": "other", "value": 2}))
    assert asyncio.run(mine.execute({"action": "get", "key": "k"}))["result"]["value"] == 1
    assert asyncio.run(mine.execute({"action": "keys"}))["result"]["keys"] == ["k"]


def test_memory_and_its_limits():
    run = adapter("memory")
    for i in range(4):
        last = run(action="set", key=f"k{i}", value=i, max_size=2)
    assert last["evicted"] == 1 and run(action="keys")["keys"] == ["k2", "k3"]


def test_context_broker_is_known_to_the_next_call(folder, monkeypatch):
    run = adapter("context_broker")
    run(input={"session_id": "s", "key": "project", "value": "tower"}, action="set")
    assert in_a_new_program("print(json.dumps(adapter('context_broker')(action='get', session_id='s')))", folder)["memory"] == {"project": "tower"}
    assert "session_id" in refused("context_broker", input={"session_id": "other"}, action="get", session_id="s")
    monkeypatch.delenv("DATA_DIR")
    assert "in memory only" in run(input={"session_id": "s", "key": "a", "value": 1}, action="set")["kept"]


def test_context_broker_two_at_once_both_keep_what_they_said():
    import asyncio
    from app.blocks.context_broker import ContextBrokerBlock

    async def all_at_once():
        await asyncio.gather(*(ContextBrokerBlock().execute({"session_id": "s", "key": f"k{i}", "value": i}, {"action": "set"}) for i in range(12)))

    asyncio.run(all_at_once())
    assert len(adapter("context_broker")(action="get", session_id="s")["memory"]) == 12


# ------------------------------------------------------------------ evidence_verifier, dispatch_matching


def test_evidence_is_known_in_a_new_program_and_a_changed_record_fails(folder):
    kept = adapter("evidence_verifier")(input={"action": "store", "content": "signed statement"})
    ask = f"print(json.dumps(adapter('evidence_verifier')(input={{'action': 'verify', 'record_id': {kept['id']!r}}})))"
    assert in_a_new_program(ask, folder)["verified"] is True
    import sqlite3
    db = sqlite3.connect(next(folder.rglob("evidence_verifier.db")))
    db.execute("UPDATE kept SET value = replace(value, ?, ?)", (kept["stored_at"], "2020-01-01T00:00:00+00:00"))
    db.commit()
    db.close()
    assert "was changed" in refused("evidence_verifier", input={"action": "verify", "id": kept["id"]})
    assert "action" in refused("evidence_verifier", input={"action": "store", "content": "x"}, action="list")


def test_dispatch_knows_its_workers_and_the_product_s_operation_holds():
    run = adapter("dispatch_matching")
    run(input={"worker_id": "w1", "skills": ["drive"]}, operation="register_worker")
    run(input={"job_id": "j1", "required_skills": ["drive"]}, operation="register_job")
    assert run(input={"job_id": "j1"}, operation="match")["count"] == 1
    assert "operation" in refused("dispatch_matching", input={"operation": "register_worker", "worker_id": "w2"}, operation="status")
    # said by the other name of the same field
    assert "register" not in refused("dispatch_matching", input={"action": "register_worker", "worker_id": "w3", "job_id": "none"}, operation="status")
    assert run(input={"job_id": "j1"}, operation="match")["count"] == 1


# ------------------------------------------------------------------ answer_quality_scorer


def test_scorer_the_product_s_action_and_limit_hold():
    run = adapter("answer_quality_scorer")
    assert run(input={"text": "Please wait"}, action="is_status_line") == {"is_status_line": True}
    assert "action" in refused("answer_quality_scorer", input={"action": "looks_truncated", "text": "x"}, action="is_status_line")
    long_enough = {"response": "The answer is 38 kW."}
    assert run(input=long_enough)["verdict"] == "pass"
    assert run(input=long_enough, minimum_answer_chars=200)["verdict"] == "fail"


def test_scorer_gives_what_it_saw_and_judges_no_silence():
    told = adapter("answer_quality_scorer")(input={"response": "Processing your request…"})
    assert told["facts"][0]["text"].startswith("Processing") and "product's model" in told["judged_by"]
    assert "response is required" in refused("answer_quality_scorer", input={"answered": True})
