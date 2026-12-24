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


# ------------------------------------------------------------------ boq_processor


def sheet(folder, name, **sheets):
    from openpyxl import Workbook
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        ws = book.create_sheet(title)
        for row in rows:
            ws.append(row)
    book.save(folder / name)
    return str(folder / name)


HEAD = ["Item", "Description", "Qty", "Unit", "Rate (AED)", "Amount (AED)"]


def test_boq_keeps_the_currency_the_unit_and_every_row(folder):
    told = adapter("boq_processor")(input=sheet(folder, "a.xlsx", Bill=[
        HEAD, [1, "Excavate", 100, "m3", 450, 45000], [2, "Blinding", "100 m3", None, 300, "AED 30,000"], [None, "Total", None, None, None, 75000]]))
    assert (told["total_cost"], told["currency"], told["item_count"], told["status"]) == (75000.0, "AED", 2, "success")
    assert told["line_items"][1]["unit"] == "m3" and told["amounts_only"][0]["amount"] == 75000


def test_boq_another_sheet_a_cut_file_and_a_cell_it_cannot_read_are_named(folder):
    run = adapter("boq_processor")
    row = [1, "Excavate", 1, "m3", 10, 10]
    told = run(input={"file_path": sheet(folder, "two.xlsx", Cover=[["A tower"]], One=[HEAD, row], Two=[HEAD, row, row])})
    assert told["status"] == "partial" and told["sheet"] == "One" and told["sheets_not_read"] == ["Two"]
    assert run(input={"file_path": str(folder / "two.xlsx"), "sheet_name": "Two"})["item_count"] == 2
    (folder / "cut.csv").write_text("Description,Qty,Unit,Rate,Amount\nWall,2,m2,5,10\nRoof,3,m", encoding="utf-8")
    assert "cut there" in " ".join(run(file_path=str(folder / "cut.csv"))["warnings"])
    (folder / "quote.csv").write_text('Description,Qty,Unit,Rate,Amount\nWall,2,m2,5,10\n"Roof and', encoding="utf-8")
    assert run(file_path=str(folder / "quote.csv"))["complete"] is False
    (folder / "words.csv").write_text("Description,Qty,Unit,Rate,Amount\nWall,2,m2,5,10\nRoof,3,m2,see note 4 and 7,\n", encoding="utf-8")
    told = run(file_path=str(folder / "words.csv"))
    assert told["status"] == "partial" and told["rows_not_read"][0]["row"] == 3 and told["total_cost"] == 10


def test_boq_two_currencies_a_multiplier_and_no_currency(folder):
    run = adapter("boq_processor")
    told = run(input=sheet(folder, "mix.xlsx", B=[["Description", "Qty", "Rate", "Amount"], ["Pump", 1, "USD 100", "USD 100"], ["Pipe", 1, "EUR 100", "€100"]]))
    assert told["total_cost"] is None and told["totals_by_currency"] == {"USD": 100.0, "EUR": 100.0}
    told = run(input=sheet(folder, "k.xlsx", B=[["Description", "Qty", "Rate (SAR)", "Amount (SAR '000)"], ["Pump", 1, 5000, 5]]))
    assert (told["total_cost"], told["currency"]) == (5000.0, "SAR")
    bare = sheet(folder, "bare.xlsx", B=[["Description", "Qty", "Rate", "Amount"], ["Pump", 2, 50, 100]])
    assert run(input=bare)["currency"] is None and run(input=bare, currency="QAR")["currency"] == "QAR"


def test_boq_a_currency_that_stands_only_in_the_cell_s_format(folder):
    from openpyxl import load_workbook
    path = sheet(folder, "f.xlsx", B=[["Description", "Qty", "Rate", "Amount"], ["Pump", 2, 50, 100]])
    book = load_workbook(path)
    for cell in ("C2", "D2"):
        book["B"][cell].number_format = '[$AED] #,##0.00'
    book.save(path)
    assert adapter("boq_processor")(input=path)["currency"] == "AED"


