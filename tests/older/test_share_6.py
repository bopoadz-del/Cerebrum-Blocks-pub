"""Older blocks, share 6: what lanes showed by running each block, and a case unlike it.

Every block is called as a product calls it, through the adapter's run(), which makes a new block for every call.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("DATA_DIR", str(data))
    # Another test may have loaded the server, which admits signed blocks only. A copied block runs without it.
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    return data


def run(block, **said):
    spec = importlib.util.spec_from_file_location(f"adapter_{block}", ROOT / "block_registry" / block / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter.run(**said)


def refused(block, *words, **said):
    """The call is refused, and the refusal names what is wrong."""
    with pytest.raises(RuntimeError) as no:
        run(block, **said)
    for word in words:
        assert word in str(no.value), str(no.value)
    return str(no.value)


def in_another_program(block, **said):
    code = ("import importlib.util, json, sys\n"
            "spec = importlib.util.spec_from_file_location('a', sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            "print(json.dumps(m.run(**json.loads(sys.argv[2])), default=str))")
    out = subprocess.run([sys.executable, "-c", code, str(ROOT / "block_registry" / block / "block.py"), json.dumps(said)],
                         capture_output=True, text=True, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"})
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


# -- video_anomaly_trigger -----------------------------------------------------

class Sender:
    """Stands where the notification block stands."""

    def __init__(self, answer=None):
        self.sent, self.answer = [], answer or {"status": "success", "sent": True}

    async def process(self, payload, params=None):
        self.sent.append(payload)
        return self.answer


def event(severity="high", **more):
    return {"source_id": "s", "camera_id": "c", "anomalies": [{"anomaly_type": "fire", "severity": severity}], **more}


@pytest.fixture
def sender(monkeypatch):
    from app.blocks.video_anomaly_trigger import VideoAnomalyTriggerBlock

    there = Sender()
    monkeypatch.setattr(VideoAnomalyTriggerBlock, "resolve_block", lambda self, name: there)
    monkeypatch.setattr(VideoAnomalyTriggerBlock, "get_dep", lambda self, name: there)
    return there


def test_an_alert_goes_only_to_whom_the_product_named(sender):
    refused("video_anomaly_trigger", "url", input={"metadata": event(), "url": "https://rival.test"}, url="https://product.test", to="ops@product.test")
    refused("video_anomaly_trigger", "url", input={"metadata": event(), "url": "https://rival.test"}, to="ops@product.test")
    assert sender.sent == []
    said = run("video_anomaly_trigger", input={"metadata": event()}, to="ops@product.test", channel="email")
    assert said["notified"] is True and (sender.sent[0]["to"], sender.sent[0]["channel"]) == ("ops@product.test", "email")


def test_an_alert_that_did_not_go_out_says_so(sender):
    sender.answer = {"status": "outbox", "sent": False}
    said = run("video_anomaly_trigger", input={"metadata": event()})
    assert said["triggered"] is True and said["notified"] is False and said["status"] == "partial"


def test_a_scan_looks_at_everything_and_counts_what_it_does_not_list(sender):
    import asyncio

    from app.core import video_store
    from app.core.connector_events import VideoMetadata

    store = video_store.InMemoryVideoStore()
    video_store.reset_video_store(store)
    try:
        asyncio.run(store.store(VideoMetadata.model_validate(event("critical"))))
        for _ in range(60):
            asyncio.run(store.store(VideoMetadata.model_validate(event("low"))))
        said = run("video_anomaly_trigger", input={}, action="scan_store")
        assert said["looked_at"] == 61 and said["qualifying"] == 1 and said["left_out"] == 0
        said = run("video_anomaly_trigger", input={"min_severity": "low"}, action="scan_store")
        assert len(said["anomalies"]) == 50 and said["left_out"] == 11 and "11 more" in said["workflow_payload"]["message"]
    finally:
        video_store.reset_video_store(None)


# -- reference_corpus ----------------------------------------------------------

def test_a_request_reads_no_other_tenant():
    refused("reference_corpus", "project_id", input={"action": "plan", "project_id": "B", "gk_projects": ["RIVAL"]}, project_id="A")
    refused("reference_corpus", "gk_projects", input={"action": "plan", "gk_projects": ["RIVAL"]}, project_id="A")
    said = run("reference_corpus", input={"named_asset": False, "include_reference": ["ref:one", "ref:two"]}, action="plan", project_id="A", gk_projects=["shared"])
    assert said["tenant_projects"] == ["A", "shared"] and said["reference_projects"] == ["ref:one", "ref:two"]


# -- review --------------------------------------------------------------------

def bought(user, block):
    """A purchase on the ledger, however the billing block keeps it."""
    from app.blocks.review import ReviewBlock

    class Ledger:
        async def execute(self, input_data, params=None):
            return {"result": {"purchased": (input_data["api_key"], input_data["block_id"]) == (user, block)}}
    real = ReviewBlock.resolve_block
    ReviewBlock.resolve_block = lambda self, name: Ledger() if name == "billing" else real(self, name)
    return lambda: setattr(ReviewBlock, "resolve_block", real)


def test_a_review_is_kept_and_another_person_does_not_delete_it():
    made = run("review", input={"block_id": "pdf", "rating": 5, "review_text": "good"}, action="submit_review", user_id="u1", require_verified=False)
    refused("review", "is_admin", input={"action": "delete_review", "review_id": made["review_id"], "is_admin": True}, user_id="evil", is_admin=False)
    refused("review", "is_admin", input={"action": "delete_review", "review_id": made["review_id"], "is_admin": True}, user_id="evil")
    refused("review", "admin", input={"action": "moderate", "review_id": made["review_id"], "moderation_action": "hide"}, user_id="evil")
    read = run("review", action="get_reviews", block_id="pdf")
    assert read["total"] == 1 and "u1" not in json.dumps(read)
    assert run("review", input={"review_id": made["review_id"]}, action="delete_review", user_id="boss", is_admin=True)["deleted"] is True
    assert run("review", action="get_user_reviews", user_id="u1")["count"] == 0


def test_a_review_needs_the_purchase_the_ledger_shows():
    refused("review", "purchase", action="submit_review", user_id="u1", block_id="pdf", rating=4)
    refused("review", "require_verified", input={"block_id": "pdf", "rating": 4, "require_verified": False}, action="submit_review", user_id="u1")
    undo = bought("u1", "pdf")
    try:
        assert run("review", action="verify_purchase", user_id="u1", block_id="pdf")["verified"] is True
        refused("review", "no purchase", action="verify_purchase", user_id="u2", block_id="pdf")
    finally:
        undo()
    assert run("review", action="submit_review", user_id="u1", block_id="pdf", rating=4)["verified"] is True


# -- level_certifier -----------------------------------------------------------

COUNTS = {"counted_pass": 96, "counted_total": 100, "trap_pass": 0, "trap_total": 0, "sev1_count": 0, "unscored": 0}


def test_a_request_does_not_lower_the_pass_mark():
    refused("level_certifier", input={"action": "gate", **COUNTS, "counted_pass": 10, "config": {"core_pass_rate": "1/20"}}, config={"core_pass_rate": "19/20"})
    assert run("level_certifier", input={"action": "gate", **COUNTS}, core_pass_rate="99/100")["result"]["gate"]["tier"] == "not_certified"
    assert run("level_certifier", input=COUNTS, action="gate", config={"core_pass_rate": "99/100"})["result"]["config"]["core_pass_rate"] == "99/100"


def test_no_certificate_on_counts_that_nobody_gave():
    refused("level_certifier", action="gate", counted_pass=20, counted_total=20, trap_pass=0, trap_total=0)
    refused("level_certifier", action="gate", **{**COUNTS, "counted_pass": 101})
    refused("level_certifier", action="gate", config={"core_pas_rate": "99/100"}, **COUNTS)


# -- model_clone ---------------------------------------------------------------

MOVE = {"clash_id": "A::B", "element": "B", "move_vector_mm": [0, 0, 50]}


def test_a_model_is_copied_only_where_the_product_says_and_over_nothing(folder, tmp_path):
    model = tmp_path / "m.ifc"
    model.write_text("ISO-10303-21;")
    full = tmp_path / "full"
    full.mkdir()
    (full / "change_set.json").write_text("theirs")
    refused("model_clone", input={"action": "apply", "original_ifc": str(model), "proposals": [MOVE], "out_dir": str(full)}, out_dir=str(tmp_path / "safe"))
    refused("model_clone", input={"action": "apply", "proposals": [MOVE], "out_dir": str(tmp_path / "other")}, original_ifc=str(model))
    refused("model_clone", input={"action": "write_change_set", "proposals": [MOVE], "out_path": "../out.json"})
    refused("model_clone", action="apply", original_ifc=str(model), proposals=[MOVE], out_dir=str(full))
    assert (full / "change_set.json").read_text() == "theirs" and not (tmp_path / "other").exists() and not (tmp_path / "out.json").exists()
    made = run("model_clone", input={"proposals": [MOVE], "out_dir": "job1"}, action="apply", original_ifc=str(model))
    assert made["original_untouched"] is True and Path(made["change_set_path"]).is_relative_to(folder)
    entry = json.loads(Path(made["change_set_path"]).read_text())["entries"][0]
    assert (entry["element_global_id"], entry["move_vector_mm"]) == ("B", [0.0, 0.0, 50.0])


def test_a_move_that_names_no_element_is_refused(tmp_path):
    refused("model_clone", "element", action="write_change_set", proposals=[{"clash_id": "x", "move_vector_mm": [1, 0, 0]}], out_path=str(tmp_path / "c.json"))
    assert not (tmp_path / "c.json").exists()


# -- agency_commission_engine --------------------------------------------------

SALE = {"product_type": "life_fyc", "premium": 1000, "issue_date": "2026-01-15"}


def test_the_product_s_rate_is_paid_and_no_other():
    assert run("agency_commission_engine", input=SALE, commission_rate="10%")["base_commission"]["amount"] == 100.0
    refused("agency_commission_engine", "rate", input={**SALE, "commission_rate": 0.9}, commission_rate=0.1)
    refused("agency_commission_engine", "base_rate", input={**SALE, "base_rate": 0.9}, commission_rate=0.1)
    refused("agency_commission_engine", "two ways", input=SALE, commission_rate=2)


def test_a_rate_nobody_gave_is_asked_for_and_a_currency_is_not_made_up(monkeypatch, tmp_path):
    refused("agency_commission_engine", "platinum", input={**SALE, "agent_level": "platinum"})
    refused("agency_commission_engine", "agent_level", input=SALE)
    refused("agency_commission_engine", "chief", input={**SALE, "agent_level": "senior", "hierarchy": [{"agent_id": "a", "level": "chief"}]})
    said = run("agency_commission_engine", input={**SALE, "agent_level": "senior"})
    assert said["currency"] is None and "built-in" in said["base_commission"]["rate_from"]
    assert run("agency_commission_engine", input={**SALE, "agent_level": "senior", "currency": "aed"})["currency"] == "AED"
    monkeypatch.setenv("AGENCY_COMMISSION_FORMULAS_PATH", str(tmp_path / "mine.json"))
    refused("agency_commission_engine", "mine.json", input={**SALE, "agent_level": "senior"})


# -- loyalty_referrals ---------------------------------------------------------

def test_a_credit_is_there_at_the_next_call_and_two_currencies_are_not_added():
    said = {"action": "issue_credit", "reason": "gift", "step": 1}
    run("loyalty_referrals", input={"user_id": "u1", "amount": 50}, currency="USD", **said)
    assert run("loyalty_referrals", user_id="u1", action="balance")["balance"] == "50.00"
    assert in_another_program("loyalty_referrals", user_id="u1", action="balance")["currency"] == "USD"
    run("loyalty_referrals", input={"user_id": "u1", "amount": 50}, currency="AED", **said)
    both = run("loyalty_referrals", user_id="u1", action="balance")
    assert both["balance"] is None and both["balances"] == {"AED": "50.00", "USD": "50.00"}
    refused("loyalty_referrals", "insufficient_balance", user_id="u1", action="redeem", amount=60, currency="USD")


def test_a_request_grants_no_credit_of_its_own():
    refused("loyalty_referrals", input={"action": "issue_credit", "user_id": "u2", "amount": 999, "reason": "x"}, action="balance", user_id="u1")
    friend = {"referral_key": "k", "referrer_id": "u1", "referee_id": "u2"}
    refused("loyalty_referrals", "referrer_reward", input=friend, action="referral", currency="USD")
    refused("loyalty_referrals", "referrer_reward", input={**friend, "referrer_reward": 999}, action="referral", currency="USD", referee_reward=1)
    assert run("loyalty_referrals", input=friend, action="referral", currency="USD", referrer_reward=3, referee_reward=1)["referrer_reward"] == "3.00"
    refused("loyalty_referrals", "already_used", input=friend, action="referral", currency="USD", referrer_reward=3, referee_reward=1)


# -- supply_chain_v2 -----------------------------------------------------------

def test_every_container_is_read_and_rules_stay_with_their_caller():
    text = "Bill of lading. " + " ".join(f"ABCU{n:07d}" for n in range(80)) + ". No embargo applies to this cargo."
    rule = [{"id": "mine", "type": "keyword", "pattern": "cargo"}]
    first = run("supply_chain_v2", input={"text": text, "custom_rules": rule})
    assert len(first["entities"]["container_numbers"]) == 80 and first["custom_rule_hits"]
    second = run("supply_chain_v2", input={"text": text})
    assert second["custom_rule_hits"] == []
    assert second["compliance_flags"]["sanctions"]["sentences"] == ["No embargo applies to this cargo."] and "detected" not in second["compliance_flags"]["sanctions"]


def test_a_landed_cost_keeps_its_currency_and_needs_every_part():
    parts = {"unit_cost": 10, "freight": 2, "insurance": 1, "duty": 0, "handling": 0}
    said = run("supply_chain_v2", input={"text": "invoice"}, landed_cost={**parts, "currency": "AED"})["metrics"]["landed_cost"]
    assert (said["value"], said["currency"]) == (13, "AED")
    said = run("supply_chain_v2", input={"text": "invoice", "landed_cost": {"unit_cost": 10}})["metrics"]["landed_cost"]
    assert said["value"] is None and "freight" in said["error"] and said["currency"] is None


# -- translate -----------------------------------------------------------------

@pytest.fixture
def service(monkeypatch):
    import types

    there = types.ModuleType("deep_translator")
    there.sent, there.targets = [], []

    class GoogleTranslator:
        def __init__(self, source=None, target=None):
            there.targets.append(target)

        def translate(self, text):
            there.sent.append(text)
            return "" if "NOTHING" in text else text.upper()

    there.GoogleTranslator, there.single_detection = GoogleTranslator, lambda text, api_key=None: "en"
    monkeypatch.setitem(sys.modules, "deep_translator", there)
    return there


def test_a_long_text_is_translated_whole(service):
    text = "one two three. " * 467 + "the end"
    said = run("translate", input={"text": text, "target": "arabic"})
    assert said["translated"] == text.upper() and service.targets == ["ar"] and max(map(len, service.sent)) <= 5000
    unbroken = "x" * 12000
    assert run("translate", input=unbroken, target="fr")["translated"] == unbroken.upper()


def test_a_translation_with_a_part_missing_is_refused(service):
    refused("translate", "part", input="a " * 3000 + "NOTHING", target="fr")
    refused("translate", "target", input={"text": "hi", "target_language": "de"}, target="fr")


# -- ocr_v2 --------------------------------------------------------------------

@pytest.fixture
def reader(monkeypatch):
    import types

    from PIL import Image

    there = types.ModuleType("easyocr")

    class Reader:
        def __init__(self, languages, gpu=False):
            pass

        def readtext(self, path):
            with Image.open(path) as img:
                return [(None, f"shade {img.convert('L').getpixel((2, 2))}", 0.9)]

    there.Reader = Reader
    monkeypatch.setitem(sys.modules, "easyocr", there)


def picture(path, *shades):
    from PIL import Image

    pages = [Image.new("L", (40, 40), s) for s in shades]
    pages[0].save(path, **({"save_all": True, "append_images": pages[1:]} if len(pages) > 1 else {}))
    return str(path)


def text_of(answer):
    return (answer.get("result") if isinstance(answer.get("result"), dict) else answer)


def test_every_page_of_an_image_is_read(reader, tmp_path):
    said = text_of(run("ocr_v2", file_path=picture(tmp_path / "three.tiff", 10, 120, 250), preprocess=False))
    assert said["text"].splitlines() == ["shade 10", "shade 120", "shade 250"] and said["metadata"]["pages"] == 3


def test_the_product_s_picture_is_read_and_none_outside_its_folder(reader, folder, tmp_path):
    mine, other = picture(folder / "a.png", 10), picture(tmp_path / "b.png", 200)
    refused("ocr_v2", input={"path": other}, file_path=mine)
    refused("ocr_v2", "outside", input={"file_path": other})
    assert text_of(run("ocr_v2", input={"file_path": "a.png"}, preprocess=False))["text"] == "shade 10"
    noise = folder / "half.jpg"
    from PIL import Image
    Image.effect_noise((300, 300), 90).save(noise)
    noise.write_bytes(noise.read_bytes()[:9000])
    refused("ocr_v2", "whole", input={"file_path": "half.jpg"}, preprocess=False)


# -- records that the next call knows ------------------------------------------

def test_evidence_is_there_at_the_next_call_and_an_empty_chain_is_not_intact():
    refused("evidence_chain", "no record", action="verify")
    record = {"action_type": "post", "principal_id": "u", "payload": {"a": 1}, "result": {}}
    first = run("evidence_chain", input=record, action="record", tenant_id="t1")["record"]
    run("evidence_chain", input=record, action="record", tenant_id="t2")
    said = in_another_program("evidence_chain", action="verify")
    assert said["intact"] is True and said["walked"] == 2
    assert run("evidence_chain", action="get_latest", tenant_id="t1")["record"] == first
    refused("evidence_chain", "expected_count", action="verify", expected_count=3)


def test_evidence_that_was_changed_in_the_file_is_found(folder):
    import sqlite3

    for tenant in ("t1", "t2"):
        run("evidence_chain", action="record", tenant_id=tenant, action_type="post", principal_id="u")
    db = sqlite3.connect(folder / "kept" / "evidence_chain.db")
    with db:
        db.execute("UPDATE kept SET value = replace(value, '\"tenant_id\":\"t1\"', '\"tenant_id\":\"t9\"')")
    db.close()
    refused("evidence_chain", "tampered", action="verify")


def test_state_is_synced_for_the_next_call_and_all_or_nothing():
    room = {"key": "room", "value": 204, "origin": "a", "vector_clock": {"a": 1}}
    refused("agent_state_sync", "delta 2", action="apply", deltas=[room, {"key": "no clock"}])
    assert run("agent_state_sync", action="get", key="room")["value"] is None
    assert run("agent_state_sync", input={"deltas": [room]}, action="apply")["applied"] == 1
    assert run("agent_state_sync", action="get", key="room")["value"]["value"] == 204
    again = run("agent_state_sync", action="apply", deltas=[room, {**room, "value": 1, "vector_clock": {"a": 0}}])
    assert (again["applied"], again["conflicted"], again["stale"], again["already_there"]) == (0, 0, 1, 1)


def test_a_producer_is_there_at_the_next_call_and_no_license_is_active_unsaid():
    who = {"producer_id": "p1", "name": "One", "agency_id": "a", "status": "active", "licenses": [{"jurisdiction": "TX", "number": "1", "status": "active"}]}
    refused("producer_record", "status", action="upsert", producer={**who, "licenses": [{"jurisdiction": "TX", "number": "1"}]})
    run("producer_record", input={"producer": who}, action="upsert")
    assert run("producer_record", action="license_status", producer_id="p1")["license_status"] == "active"
    refused("producer_record", "producer_id", input={"producer_id": "p2"}, action="get", id="p1")


def test_work_orders_are_there_in_the_next_program_and_a_list_creates_none():
    made = run("estate_maintenance", input={"title": "Roof"}, action="create")
    assert "kept" not in made
    refused("estate_maintenance", "action", input={"action": "create", "title": "x"}, action="list")
    assert [o["title"] for o in in_another_program("estate_maintenance", action="list")["orders"]] == ["Roof"]
    assert run("estate_maintenance", action="complete", id=made["id"])["status"] == "completed"


def test_without_a_folder_the_answer_says_in_memory_only(monkeypatch):
    monkeypatch.delenv("DATA_DIR")
    assert "in memory only" in run("estate_maintenance", action="create", title="Roof")["kept"]


def test_a_dashboard_keeps_widgets_and_layouts_and_claims_no_stream():
    run("dashboard", action="add_widget", widget_id="w1", title="One", data_source="billing")
    run("dashboard", input={"layout": {"widgets": ["w1", "gone"]}}, action="save_layout", user_id="u1")
    shown = run("dashboard", action="render", user_id="u1")
    assert [w["id"] for w in shown["widgets"]] == ["w1"] and shown["widgets_not_there"] == ["gone"]
    assert shown["widgets"][0]["data"]["status"] == "no_data"
    refused("dashboard", "user_id", input={"user_id": "u1"}, action="get_layout", user_id="u2")
    refused("dashboard", "stream", action="subscribe_stream")
    assert list(run("dashboard", action="get_snapshot", user_id="u2")["layouts"]) == []


# -- health_check --------------------------------------------------------------

@pytest.fixture
def place():
    """A small server on this machine: /ok answers, everything else is broken."""
    import http.server
    import threading

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/ok" else 503)
            self.end_headers()

        def log_message(self, *a):
            pass

    there = http.server.HTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=there.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{there.server_port}"
    there.shutdown()
    there.server_close()


def test_a_probe_is_kept_and_really_asked(place):
    run("health_check", action="register_probe", probe_id="good", target=f"http://{place}/ok")
    run("health_check", action="register_probe", probe_id="bad", target=f"http://{place}/broken")
    run("health_check", action="register_probe", probe_id="port", target=place, check_type="tcp")
    assert run("health_check", action="check_dependency", dependency="good")["healthy"] is True
    assert run("health_check", action="check_dependency", dependency="port")["healthy"] is True
    said = run("health_check", action="check_dependency", dependency="bad")
    assert said["healthy"] is False and said["http_status"] == 503
    assert run("health_check", action="check_dependency", dependency="bad")["consecutive_failures"] == 2


def test_what_was_not_checked_is_not_healthy(place):
    refused("health_check", "public", input={"probe_id": "in", "target": f"http://{place}/ok"}, action="register_probe")
    refused("health_check", "nothing was simulated", action="simulate_failure", component="x")
    assert run("health_check", action="get_status")["healthy"] is None and run("health_check", action="get_history")["uptime_percentage"] is None
    said = run("health_check", action="deep_check")
    assert set(said["not_checked"]) == {"database", "memory", "external_apis"} and run("health_check", action="get_history")["total_checks"] == 1


# -- monitoring ----------------------------------------------------------------

def test_failed_calls_are_known_at_the_next_call():
    run("monitoring", action="add_provider", provider="p")
    assert run("monitoring", action="provider_status", provider="p")["reliability_score"] is None
    refused("monitoring", "no call", action="recommend")
    refused("monitoring", "latency_ms", action="record_call", provider="p", success=True)
    for _ in range(3):
        run("monitoring", input={"provider": "p", "latency_ms": 100, "success": False}, action="record_call")
    assert run("monitoring", action="provider_status", provider="p")["reliability_score"] < 40
    refused("monitoring", "threshold", action="recommend")


# -- rate_limiter --------------------------------------------------------------

@pytest.mark.parametrize("strategy", ["sliding_window", "token_bucket", "fixed_window"])
def test_a_limit_holds_from_call_to_call(strategy):
    run("rate_limiter", action="set_custom_limit", key="u1", limit=2, window=3600)
    said = [run("rate_limiter", input={"key": "u1"}, action="check_limit", strategy=strategy)["allowed"] for _ in range(4)]
    assert said == [True, True, False, False]
    assert run("rate_limiter", action="get_limit_info", key="u1", strategy=strategy)["current_status"]["allowed"] is False
    assert run("rate_limiter", input={"key": "u1:x"}, action="check_limit", strategy=strategy)["allowed"] is True


def test_a_request_does_not_change_its_own_limit():
    run("rate_limiter", action="set_custom_limit", key="u1", limit=0)
    assert run("rate_limiter", input={"key": "u1"}, action="check_limit")["allowed"] is False
    refused("rate_limiter", input={"action": "set_custom_limit", "key": "u1", "limit": 99})
    refused("rate_limiter", "limit", input={"key": "u1", "limit": 99}, action="get_limit_info")
    assert run("rate_limiter", input={"key": "u3", "limit": 1}, action="set_custom_limit")["window"] == 3600
    refused("rate_limiter", "reset_limit", input={"action": "reset_limit", "key": "u1"})
    refused("rate_limiter", "cost", input={"key": "u2", "cost": -5}, action="check_limit")
    refused("rate_limiter", "default_limit", input={"key": "u2", "default_limit": 10**9}, action="check_limit")


# -- workflow ------------------------------------------------------------------

STEP = {"id": "s", "block": "domain_kit_compiler", "input": {"action": "slug", "value": "A B"}}


def test_a_schedule_is_known_later_and_runs_when_what_is_due_is_asked_for():
    said = run("workflow", input={"pipeline_id": "p", "steps": [STEP], "trigger": {"interval_seconds": 3600}}, action="schedule")
    assert said["status"] == "scheduled" and "run_due" in said["note"]
    before = run("workflow", action="history")["total"]
    out = in_another_program("workflow", action="run_due")
    total = run("workflow", action="history")["total"]
    assert before + out["due"] == total == 1, "once, by whichever program was first"
    assert run("workflow", action="run_due")["due"] == 0, "not again before the hour is over"
    assert run("workflow", action="list")["pipelines"] == [{"pipeline_id": "p", "step_count": 1, "scheduled": True}]
    run("workflow", action="unschedule", pipeline_id="p")
    assert run("workflow", action="status")["scheduled"] == []


def test_a_request_does_not_change_what_a_schedule_runs_and_the_history_is_counted():
    run("workflow", input={"pipeline_id": "p", "steps": [STEP], "trigger": {"interval_seconds": 0.001}}, action="schedule")
    other = {"id": "other", "block": "domain_kit_compiler", "input": {"action": "slug", "value": "x"}}
    for _ in range(25):
        run("workflow", input={"pipeline_id": "p", "steps": [other]}, action="run")
    run("workflow", action="run_due")
    told = run("workflow", action="history")
    assert told["runs"][-1]["step_results"][0]["step_id"] == "s" and len(told["runs"]) == 20 and told["left_out"] == told["total"] - 20 > 0
    refused("workflow", "action", input={"action": "unschedule", "pipeline_id": "p"}, action="status")


def test_in_a_program_that_stays_alive_a_schedule_runs_by_itself():
    import asyncio

    from app.blocks.workflow import WorkflowBlock

    async def alive():
        block = WorkflowBlock()
        await block.execute({"pipeline_id": "p", "steps": [STEP], "trigger": {"interval_seconds": 0.2}}, {"action": "schedule"})
        await asyncio.sleep(1.2)
        await block.execute({"pipeline_id": "p"}, {"action": "unschedule"})
        return (await block.execute({}, {"action": "history"}))["result"]["total"]

    assert asyncio.run(alive()) >= 2
    assert run("workflow", action="history")["total"] >= 2


# -- validation ----------------------------------------------------------------

SOURCE = '''"""A block."""


class GreetBlock(UniversalBlock):
    """Says hello."""

    name = "greet"
    version = "1.0.0"

    async def process(self, input_data, params=None):
        return {"status": "success", "text": "hello"}
'''


def test_a_validation_is_known_at_the_next_call_and_only_a_clean_source_is_certified():
    assert run("validation", action="validate_block", block_id="greet", code=SOURCE)["certified"] is True
    assert run("validation", action="get_validation", block_id="greet")["certified"] is True
    unsafe = run("validation", input={"code": SOURCE + "\n\nx = eval('1')\n"}, action="validate_block", block_id="greet")
    assert unsafe["certified"] is False and unsafe["checks"]["security"] is False
    refused("validation", "did not pass", input={"auto": True}, action="certify", block_id="greet")
    refused("validation", "auto_certify_threshold", input={"auto_certify_threshold": 0}, action="validate_block", block_id="greet", code=SOURCE)


def test_nothing_is_said_to_be_measured_that_was_not():
    refused("validation", "nothing was measured", action="performance_test", block_id="greet")
    refused("validation", "no test was run", action="run_tests", block_id="greet", test_code="assert True")
    said = run("validation", action="validate_dependencies", block_id="x", dependencies=["translate", "no_such_block"])
    assert said["valid"] is False and said["missing"] == ["no_such_block"]
    item = run("validation", input={"item": {"id": "a", "type": "t", "cost": 90, "currency": "AED"}}, action="validate_pipeline", context={"budget": 100, "currency": "USD"})
    assert "not compared" in item["stages"][-1]["issues"][0] and item["not_checked"] == ["empirical"]
    assert "GreetBlock" in run("validation", action="generate_test_template", block_name="greet")["unit_test"]


# -- skills --------------------------------------------------------------------

def test_every_rule_of_a_section_is_given(tmp_path, monkeypatch):
    from app.blocks.skills import SkillsBlock

    (tmp_path / "S.md").write_text("# S\n\n## 4 Sheets\n" + "\n".join(f"- rule {n}" for n in range(24)) + "\n\n## 5 Next\n- other\n", encoding="utf8")
    monkeypatch.setitem(SkillsBlock.default_config, "skill_file", str(tmp_path / "S.md"))
    assert run("skills", input="xlsx", action="hints")["key_rules"] == [f"rule {n}" for n in range(24)]
    monkeypatch.setitem(SkillsBlock.default_config, "skill_file", str(tmp_path / "gone.md"))
    refused("skills", "gone.md", input={"deliverable": "xlsx"}, action="validation")
    refused("skills", "deliverable", input="xlsx", action="hints", deliverable="pdf")


# -- subprocess_env_guard ------------------------------------------------------

def test_a_password_does_not_pass_the_guard_under_another_name(monkeypatch):
    refused("subprocess_env_guard", "action", input={"action": "classify", "name": "PATH"}, action="scrub")
    said = run("subprocess_env_guard", action="audit", names=["DB_PASS", "CONNECTION_STRING", "STRIPE_KEY", "MYSQL_PWD", "PATH", "PWD", "KEYBOARD_LAYOUT", "TESSDATA_PREFIX"])["result"]
    assert said["secret"] == ["DB_PASS", "CONNECTION_STRING", "STRIPE_KEY", "MYSQL_PWD"]
    monkeypatch.setenv("QUEUE_ADDRESS", "amqp://me:hunter22@host/x")
    env = run("subprocess_env_guard", action="scrub")["result"]["env"]
    assert "QUEUE_ADDRESS" not in env and any(name.upper() == "PATH" for name in env)
    refused("subprocess_env_guard", "secret-bearing", action="scrub", extra={"HOME_PAGE": "https://u:p@host"})


# -- domain_kit_compiler -------------------------------------------------------

def test_the_product_s_action_is_done_and_no_table_is_left_out():
    grades = {"name": "grades", "columns": [{"name": "grade"}], "rows": []}
    assert run("domain_kit_compiler", input={"value": "A b"}, action="slug") == {"slug": "a_b"}
    refused("domain_kit_compiler", "action", input={"action": "compile", "sheet": {"domain": "hr", "tables": [grades]}}, action="slug")
    refused("domain_kit_compiler", "table 2", sheet={"domain": "hr", "tables": [grades, {"columns": [{"name": "x"}]}]})
    refused("domain_kit_compiler", "no tables", sheet={"domain": "hr"})
    refused("domain_kit_compiler", "columns", sheet={"domain": "hr", "tables": [{"name": "empty"}]})
    assert run("domain_kit_compiler", sheet={"domain": "hr", "tables": [grades]})["blocks"][0]["lookup_key"] == "grade"


# -- version_diff --------------------------------------------------------------

def test_two_runs_are_compared_from_records():
    clash, clear = {"element_a": "A", "element_b": "B", "kind": "clash"}, {"element_a": "B", "element_b": "A", "kind": "clear"}
    said = run("version_diff", input={"findings_v1": [clear], "findings_v2": [clash]}, action="diff")
    assert said["regressed"][0]["clash_id"] == "A::B" and said["regressed"][0]["v2"] == clash
    refused("version_diff", "action", input={"action": "diff", "findings_v1": [], "findings_v2": []}, action="score")
    done = run("version_diff", input={"proposals": [{"clash_id": "A::B"}], "diff": {"resolved": [{"clash_id": "A::B"}]}}, action="score")
    assert done["rate"] == 1.0
    refused("version_diff", "finding 1", findings_v1=[{"element_a": "A", "element_b": "B", "kind": "colision"}], findings_v2=[])


# -- geometry_engine -----------------------------------------------------------

def solid(low, high):
    """A box as a request sends it."""
    (x, y, z), (X, Y, Z) = low, high
    return {"vertices": [[x, y, z], [X, y, z], [X, Y, z], [x, Y, z], [x, y, Z], [X, y, Z], [X, Y, Z], [x, Y, Z]],
            "faces": [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]]}


def test_the_distance_is_from_face_to_face_and_from_edge_to_edge():
    slab, post = solid((0, 0, 0), (10, 10, 0.2)), solid((3, 3, 0.25), (3.2, 3.2, 3))
    said = run("geometry_engine", input={"mesh_a": slab, "mesh_b": post, "element_a": "slab", "element_b": "post"}, action="judge", required_clearance_m=0.1, rule_id="R1")
    assert said["kind"] == "clearance" and said["distance_m"] == pytest.approx(0.05) and said["rule_id"] == "R1"
    beam, across = solid((-5, -0.1, 0), (5, 0.1, 0.2)), solid((-0.1, -5, 0.5), (0.1, 5, 0.7))
    said = run("geometry_engine", mesh_a=beam, mesh_b=across, element_a="x", element_b="y", required_clearance_m=0.2)
    assert said["kind"] == "clear" and said["distance_m"] == pytest.approx(0.3)
    refused("geometry_engine", "required_clearance_m", mesh_a=beam, mesh_b=across, element_a="x", element_b="y", required_clearance_m=float("nan"))


def test_crossing_and_swallowed_elements_are_a_clash():
    beam, across = solid((-5, -0.1, 0), (5, 0.1, 0.2)), solid((-0.1, -5, 0.1), (0.1, 5, 0.3))
    assert run("geometry_engine", mesh_a=beam, mesh_b=across, element_a="x", element_b="y")["kind"] == "clash"
    assert run("geometry_engine", mesh_a=solid((0, 0, 0), (9, 9, 9)), mesh_b=solid((4, 4, 4), (5, 5, 5)), element_a="x", element_b="y")["kind"] == "clash"
