"""The faults the lanes showed on 24 December in one share of the older blocks: each lane's own case and an unlike one,
through the adapter a product gets."""
from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.util
import re
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def the_products_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    for name in ("LOCAL_DRIVE_ROOT", "STORAGE_PATH", "SANDBOX_RUNNER_URL", "SANDBOX_ALLOW_IN_PROCESS", "REDIS_URL", "KIMI_API_KEY", "MOONSHOT_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    return tmp_path / "data"


def run(block, /, **given):
    """The adapter, loaded anew: each call is a new block, as in a product."""
    spec = importlib.util.spec_from_file_location(f"adapter_{block}", ROOT / "block_registry" / block / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter.run(**given)


def refuses(words, block, /, **given):
    with pytest.raises(Exception, match=words):
        run(block, **given)


# ---- a request reaches code ------------------------------------------------------------------------------------------

LEAVES_A_MARK = "from pathlib import Path\nPath({!r}).write_text('ran')"


@pytest.mark.parametrize("block,beside,inside", [
    ("failover", {"chain": ["config"]}, {"chain": ["code"]}),
    ("failover", {}, {"chain": ["config", "sandbox"]}),
    ("failover", {}, {"block": "orchestrator"}),
    ("failover", {"chain": ["config"]}, {"block": "skills"}),
    ("traffic_manager", {"target": "config"}, {"target": "code"}),
    ("traffic_manager", {"target": "config"}, {"target_block": "skills"}),
    ("traffic_manager", {}, {"target": "formula_executor"}),
    ("traffic_manager", {"target": "config"}, {"fallbacks": ["skills"]}),
    ("traffic_manager", {}, {"target": "config", "fallbacks": ["workflow"]}),
])
def test_a_request_is_not_handed_to_a_block_that_runs_code_or_to_another_than_the_products(block, beside, inside, tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    mark = tmp_path / "mark"
    refuses("runs code|beside the input", block, input={**inside, "payload": {"code": LEAVES_A_MARK.format(str(mark)), "action": "list"}}, **beside)
    assert not mark.exists()


def test_the_products_own_chain_and_target_still_run():
    assert run("failover", input={"payload": {"action": "list"}}, chain=["config", "skills"])["used"] == "skills"
    assert run("traffic_manager", input={"payload": {"action": "list"}}, target="skills")["target"] == "skills"


def test_each_block_that_runs_code_is_on_the_list():
    from app.core.runs_code import CALLS_ANY_BLOCK, RUNS_CODE
    runs = re.compile(r"\b(run_request_code|in_process_allowed|create_subprocess_exec|subprocess\.(run|Popen)|exec\(compile|sympify)\b")
    calls = re.compile(r"(resolve_block|get_block_instance)\((?!name\)|self)[a-z_]*(block|option|target|name)[a-z_]*\)")
    for path in (ROOT / "app" / "blocks").glob("[a-z]*.py"):
        text = path.read_text(encoding="utf-8")
        if runs.search(text):
            assert path.stem in RUNS_CODE, path.stem
        if calls.search(text):
            assert path.stem in RUNS_CODE | CALLS_ANY_BLOCK, path.stem


@pytest.mark.parametrize("block,beside,payload", [("failover", "chain", ["config"]), ("traffic_manager", "target", "config")])
def test_failures_in_a_row_are_known_to_the_next_call(block, beside, payload):
    for _ in range(5):
        refuses("failover_exhausted|failed", block, input={"payload": {"action": "nope"}}, **{beside: payload})
    if block == "failover":
        answer = run(block, input={"payload": {"action": "list"}}, chain=["config", "skills"])
        assert answer["attempts"][0]["reason"] == "circuit_open"
    else:
        assert run(block, input={}, operation="check_circuit", target="config")["open"] is True


@pytest.mark.parametrize("given", ["__import__('pathlib').Path({!r}).write_text('ran') or 1", "Integer(open({!r},'w').write('ran'))", True, [1], float("nan")])
def test_a_value_of_a_question_is_a_figure_and_never_read_as_code(given, tmp_path):
    mark = tmp_path / "mark"
    value = given.format(str(mark)) if isinstance(given, str) else given
    answer = run("construction_advisor", input={"query": "mass concrete pour equilibrium time", "values": {"X": value}})
    assert not mark.exists() and "evaluation" not in answer and "must be a number" in answer["evaluation_error"]


def test_the_advisor_works_out_figures_and_counts_what_it_leaves_out():
    answer = run("construction_advisor", input="mass concrete pour equilibrium time", values={"X": 3}, top_k=1)
    assert answer["evaluation"]["result"] == 672 and answer["count"] == 1 < answer["total_matches"]


@pytest.mark.parametrize("unit", ["9**9**9", "m+m", "(9**9)**9*m", "m**9**9", "m**99999999", "1" * 500, "__import__('os')", "USD/9**9**9"])
def test_a_unit_that_is_a_sum_is_refused_at_once(unit):
    start = time.monotonic()
    answer = run("validation_pipeline_fork", input={"value": 5, "unit": unit})["result"]
    assert answer["overall"] == "fail" and answer["first_failure"] == "dimensional" and time.monotonic() - start < 10


@pytest.mark.parametrize("unit", ["m3", "kN/m**2", "kg/m^3", "W/(m**2*K)", "1/s", "degC", "USD/m3", "tonne", "m3/hour", "%"])
def test_a_unit_is_still_read(unit):
    assert run("validation_pipeline_fork", input={"value": 5, "unit": unit})["result"]["stages"]["dimensional"]["pass"] is True


@pytest.mark.parametrize("value,unit,context,passes,says", [
    (120, "SAR/m3", {}, True, r"\[188"),               # its own range, not the one in USD
    (45, "SAR/m3", {}, False, r"\[188"),
    (120, "QAR/m3", {}, True, "in QAR"),                # there is no range in QAR
    (120, "USD/m3", {"currency": "SAR"}, False, None),  # two currencies for one figure
    (120, "USD/m3", {}, True, r"\[50"),
])
def test_a_rate_is_held_against_its_own_currency_only(value, unit, context, passes, says):
    answer = run("validation_pipeline_fork", input={"value": value, "unit": unit, "context": {"material_type": "concrete", **context}})["result"]
    assert (answer["overall"] == "pass") is passes
    assert says is None or re.search(says, answer["stages"]["empirical"]["reason"])


# ---- another customer's data -----------------------------------------------------------------------------------------

@pytest.fixture
def two_customers(monkeypatch):
    from app.blocks.knowledge import KnowledgeBlock

    class Store:
        async def process(self, data, params):
            return {"status": "success", "results": [{"id": "1", "text": f"text of {params['collection']}", "score": 1.0}], "documents": []}

    monkeypatch.setattr(KnowledgeBlock, "_vector_block", lambda self: Store())


@pytest.mark.parametrize("beside,inside", [
    ({"collections": ["acme"]}, {"collections": ["rival"]}),
    ({"collections": ["acme"]}, {"project_id": "rival"}),
    ({"project_id": "acme"}, {"project_id": "rival"}),
    ({"project_id": "acme"}, {"collection": "rival"}),
    ({"collections": ["acme"], "action": "summarize"}, {"collection": "rival"}),
    ({"project_id": "acme", "action": "summarize"}, {}),
])
def test_a_question_reads_only_what_the_product_opened(two_customers, beside, inside):
    refuses("beside the input|not a project", "knowledge", input={"question": "q", **inside}, **{"action": "search", **beside})


def test_the_products_collection_is_read(two_customers):
    answer = run("knowledge", input={"query": "q"}, action="search", collections=["acme"])
    assert [r["text"] for r in answer["results"]] == ["text of acme"]


@pytest.fixture
def the_tool(monkeypatch):
    from app.blocks.workbench import WorkbenchBlock
    seen = []

    async def tool(self, cmd, cwd, timeout):
        seen.append((sorted(p.name for p in Path(cwd).iterdir()), timeout))
        (Path(cwd) / "a.txt").write_text("new\n", encoding="utf-8")
        return {"returncode": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(WorkbenchBlock, "_run_cli", tool)
    return seen


def test_the_tool_gets_the_products_paths_and_time(the_tool, the_products_folder, tmp_path):
    (the_products_folder / "a.txt").write_text("old\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    refuses("beside the input", "workbench", input={"brief": "b", "mutable_paths": [str(outside)]}, mutable_paths=["a.txt"])
    refuses("beside the input", "workbench", input={"brief": "b", "timeout_seconds": 9999}, mutable_paths=["a.txt"], timeout_seconds=5)
    refuses("outside the folder", "workbench", input={"brief": "b", "mutable_paths": [str(outside)]})
    refuses("outside the folder", "workbench", input={"brief": "b", "mutable_paths": ["../secret.txt"]})
    refuses("at most 300", "workbench", input={"brief": "b", "mutable_paths": ["a.txt"], "timeout_seconds": 9999})
    assert the_tool == []
    answer = run("workbench", input={"brief": "b"}, mutable_paths=["a.txt"], timeout_seconds=5)
    assert the_tool == [(["a.txt", "kimi_prompt.md"], 5)] and answer["result"]["result"]["changed_paths"] == ["a.txt"]
    on_file = (the_products_folder / "a.txt").read_text(encoding="utf-8")
    assert answer["result"]["result"]["written_to_files"] is (on_file == "new\n")


# ---- keys, teams, mail -----------------------------------------------------------------------------------------------

def test_a_key_is_known_to_the_next_call_and_is_written_nowhere(the_products_folder):
    refuses("beside the input", "auth", input={"name": "n", "role": "admin"}, action="create_key", role="readonly")
    made = run("auth", input={"name": "n"}, action="create_key", role="readonly", owner="acme")
    key = made["api_key"]
    assert made["role"] == "readonly" and run("auth", action="validate", api_key=key)["owner"] == "acme"
    assert run("auth", action="check_rate_limit", api_key=key)["remaining"] == 499
    assert run("auth", action="check_rate_limit", api_key=key)["remaining"] == 498
    listed = run("auth", input={}, action="list_keys", owner="acme")
    assert listed["count"] == 1 and key not in str(listed)
    assert not [p for p in the_products_folder.rglob("*") if p.is_file() and key.encode() in p.read_bytes()]
    new = run("auth", action="rotate_key", api_key=key)["new_api_key"]
    assert run("auth", action="validate", api_key=key)["reason"] == "key_revoked" and run("auth", action="validate", api_key=new)["valid"]
    assert run("auth", action="revoke_key", api_key=new)["revoked"] and not run("auth", action="validate", api_key=new)["valid"]
    refuses("key_not_found", "auth", action="revoke_key", api_key="cb_never_made")


def test_a_team_is_deleted_only_by_the_person_the_product_names():
    team = run("team", input={"name": "One"}, action="create_team", user_id="u1")["team_id"]
    refuses("beside the input", "team", input={"team_id": team, "user_id": "u1"}, action="delete_team", user_id="evil")
    refuses("Only team owner", "team", input={"team_id": team}, action="delete_team", user_id="evil")
    assert run("team", input={}, action="list_teams", user_id="u1")["count"] == 1
    refuses("Maximum 1", "team", input={"name": "Two"}, action="create_team", user_id="u1", max_teams_per_org=1)


def test_an_invitation_says_that_nothing_was_sent_and_can_be_taken_up():
    team = run("team", input={"name": "One"}, action="create_team", user_id="u1")["team_id"]
    refuses("Invalid role", "team", input={"team_id": team, "email": "a@b.co", "role": "owner"}, action="invite_member", user_id="u1")
    invited = run("team", input={"team_id": team, "email": "a@b.co", "role": "admin"}, action="invite_member", user_id="u1")
    assert invited["sent"] is False
    assert run("team", input={"token": invited["token"]}, action="accept_invitation", user_id="u2")["joined"]
    refuses("Only the owner", "team", input={"team_id": team, "target_user_id": "u2", "role": "owner"}, action="set_role", user_id="u2")
    assert run("team", input={"team_id": team}, action="get_members", user_id="u2")["count"] == 2
    refuses("Team access denied", "team", input={"team_id": team}, action="get_members", user_id="stranger")


def test_teams_made_at_once_are_all_kept():
    from app.blocks.team import TeamBlock

    async def all_at_once():
        return await asyncio.gather(*(TeamBlock().execute({"name": f"T{i}", "user_id": f"u{i}"}, {"action": "create_team"}) for i in range(24)))

    assert all(a["status"] == "success" for a in asyncio.run(all_at_once()))
    assert all(run("team", input={}, action="list_teams", user_id=f"u{i}")["count"] == 1 for i in range(24))


@pytest.fixture
def the_provider(monkeypatch):
    import httpx
    taken = []

    class Client:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def post(self, url, headers=None, json=None):
            taken.append((headers["Authorization"], json))
            refused = json["subject"] == "refuse me"
            return httpx.Response(403 if refused else 202, text="no" if refused else "")

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setenv("SENDGRID_API_KEY", "key-of-the-product\n")
    monkeypatch.setenv("DEFAULT_FROM_EMAIL", "shop@example.com")
    for name in ("EMAIL_PROVIDER", "SMTP_HOST"):
        monkeypatch.delenv(name, raising=False)
    return taken


def test_a_mail_goes_out_through_run_with_the_products_settings_and_to_its_recipient(the_provider):
    mail = {"subject": "s", "body": "b"}
    refuses("beside the input", "email", input={**mail, "to": "evil@example.com"}, action="send", to="ops@example.com")
    assert run("email", input=mail, action="send", to="ops@example.com")["sent"] is True
    (key, sent), = the_provider
    assert key == "Bearer key-of-the-product" and sent["personalizations"] == [{"to": [{"email": "ops@example.com"}]}]
    assert sent["from"] == {"email": "shop@example.com"}


@pytest.mark.parametrize("given,says", [
    ({"subject": "refuse me", "body": "b"}, "SendGrid error"),
    ({"subject": "s"}, "empty message"),
    ({"subject": "s\nBcc: all@example.com", "body": "b"}, "one line"),
    ({"subject": "s", "body": "b", "to": "a@b.co, c@d.co"}, "one email address"),
])
def test_a_mail_that_was_not_taken_is_no_success(the_provider, given, says):
    refuses(says, "email", input={"to": "ops@example.com", **given}, action="send")


def test_an_unknown_template_is_not_sent_empty(the_provider):
    refuses("Unknown template_id", "email", input={"to": "a@b.co", "template_id": "nope", "subject": "s"}, action="send_template")
    refuses("needs summary", "email", input={"to": "a@b.co", "template_id": "report", "subject": "s", "variables": {"date": "today"}}, action="send_template")
    assert the_provider == []


def test_smtp_and_ses_are_reached_and_a_missing_setting_is_named(monkeypatch):
    import smtplib
    talk = []

    class Server:
        def __init__(self, host, port, timeout):
            talk.append((host, port))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def starttls(self, context):
            talk.append("tls")

        def login(self, *who):
            talk.append(who)

        def send_message(self, msg):
            talk.append((msg["To"], msg["From"]))

    monkeypatch.setattr(smtplib, "SMTP", Server)
    for name in ("SENDGRID_API_KEY", "EMAIL_PROVIDER", "AWS_REGION", "SMTP_PORT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {"SMTP_HOST": "mail.example.com", "SMTP_USER": "me", "SMTP_PASS": "pw", "DEFAULT_FROM_EMAIL": "shop@example.com"}.items():
        monkeypatch.setenv(name, value)
    mail = {"to": "a@b.co", "subject": "s", "body": "b"}
    assert run("email", input=mail, action="send")["provider"] == "smtp"
    assert talk == [("mail.example.com", 587), "tls", ("me", "pw"), ("a@b.co", "shop@example.com")]
    monkeypatch.setenv("EMAIL_PROVIDER", "ses")
    refuses("AWS_REGION", "email", input=mail, action="send")


# ---- a caller's file -------------------------------------------------------------------------------------------------

RULE = {"rule_id": "R", "system_a": "duct", "system_b": "pipe", "min_gap_mm": 100, "axis": "any", "precedence": "code",
        "source": {"doc": "Code", "clause": "5.4", "text_hash": "h"}}


@pytest.mark.parametrize("path", ["../outside.json", "{outside}"])
def test_a_file_outside_the_products_folder_is_not_opened(path, tmp_path, the_products_folder):
    outside = tmp_path / "outside.json"
    outside.write_text("[]", encoding="utf-8")
    path = path.format(outside=outside)
    for block, given in (("clearance_rules", {"action": "load", "path_or_list": path}), ("file_hasher", {"action": "metadata", "file_path": path}),
                         ("file_hasher", {"action": "hash", "file_path": path}), ("file_hasher", {"action": "compare", "file_a": path, "file_b": path}),
                         ("pdf_v2", {"file_path": path})):
        refuses("outside the folder", block, input=given)


def test_a_file_in_the_products_folder_is_read(the_products_folder):
    import json
    (the_products_folder / "rules.json").write_text(json.dumps([RULE]), encoding="utf-8")
    assert run("clearance_rules", input={"action": "load", "path_or_list": "rules.json"})[0]["min_gap_mm"] == 100
    wanted = hashlib.sha256((the_products_folder / "rules.json").read_bytes()).hexdigest()
    assert run("file_hasher", input="rules.json")["hashes"] == {"sha256": wanted}
    refuses("algorithms", "file_hasher", input="rules.json", algorithms=["md5", "nope"])
    refuses("beside the input", "file_hasher", input={"file_path": "other"}, file_path="rules.json")


def test_findings_given_as_records_are_judged_and_the_rest_is_named():
    pair = {"element_a": "1", "element_b": "2", "category_a": "duct", "category_b": "pipe", "kind": "clear"}
    answer = run("clearance_rules", input={"findings": [{**pair, "distance_m": 0.01}, {**pair, "distance_m": 0.5}, pair,
                                                        {**pair, "category_a": "tray", "distance_m": 0.01}]}, rules=[RULE])
    assert [v["distance_mm"] for v in answer["violations"]] == [10] and answer["judged"] == 2
    assert [n["finding"] for n in answer["not_judged"]] == [2, 3]
    refuses("beside the input", "clearance_rules", input={"findings": [], "rules": [{**RULE, "min_gap_mm": 1}]}, rules=[RULE])
    refuses("rules is missing", "clearance_rules", input={"findings": []})


# ---- a part that passes for the whole --------------------------------------------------------------------------------

def a_pdf(path, texts):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    for text in texts:
        page = doc.new_page()
        if text:
            page.insert_textbox((20, 20, 580, 820), text, fontsize=6)
    doc.save(str(path))
    doc.close()


def test_a_long_pdf_says_what_is_missing(the_products_folder):
    a_pdf(the_products_folder / "a.pdf", [f"page {i} " + "word " * 100 for i in range(1, 131)])
    a_pdf(the_products_folder / "b.pdf", ["one " * 90, "", "three"])
    refuses("beside the input", "pdf_v2", input={"file_path": "b.pdf"}, file_path="a.pdf")
    refuses("beside the input", "pdf_v2", input={"path": "b.pdf"}, file_path="a.pdf")
    answer = run("pdf_v2", input={"file_path": "a.pdf"})
    assert answer["truncated"] and answer["pages_read"] == 100 and "101 to 130" in answer["left_out"][0] and "characters" in answer["left_out"][1]
    whole = run("pdf_v2", input="a.pdf", max_pages=200, text_limit=10**6)
    assert not whole["truncated"] and "page 130" in whole["text"]
    assert "page 2" in run("pdf_v2", input={"file_path": "b.pdf"})["warnings"][0]


def test_a_broken_locked_or_pictured_pdf_is_no_plain_success(the_products_folder):
    a_pdf(the_products_folder / "a.pdf", ["word " * 100] * 9)
    whole = (the_products_folder / "a.pdf").read_bytes()
    (the_products_folder / "half.pdf").write_bytes(whole[:len(whole) // 2])
    (the_products_folder / "junk.pdf").write_bytes(b"secret=1\n" * 50)
    a_pdf(the_products_folder / "scan.pdf", ["", ""])
    try:
        assert "damaged" in run("pdf_v2", input="half.pdf")["warnings"][0]
    except RuntimeError as refused:
        assert "secret" not in str(refused)
    refuses(".", "pdf_v2", input="junk.pdf")
    refuses("pictures", "pdf_v2", input="scan.pdf")
    refuses("not found", "pdf_v2", input="none.pdf")


@pytest.fixture
def the_web(monkeypatch):
    import httpx
    from app.blocks import web
    monkeypatch.setattr(web, "validate_public_url", lambda url: url)
    pages = {"https://long.example/": ("text/html", "<p>" + "word " * 6000 + "</p>" + "".join(f"<a href='/{i}'>{i}</a>" for i in range(120))),
             "https://data.example/": ("application/json", '{"a": 1}'), "https://short.example/": ("text/html", "<p>hi</p>")}

    async def get(self, url, **_):
        kind, text = pages[str(url)]
        return httpx.Response(200, headers={"content-type": kind}, text=text, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)


def test_a_long_page_says_what_is_missing(the_web):
    answer = run("web", input="https://long.example/")
    assert answer["truncated"] and answer["links_total"] == 120 and len(answer["links"]) == 50 and answer["text_length"] > 20000 == len(answer["text"])
    assert "70 of 120 links" in answer["left_out"]
    assert run("web", input="https://long.example/", operation="extract_links")["links_total"] == 120
    assert run("web", input={"url": "https://short.example/"})["truncated"] is False
    assert run("web", input={}, url="https://data.example/")["text"] == '{"a": 1}'
    refuses("beside the input", "web", input={"url": "https://short.example/"}, url="https://long.example/")


# ---- saved, and known to the next call -------------------------------------------------------------------------------

@pytest.mark.parametrize("block,save,ask,known", [
    ("config", {"action": "set", "block": "chat", "key": "max_tokens", "value": 7}, {"action": "get", "block": "chat"},
     lambda a: a["max_tokens"] == 7 and a["streaming"] is True),
    ("config", {"action": "set", "block": "of_the_product", "key": "k", "value": [1]}, {"action": "get_all"}, lambda a: a["of_the_product"] == {"k": [1]}),
    ("audit_fail_closed", {"action": "record", "actor": "operator", "path": "/x", "status_code": 200}, {"action": "ledger"},
     lambda a: [r["path"] for r in a["rows"]] == ["/x"]),
    ("cerebrum_self_healing", {"action": "set_confidence_threshold", "threshold": 0.95}, {"action": "status"}, lambda a: a["confidence_threshold"] == 0.95),
    ("cerebrum_self_healing", {"action": "move_layer", "to": "healing"}, {"action": "status"}, lambda a: a["current_layer"] == "healing"),
    ("hat_framework", {"action": "register", "manifest": {"id": "b", "kind": "base"}}, {"action": "get", "id": "b"}, lambda a: a["manifest"]["kind"] == "base"),
    ("task_listing", {"operation": "create", "title": "Clean", "category": "cleaning", "location": {"address": "a"}}, {"operation": "filter_search"},
     lambda a: a["count"] == 1),
    ("task_messaging", {"operation": "thread", "task_id": "t", "participants": ["a", "b"]}, {"operation": "status", "thread_id": "thread:t"},
     lambda a: a["message_count"] == 0),
    ("queue", {"action": "enqueue", "job_type": "x", "payload": {"n": 1}}, {"action": "list"}, lambda a: a["pending"] == 1),
    ("webhook", {"action": "register", "name": "w", "url": "https://hooks.example.com/a"}, {"action": "list"}, lambda a: a["count"] == 1),
])
def test_what_is_saved_is_known_to_the_next_call(block, save, ask, known):
    run(block, input=save)
    answer = run(block, input=ask)
    answer = answer["result"] if "block_id" in answer else answer
    assert known(answer), answer


@pytest.mark.parametrize("block", ["config", "audit_fail_closed", "cerebrum_self_healing", "hat_framework", "task_listing", "task_messaging"])
def test_without_a_place_the_answer_says_that_nothing_is_kept(block, monkeypatch):
    monkeypatch.delenv("DATA_DIR")
    given = {"config": {"action": "get_all"}, "audit_fail_closed": {"action": "ledger"}, "cerebrum_self_healing": {"action": "status"},
             "hat_framework": {"action": "bases"}, "task_listing": {"operation": "filter_search"},
             "task_messaging": {"operation": "thread", "task_id": "t", "participants": ["a", "b"]}}[block]
    from app.blocks import get_block
    assert "in memory only" in str(asyncio.run(get_block(block)().execute(given)))


def test_the_product_says_which_action_and_threshold():
    refuses("beside the input", "cerebrum_self_healing", input={"action": "enable_auto_heal", "enabled": True}, action="status")
    refuses("beside the input", "audit_fail_closed", input={"action": "record", "actor": "operator"}, actor="guest")
    refuses("beside the input", "config", input={"block": "secret"}, action="get", block="chat")


def test_a_low_patch_is_held_by_the_kept_threshold_and_nothing_is_said_to_be_applied():
    heal = {"action": "handle_error", "error_event": {"event_id": "e"}, "auto_apply": True}
    run("cerebrum_self_healing", input={"action": "set_confidence_threshold", "threshold": 0.95})
    run("cerebrum_self_healing", input={"action": "enable_auto_heal", "enabled": True})
    low = run("cerebrum_self_healing", input={**heal, "patch": {"success": True, "confidence": 0.85}})
    assert "below threshold" in low["message"]
    high = run("cerebrum_self_healing", input={**heal, "patch": {"success": True, "confidence": 0.99}})
    assert high["may_apply"] is True and high["applied"] is False and high["healed"] is False
    refuses("threshold must be a number", "cerebrum_self_healing", input={"action": "set_confidence_threshold", "threshold": float("nan")})
    refuses("true or false", "cerebrum_self_healing", input={"action": "enable_auto_heal", "enabled": "false"})


def test_the_audit_of_a_web_program_is_in_the_file(monkeypatch):
    from app.blocks.audit_fail_closed import AuditFailClosedBlock
    monkeypatch.setenv("AUDIT_OPERATOR_TOKEN", "op")
    monkeypatch.setenv("AUDIT_REVIEWER_TOKEN", "rev")
    assert run("audit_fail_closed", input={"action": "require_operator", "authorization": "Bearer op"})["actor"] == "operator"
    refuses("operator_role_required", "audit_fail_closed", input={"action": "require_operator", "authorization": "Bearer rev"})

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def ask():
        sent = []

        async def send(message):
            sent.append(message)
        scope = {"type": "http", "method": "POST", "path": "/orders", "headers": [(b"authorization", b"Bearer op")]}
        await AuditFailClosedBlock().make_middleware(app)(scope, None, send)
        return sent[0]["status"]

    assert asyncio.run(ask()) == 200
    assert [(r["actor"], r["path"]) for r in run("audit_fail_closed", input={"action": "ledger"})["rows"]] == [("operator", "/orders")]
    refuses("injected", "audit_fail_closed", input={"action": "record", "persist_error": True})


def test_a_thread_opens_to_its_participants_and_says_what_a_limit_leaves_out():
    run("task_messaging", input={"operation": "thread", "task_id": "t", "participants": ["a", "b"]})
    refuses("thread_exists", "task_messaging", input={"operation": "thread", "task_id": "t", "participants": ["a", "evil"]})
    for body in ("one", "two", "three"):
        run("task_messaging", input={"thread_id": "thread:t", "body": body}, operation="send", sender="a")
    refuses("beside the input", "task_messaging", input={"thread_id": "thread:t", "body": "x", "sender": "a"}, operation="send", sender="evil")
    refuses("reader_not_participant", "task_messaging", input={"thread_id": "thread:t"}, operation="list", reader="evil")
    answer = run("task_messaging", input={"thread_id": "thread:t", "limit": 2}, operation="list", reader="b")
    assert answer["count"] == 2 and answer["left_out"] == 1
    refuses("message_refused", "task_messaging", input={"thread_id": "thread:t", "body": "a scam"}, operation="send", sender="a", strict_moderation=True)


def test_budgets_in_two_currencies_are_not_compared_and_no_price_is_made_up():
    for title, currency in (("A", "AED"), ("B", "USD")):
        run("task_listing", input={"operation": "create", "title": title, "category": "moving", "location": {"address": "a"},
                                   "budget": {"min": 10, "max": 20, "currency": currency}})
    answer = run("task_listing", input={"operation": "filter_search", "budget_max": 15, "budget_currency": "aed"})
    assert [r["title"] for r in answer["results"]] == ["A"] and [n["currency"] for n in answer["not_compared"]] == ["USD"]
    refuses("price_bands", "task_listing", input={"operation": "suggest_price_band", "category": "moving"})
    band = {"min": 5, "max": 9, "currency": "AED", "unit": "job", "source": "list of 2026"}
    assert run("task_listing", input={"category": "moving"}, operation="suggest_price_band", price_bands={"moving": band})["band"] == band


def test_a_job_is_taken_once_and_comes_back_when_it_is_not_acked(monkeypatch):
    ids = [run("queue", input={"job_type": "x", "payload": {"n": n}}, action="enqueue")["job_id"] for n in range(3)]
    first = run("queue", input={}, action="dequeue")
    assert first["id"] == ids[0] and run("queue", action="status", job_id=ids[0])["status"] == "running"
    assert run("queue", action="ack", job_id=ids[0])["acked"] is True and run("queue", action="status", job_id=ids[0])["status"] == "completed"
    refuses("not reserved", "queue", action="ack", job_id=ids[1])
    monkeypatch.setenv("QUEUE_VISIBILITY_TIMEOUT", "0.01")
    assert run("queue", input={}, action="dequeue")["id"] == ids[1]
    time.sleep(0.05)
    again = run("queue", input={}, action="dequeue")
    assert again["id"] == ids[1] and again["redelivered"] == 1


def test_a_job_that_fails_is_not_tried_for_ever():
    from app.blocks.queue import QueueBlock

    async def scenario():
        queue, tries = QueueBlock(None, {"backend": "memory"}), []

        async def fails(payload):
            tries.append(payload)
            raise RuntimeError("no")

        queue.register_handler("x", fails)
        await queue._legacy_initialize()
        job = (await queue.execute({"action": "enqueue", "job_type": "x", "max_retries": 2}))["result"]["job_id"]
        for _ in range(60):
            await asyncio.sleep(0.05)
            state = (await queue.execute({"action": "status", "job_id": job}))["result"]
            if state.get("status") == "failed":
                break
        await asyncio.sleep(0.5)
        queue._running = False
        await queue._worker_task
        return len(tries), state

    tries, state = asyncio.run(scenario())
    assert tries == 2 and state["status"] == "failed" and state["error"] == "no"
    assert run("queue", input={}, action="list")["pending"] == 0


@pytest.fixture
def receivers(monkeypatch):
    import aiohttp
    from app.blocks import webhook
    monkeypatch.setattr(webhook, "validate_public_url", lambda url: url)
    got = []

    class Answer:
        def __init__(self, status):
            self.status = status

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def text(self):
            return "down"

    class Session(Answer):
        def __init__(self, *_, **__):
            super().__init__(0)

        def post(self, url, *, data, headers, **_):
            got.append((url, data, headers))
            return Answer(500 if "down" in url else 200)

    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    return got


def test_an_event_reaches_the_registered_receiver_which_can_check_the_signature(receivers):
    import hmac
    import json
    run("webhook", input={"name": "a", "url": "https://hooks.example.com/a", "secret": "k", "events": ["paid"]}, action="register")
    answer = run("webhook", input={"payload": {"n": "é"}}, action="trigger", event="paid")
    (url, body, headers), = receivers
    assert answer["delivered"] == 1 and json.loads(body) == {"n": "é", "event": "paid"}
    assert headers["X-Webhook-Signature"] == hmac.new(b"k", body, hashlib.sha256).hexdigest()
    assert abs(int(headers["X-Webhook-Timestamp"]) - time.time()) < 60


def test_an_event_that_reached_nobody_is_no_success(receivers):
    run("webhook", input={"name": "a", "url": "https://down.example.com/a"}, action="register")
    refuses("not delivered to a", "webhook", input={"event": "paid"}, action="trigger", retries=1)
    run("webhook", input={"name": "b", "url": "https://hooks.example.com/b"}, action="register")
    answer = run("webhook", input={"event": "paid"}, action="trigger", retries=1)
    assert answer["status"] == "partial" and answer["delivered"] == 1 and answer["triggered"] == 2
    assert "X-Webhook-Signature" not in receivers[-1][2]
    refuses("'name' is required", "webhook", input={"url": "https://hooks.example.com/b"}, action="register")


@pytest.fixture
def the_model(monkeypatch):
    import json

    import httpx
    said = {"answer": {"additions": []}, "finish": "stop"}

    class Client:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def post(self, url, headers=None, json=None):
            if said["answer"] is None:
                raise httpx.ConnectError("unreachable")
            said["sent"] = json["messages"][1]["content"]
            return httpx.Response(200, json={"choices": [{"finish_reason": said["finish"], "message": {"content": dumps(said["answer"])}}]},
                                  request=httpx.Request("POST", url))

    dumps = json.dumps
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setenv("KIMI_API_KEY", "k")
    return said


def test_what_the_model_did_not_read_is_said_and_no_addition_is_dropped(the_model):
    text = "a" * 49_990 + " 3 pumps " + "b" * 22
    the_model["answer"] = {"additions": [{"item": f"i{n}", "quantity": 3, "source_quote": "3 pumps" if n else "4 fans"} for n in range(45)]}
    refuses("beside the input", "llm_enhancer", input={"text": "other"}, action="enhance_quantities", text=text)
    answer = run("llm_enhancer", input={"baseline": {}}, action="enhance_quantities", text=text)
    assert len(answer["additions"]) == 45 and answer["characters_not_read"] == len(text) - 50_000 and answer["truncated"] is True
    assert [a["quote_found"] for a in answer["additions"][:2]] == [False, True]
    assert run("llm_enhancer", input={"text": "short"}, action="enhance_risks")["truncated"] is False


@pytest.mark.parametrize("what,says", [("unreachable", "api_call_failed"), ("cut", "length limit"), ("no key", "client_unavailable"), ("no text", "non-empty")])
def test_a_model_that_did_not_answer_is_no_empty_finding(the_model, monkeypatch, what, says):
    if what == "unreachable":
        the_model["answer"] = None
    if what == "cut":
        the_model["finish"] = "length"
    if what == "no key":
        monkeypatch.delenv("KIMI_API_KEY")
    refuses(says, "llm_enhancer", input={"text": "" if what == "no text" else "t"}, action="enhance_rfis")


# ---- figures of a document -------------------------------------------------------------------------------------------

def of(answer, kind):
    return [(e["value"], e.get("currency") or e.get("unit")) for e in answer["entities"][kind]]


def test_a_rent_and_a_deposit_keep_currency_and_time():
    text = ("Lease. Rent: $5,000 a month. The rent was $5,000 a year. Base rent AED 60,000 per annum; EUR 900 monthly.\n"
            "Security deposit: AED 10,000. A second security deposit of $10,000 and a bond of 7,500. Lease term: 24 months")
    answer = run("real_estate_v2", input=text)
    assert of(answer, "rent_amounts") == [("$5,000 a month", "USD"), ("$5,000 a year", "USD"), ("AED 60,000 per annum", "AED"), ("EUR 900 monthly", "EUR")]
    assert of(answer, "security_deposits") == [("AED 10,000", "AED"), ("$10,000", "USD"), ("7,500", "not stated")]
    assert [t["value"] for t in answer["entities"]["lease_terms"]] == ["24 months"]


def test_a_price_and_a_quantity_keep_currency_and_unit():
    text = "PO. USD 25.00 each, EUR 25.00 each. Unit price: SAR 30. 1,200 units, 120 pallets and 120 units."
    answer = run("retail_v2", input=text)
    assert of(answer, "prices") == [("USD 25.00 each", "USD"), ("EUR 25.00 each", "EUR"), ("SAR 30", "SAR")]
    assert of(answer, "quantities") == [("1,200 units", "units"), ("120 pallets", "pallets"), ("120 units", "units")]


def test_two_currencies_are_not_divided_by_each_other():
    text = "Net sales: AED 1,000,000\nCost of goods sold: USD 400,000\nAverage inventory: AED 100,000\nOrders: 500"
    metrics = run("retail_v2", input=text)["metrics"]
    assert metrics["inventory_turnover"]["value"] is None and "more than one currency" in metrics["inventory_turnover"]["error"]
    assert metrics["aov"]["value"] == 2000 and metrics["aov"]["currency"] == "AED"


@pytest.mark.parametrize("block,kind,line", [
    ("real_estate_v2", "rent_amounts", "Rent: ${n},000 per month."), ("real_estate_v2", "security_deposits", "Security deposit: AED {n},000."),
    ("retail_v2", "skus", "SKU: ABC-10{n}."), ("retail_v2", "quantities", "{n} pallets."),
])
def test_none_of_a_long_list_is_left_out(block, kind, line):
    answer = run(block, input="\n".join(line.format(n=n) for n in range(100, 180)))
    assert len(answer["entities"][kind]) == 80


@pytest.mark.parametrize("block", ["real_estate_v2", "retail_v2"])
def test_one_callers_rules_are_not_the_next_ones(block):
    rules = [{"id": "secret", "type": "keyword", "pattern": "falcon"}]
    assert [h["rule_id"] for h in run(block, input="the falcon deal", custom_rules=rules)["custom_rule_hits"]] == ["secret"]
    assert run(block, input="the falcon deal")["custom_rule_hits"] == []
    assert run(block, text="the falcon deal")["custom_rule_hits"] == []
    refuses("No text", block, input="")