def test_boq_the_product_s_file_holds(folder):
    a = sheet(folder, "a.xlsx", B=[HEAD, [1, "Ours", 1, "m", 1, 1]])
    b = sheet(folder, "b.xlsx", B=[HEAD, [1, "Theirs", 1, "m", 1, 1]])
    for asked in ({"file_path": b}, b):
        assert "file_path" in refused("boq_processor", input=asked, file_path=a)
    (folder / "ours").mkdir()
    assert "files_dir" in refused("boq_processor", input={"file_path": b}, files_dir=str(folder / "ours"))
    assert "no line items" in refused("boq_processor", input=sheet(folder, "none.xlsx", B=[["a letter"], ["and its text"]]))


# ------------------------------------------------------------------ analytics


def test_analytics_events_are_known_to_the_next_call(folder):
    run = adapter("analytics")
    for value in (1, 3):
        run(input={"metric": "orders", "value": value}, action="track_event")
    told = in_a_new_program("print(json.dumps(adapter('analytics')(action='usage_report', period='24h')))", folder)
    assert told["metrics"]["orders"]["count"] == 2 and told["metrics"]["orders"]["sum"] == 4
    assert "action" in refused("analytics", input={"action": "track_event", "metric": "x", "value": 1}, action="usage_report")


def test_analytics_an_unknown_price_is_not_zero():
    run = adapter("analytics")
    told = run(action="compare_providers", providers=["alpha", "beta"], cost_per_1k_requests={"alpha": 2.0})
    assert told["winner"] is None and told["cost_unknown_for"] == ["beta"]
    assert run(input={"providers": ["alpha", "beta"]}, action="compare_providers", cost_per_1k_requests={"alpha": 2.0, "beta": 1.0})["winner"] == "beta"
    for name in ("alpha_requests", "beta_requests"):
        run(action="track_event", metric=name, value=1)
    told = run(action="cost_analysis", period="7d", cost_per_1k_requests={"alpha": 1000})
    assert told["total_cost_usd"] is None and told["known_cost_usd"] == 1 and told["cost_unknown_for"] == ["beta"]
    assert "monitoring" in refused("analytics", action="leaderboard")


# ------------------------------------------------------------------ power_bi_connector, retail_connectors


def test_no_export_is_filled_with_made_up_figures():
    for given in ({}, {"rows": []}, {"cursor": "july"}):
        for kind in ("csv", "xlsx"):
            assert "no rows" in refused("power_bi_connector", input={"action": f"export_{kind}", **given})
            assert "no rows" in refused("retail_connectors", input={"action": "push", "connector_id": "power_bi", "operation": f"export_{kind}", "payload": given})


def test_the_product_s_rows_beside_the_input_are_exported():
    import base64
    import io
    from openpyxl import load_workbook
    rows = [{"shop": "one", "sales": 5}, {"shop": "=1+1", "sales": 7, "note": "late"}]
    for told in (adapter("power_bi_connector")(input={"action": "export_xlsx"}, rows=rows),
                 adapter("retail_connectors")(input={"action": "push", "connector_id": "power_bi", "operation": "export_xlsx"}, rows=rows)["push"]):
        ws = load_workbook(io.BytesIO(base64.b64decode(told["content_base64"]))).active
        assert [[c.value for c in r] for r in ws] == [["shop", "sales", "note"], ["one", 5, None], ["=1+1", 7, "late"]]
        assert ws["A3"].data_type == "s"
    assert "rows" in refused("power_bi_connector", input={"action": "export_csv", "rows": rows[:1]}, rows=rows)


def test_sample_records_say_that_they_are_samples():
    assert adapter("power_bi_connector")(action="pull")["fictional"] is True
    assert adapter("retail_connectors")(action="pull", connector_id="pos")["pull"]["fictional"] is True
    assert "not implemented" in refused("retail_connectors", action="push", connector_id="power_bi", operation="publish_dataset").lower()
    assert adapter("power_bi_connector")(action="test_connection")["ok"] is False


# ------------------------------------------------------------------ agriculture_v2


def test_agriculture_a_figure_keeps_its_unit_and_all_its_digits():
    found = adapter("agriculture_v2")(text="North: 120 acres. South: 120 hectares. West: 12,500 acres. Yield 180 bushels per acre, elsewhere 180 kg per ha.")["entities"]
    assert [(e["value"], e["unit"]) for e in found["acreage"]] == [("120", "acres"), ("120", "hectares"), ("12,500", "acres")]
    assert [(e["value"], e["unit"]) for e in found["yield_per_acre"]] == [("180", "bushels per acre"), ("180", "kg per ha")]


