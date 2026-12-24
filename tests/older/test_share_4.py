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


def run(block, **given):
    """The adapter, loaded anew: each call is a new block, as in a product."""
    spec = importlib.util.spec_from_file_location(f"adapter_{block}", ROOT / "block_registry" / block / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter.run(**given)


def refuses(words, block, **given):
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
    assert run("team", input={"team_id": team}, action="get_members")["count"] == 2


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