def test_agriculture_leaves_none_out_and_keeps_no_other_customer_s_rules():
    run = adapter("agriculture_v2")
    text = "Harvest. " + " ".join(f"Field {i}: {i} acres." for i in range(1, 81))
    assert len(run(input={"text": text})["entities"]["acreage"]) == 80
    rules = [{"id": "theirs", "pattern": "harvest"}]
    assert run(input={"text": text}, custom_rules=rules)["custom_rule_hits"]
    assert run(input={"text": text})["custom_rule_hits"] == []


def test_agriculture_asks_for_the_moisture_it_is_adjusted_to():
    run = adapter("agriculture_v2")
    given = {"yield_at_moisture": 100, "moisture_percent": 20}
    assert "standard_moisture_percent" in run(text="Harvest", moisture_adjusted_yield=given)["metrics"]["moisture_adjusted_yield"]["error"]
    told = run(text="Harvest", moisture_adjusted_yield={**given, "standard_moisture_percent": 14})["metrics"]["moisture_adjusted_yield"]
    assert told["value"] == 93.02


# ------------------------------------------------------------------ marker, ocr


def pdf(path, pages):
    import fitz
    book = fitz.open()
    for text in pages:
        page = book.new_page()
        if text:
            page.insert_textbox((40, 40, 560, 800), text, fontsize=8)
    book.save(path)
    return str(path)


def test_marker_says_what_is_missing_from_a_long_text(folder):
    path = pdf(folder / "long.pdf", [f"Page {i}. " + "word " * 100 for i in range(1, 21)])
    run = adapter("marker")
    told = run(input={"file_path": path}, max_chars=3000)
    assert told["truncated"] is True and told["chars_total"] > 9000 and told["pages_not_whole"][-1] == 20 and "missing" in told["warnings"][0]
    assert "Page 20." in run(input={"file_path": path})["text"] and run(input={"file_path": path})["truncated"] is False


def test_marker_reads_the_product_s_file(folder):
    a, b = pdf(folder / "a.pdf", ["ours"]), pdf(folder / "b.pdf", ["theirs"])
    for asked in ({"file_path": b}, {"path": b}, b, {"url": "http://example.com/b.pdf"}, {"text": "hello", "path": b}):
        assert "beside the input" in refused("marker", input=asked, file_path=a)
    assert "ours" in adapter("marker")(input={"text": "http://example.com/b.pdf"}, file_path=a)["text"]
    whole = (folder / "a.pdf").read_bytes()
    (folder / "cut.pdf").write_bytes(whole[:-30])
    assert "end mark" in " ".join(adapter("marker")(input=str(folder / "cut.pdf")).get("warnings", []))


@pytest.fixture
def reader(monkeypatch):
    """A stand-in for Tesseract: it tells the size of the picture it was given."""
    fake = types.ModuleType("pytesseract")
    fake.get_tesseract_version = lambda: "5"
    fake.Output = types.SimpleNamespace(DICT="dict")
    fake.image_to_string = lambda img, lang=None: "" if img.width == 1300 else f"width {img.width}"
    fake.image_to_data = lambda img, lang=None, output_type=None: {"conf": ["90"]}
    monkeypatch.setitem(sys.modules, "pytesseract", fake)


def test_ocr_reads_every_page_of_a_scan(folder, reader):
    from PIL import Image
    pages = [Image.new("L", (w, 1200), 255) for w in (1201, 1202, 1300, 1203)]
    pages[0].save(folder / "scan.tiff", save_all=True, append_images=pages[1:])
    for prepare in (True, False):
        told = adapter("ocr")(input={"file_path": str(folder / "scan.tiff")}, preprocess=prepare, deskew=False)
        assert told["pages"] == 4 and told["pages_without_text"] == [3]
        assert [w in told["text"] for w in ("1201", "1202", "1203")] == [True] * 3


def test_ocr_a_cut_picture_is_no_empty_page_and_the_product_s_file_holds(folder, reader):
    from PIL import Image
    picture = Image.effect_noise((1200, 1200), 60)
    picture.save(folder / "a.jpg", quality=90)
    (folder / "half.jpg").write_bytes((folder / "a.jpg").read_bytes()[: (folder / "a.jpg").stat().st_size // 2])
    assert "cut" in refused("ocr", input={"file_path": str(folder / "half.jpg")})
    picture.save(folder / "b.png")
    for asked in ({"path": str(folder / "b.png")}, str(folder / "b.png")):
        assert "beside the input" in refused("ocr", input=asked, file_path=str(folder / "a.jpg"))


# ------------------------------------------------------------------ regulatory_chunker


def test_chunker_leaves_no_section_out():
    law = ("This law is repealed.\nSection 1\nNo fee is due.\nSection 2\n" + "The insurer pays the claim within thirty days. " * 5
           + "\nAppendix 1\nForms\nSection 1\nUse form A ... as printed.")
    told = adapter("regulatory_chunker")(input={"text": law, "doc": "law"})
    words = " ".join(c["text"] for c in told["chunks"])
    for line in ("repealed", "No fee is due", "thirty days", "Forms", "Use form A"):
        assert line in words
    assert [c["section"] for c in told["chunks"]][1:] == ["law s.1", "law s.2", "law Appendix 1", "law Appendix 1 s.1"] and told["skipped"] == []


def test_chunker_names_the_lines_of_contents_it_sets_aside():
    told = adapter("regulatory_chunker")(text="Section 1 Scope ........ 3\nSection 2 Fees …… 7\nSection 1 Scope\nAll of it.\nSection 2 Fees\nNone.")
    assert told["count"] == 2 and len(told["skipped"]) == 2
    assert "doc" in refused("regulatory_chunker", input={"text": "x", "doc": "theirs"}, doc="ours")
    assert "tokens" in refused("regulatory_chunker", action="chunk_free_text", text="a b c", tokens=0)


# ------------------------------------------------------------------ ibm_maximo_connector


def test_maximo_fetches_through_run_with_the_program_s_key(monkeypatch):
    import httpx
    asked = []

    def get(url, headers=None, params=None, timeout=None):
        asked.append((url, headers))
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
            "member": [{"asset_id": "P-1"}], "responseInfo": {"nextPage": {"href": "page 2"}, "totalCount": 340}})

    monkeypatch.setattr(httpx, "get", get)
    run = adapter("ibm_maximo_connector")
    ours = {"maximo_base_url": "https://cmms.example.com", "maximo_api_key": "the key\n"}
    assert run(**ours)["live_configured"] is True
    told = run(input={"action": "ingest", "resource": "assets", "maximo_base_url": "https://elsewhere.example.com"}, **ours)
    assert asked == [("https://cmms.example.com/os/assets", {"apikey": "the key"})]
    assert told["mode"] == "live" and told["complete"] is False and told["total"] == 340 and told["events"][0]["payload"]["asset_id"] == "P-1"


def test_maximo_without_the_program_s_key_or_an_id_makes_nothing_up(monkeypatch):
    assert "not configured" in refused("ibm_maximo_connector", input={"action": "fetch", "resource": "assets", "maximo_base_url": "https://x.example.com", "maximo_api_key": "k"})
    assert "carry none" in refused("ibm_maximo_connector", action="ingest", resource="workorders", raw=[{"wo": "1"}, {"status": "open"}])
    assert adapter("ibm_maximo_connector")(action="ingest", resource="workorders", raw=[{"wo": "1"}])["emitted"] == 1
    monkeypatch.setenv("MAXIMO_BASE_URL", "https://cmms.example.com")
    monkeypatch.setenv("MAXIMO_API_KEY", "from the environment")
    assert adapter("ibm_maximo_connector")(action="status")["live_configured"] is True


# ------------------------------------------------------------------ video_metadata_ingest


def test_video_events_are_known_to_the_next_program_and_all_are_counted(folder):
    run = adapter("video_metadata_ingest")
    for i in range(60):
        run(input={"source_id": "edge", "camera_id": "c1", "frame_id": str(i)}, action="ingest")
    told = in_a_new_program("print(json.dumps(adapter('video_metadata_ingest')(action='list', camera_id='c1')))", folder)
    assert (told["count"], told["total"], told["complete"]) == (50, 60, False) and told["events"][0]["frame_id"] == "59"
    assert run(action="list", camera_id="c1", limit=100)["complete"] is True


def test_video_the_product_s_camera_holds(monkeypatch):
    run = adapter("video_metadata_ingest")
    for asked in ({"source_id": "s", "camera_id": "c2"}, {"metadata": {"source_id": "s", "camera_id": "c2"}}):
        assert "camera_id" in refused("video_metadata_ingest", input=asked, camera_id="c1")
    assert run(input={"metadata": {"source_id": "s", "frame_id": "1"}}, camera_id="c1")["camera_id"] == "c1"
    assert "unknown action" in refused("video_metadata_ingest", action="delete", camera_id="c1")
    monkeypatch.delenv("DATA_DIR")
    assert "in memory only" in run(source_id="s", camera_id="c1", frame_id="1")["kept"]


# ------------------------------------------------------------------ workflow_scheduler


def test_scheduler_the_product_s_schedule_and_time_hold():
    run = adapter("workflow_scheduler")
    for name in ("w1", "w2"):
        run(action="schedule", trigger_at="2026-01-01T00:00:00", payload_ref=name, idempotency_key=name)
    assert "idempotency_key" in refused("workflow_scheduler", input={"action": "cancel", "idempotency_key": "w2"}, idempotency_key="w1")
    # the same by the other name of a schedule
    assert "no schedule" in refused("workflow_scheduler", input={"action": "cancel", "schedule_id": "sch-2"}, idempotency_key="w1")
    assert run(action="health")["data"]["by_state"] == {"scheduled": 2}
    new = {"action": "schedule", "payload_ref": "x", "idempotency_key": "w3"}
    assert "trigger_at" in refused("workflow_scheduler", input={**new, "trigger_at": "2020-01-01"}, trigger_at="2030-01-01T00:00:00")
    assert run(input=new, trigger_at="2030-01-01T00:00:00")["data"]["schedule"]["trigger_at"].startswith("2030")
    assert run(input={"action": "cancel", "schedule_id": "sch-1"}, idempotency_key="w1")["data"]["schedule"]["state"] == "cancelled"


# ------------------------------------------------------------------ version, discovery


def test_version_is_known_to_the_next_call_and_a_rollback_is_only_a_mark(folder):
    run = adapter("version")
    for number in ("1.0.0", "1.0.1"):
        run(input={"block_id": "pump", "version": number}, action="publish_version")
    told = in_a_new_program("print(json.dumps(adapter('version')(action='list_versions', block_id='pump')))", folder)
    assert told["latest"] == "1.0.1"
    told = run(action="rollback", block_id="pump", target_version="1.0.0")
    assert told["deployed"] is False and "Nothing was installed" in told["note"]
    assert "block_id" in refused("version", input={"block_id": "other"}, action="list_versions", block_id="pump")


def test_version_names_what_it_drops_and_what_it_does_not_know():
    run = adapter("version")
    dropped = [run(action="publish_version", block_id="b", version=f"1.0.{i}").get("no_longer_kept") for i in range(12)]
    assert dropped[-2:] == [["1.0.0"], ["1.0.1"]]
    for action in ("deprecate", "get_changelog", "dependency_tree"):
        assert "not found" in refused("version", action=action, block_id="b", version="9.9.9")


def test_discovery_knows_what_was_indexed_and_makes_no_rating_up(folder):
    run = adapter("discovery")
    assert "index_block" in refused("discovery", action="search_blocks", query="pump")
    profile = {"block_id": "pump_check", "name": "Pump check", "tags": ["pump"], "use_cases": ["pump tests"]}
    assert run(input={"profile": profile}, action="index_block")["indexed"] is True
    told = in_a_new_program("print(json.dumps(adapter('discovery')(action='search_blocks', query='pump')))", folder)
    assert told["results"][0]["block_id"] == "pump_check" and told["results"][0]["rating"] is None
    assert run(action="trending")["without_figures"] == ["pump_check"]
    assert run(action="recommend_for_project", goal="paint a wall")["recommendations"] == []
    assert "block_id" in refused("discovery", action="index_block", profile={"name": "nameless"})
