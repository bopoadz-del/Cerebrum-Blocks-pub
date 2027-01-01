"""The faults an independent certifier named, 24 Dec 2026 (first share). Each is asked through the block's own card."""

from __future__ import annotations

import asyncio
import hmac
import importlib.util
import sys
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

STORE = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _own_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


def run(block: str, input=None, **beside):
    spec = importlib.util.spec_from_file_location(f"card_{block}", STORE / "block_registry" / block / "block.py")
    card = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(card)
    return card.run(input=input, **beside)


def refused(block: str, input=None, **beside) -> str:
    with pytest.raises(RuntimeError) as why:
        run(block, input, **beside)
    return str(why.value)


@pytest.mark.parametrize("evidence", ["   ", [""], [None], [{}], [{"text": " "}], True])
def test_blank_evidence_is_none(evidence):
    assert "c1" in refused("evidence_or_refuse", {"claims": [{"id": "c1", "evidence": evidence}]})


def test_one_text_is_one_piece_of_evidence():
    assert run("evidence_or_refuse", {"claims": [{"id": "c1", "evidence": "spec p2"}]})["verdicts"][0]["evidence_count"] == 1


def test_a_search_that_is_no_object_and_a_place_that_is_true():
    assert "object" in refused("task_listing", 5, operation="filter_search")
    refused("task_listing", {"listing": {"title": "x", "category": "admin", "location": {"lat": True, "lng": True}}}, operation="create")


def test_an_offer_keeps_what_the_product_said():
    place = {"task_id": "T", "provider_id": "A", "amount": 90, "currency": "SAR"}
    task = {"budget": {"max": 100, "currency": "SAR"}}
    run("offer_bidding", {**place, "customer_id": None}, operation="place", task=task, customer_id="C1")
    assert "customer" in refused("offer_bidding", {"offer_id": "T:A"}, operation="accept", customer_id="C2")
    assert "budget" in refused("offer_bidding", {**place, "task_id": "U", "amount": 9000, "task": {"budget": None}}, operation="place", task=task)
    assert "limit" in refused("offer_bidding", {"offer_id": "T:A", "amount": 900}, operation="counter", customer_id="C1", max_offer_amount=500)
    run("offer_bidding", {"offer_id": "T:A", "amount": 70}, operation="counter", customer_id="C1")
    again = run("offer_bidding", place, operation="place", task=task, customer_id="C1")
    assert (again["amount"], again["state"], again["idempotent"]) == (70, "countered", True)


def test_escrow_pays_what_was_asked_or_nothing():
    said = {"platform_fee_rate": "0.1"}
    run("payment_escrow", {"payment_id": "P", "amount": "10.125"}, operation="hold", currency="KWD", **said)
    for operation in ("release", "refund"):
        refused("payment_escrow", {"payment_id": "P", "amount": 4}, operation=operation)
    assert run("payment_escrow", {"payment_id": "P"})["remaining"] == "10.125"
    for _ in range(2):
        run("payment_escrow", {"payment_id": "P", "amount": "0.125", "release_id": None}, operation="partial_release", release_id="once")
    assert run("payment_escrow", {"payment_id": "P"})["remaining"] == "10.000"
    assert "decimals" in refused("payment_escrow", {"payment_id": "Q", "amount": "10.125"}, operation="hold", currency="SAR", **said)
    assert run("payment_escrow", {"amount": 1005}, operation="fee_quote", currency="JPY", **said)["platform_fee"] == "101"  # 100.5


def test_a_split_is_the_products_and_a_payout_is_not_called_paid():
    sale = {"amount_cents": 10000, "creator_id": "c", "block_id": "b", "buyer_id": "u"}
    run("payment_split", {"user_id": "c", "email": "c@example.com", "stripe_account_id": "acct"}, action="register_creator")
    sold = run("payment_split", sale, action="process_sale", platform_fee_percent=10, hold_period_days=0)
    assert sold["split"]["creator_earns_cents"] == 9000
    assert "platform_fee_percent" in refused("payment_split", {**sale, "platform_fee_percent": 0}, action="calculate_split")
    assert "already registered" in refused("payment_split", {"user_id": "c", "email": "other@example.com"}, action="register_creator")
    asked = run("payment_split", {"creator_id": "c"}, action="process_payout")
    assert (asked["status"], asked["amount"], asked["remaining_balance"]) == ("pending", "$90.00", 0)


@pytest.mark.parametrize("value, unit, verdict", [
    (5, "ksi", "pass"),  # 34.5 MPa, in 10 to 80
    (60, "ksi", "fail"),  # 413.7 MPa
    (40, "kg", "fail"),
    ("nan", "MPa", "fail"),
    (40, "MPa", "pass"),
])
def test_a_figure_is_held_against_a_range_in_the_ranges_unit(value, unit, verdict):
    context = {"material_type": "concrete", "metric": "compressive_mpa"}
    assert run("validation_pipeline_fork", {"value": value, "unit": unit, "context": context})["result"]["overall"] == verdict


def test_nobody_approves_nothing():
    ask = {"tenant_id": "t", "action_type": "pay", "target_id": "1"}
    run("governance_gate", {"action": "create_request", "requester_id": "omar", **ask})
    for nobody in (None, "  "):
        assert "approver_id" in refused("governance_gate", {"action": "approve", "approver_id": nobody, **ask})
    refused("governance_gate", {"action": "create_request", "requester_id": " ", "tenant_id": " ", "action_type": " ", "target_id": " "})


def test_an_empty_message_and_an_empty_question_are_not_sent():
    assert "nothing to send" in refused("notification", {"message": "  "}, channel="webhook")
    assert "prompt" in refused("chat", {"text": None})


def test_retrieval_without_a_project_and_a_contract_not_found():
    for nothing in (None, "  "):
        assert "project_id" in refused("rag_tenant_isolation", {"action": "plan", "project_id": nothing})
    assert "gk_projects" in refused("rag_tenant_isolation", {"action": "plan"}, project_id="p", gk_projects="training")
    found = run("rag_tenant_isolation", {"action": "scope_contract", "query": "DD-2024-118 and CC-2024-9", "docs": [{"doc_id": "DD-2024-118"}]},
                contract_id_pattern=r"[A-Z]{2}-\d{4}-\d+")
    assert found["not_found"] == ["CC-2024-9"]


def test_a_job_has_a_kind():
    for job in ({"action": "enqueue"}, {"action": "enqueue", "job_type": "  "}):
        assert "job_type" in refused("queue", job)
    refused("queue", {"action": "list", "queue": " "})


def test_each_event_loop_has_its_own_redis_client(monkeypatch):
    pytest.importorskip("redis")
    from app.core import redis_infra

    class Client:
        async def ping(self):
            return True

    monkeypatch.setenv("REDIS_URL", "redis://nowhere")
    monkeypatch.setattr(redis_infra.aioredis, "from_url", lambda *a, **k: Client())

    async def twice():
        return await redis_infra.get_redis_client(), await redis_infra.get_redis_client()

    first, second = asyncio.run(twice()), asyncio.run(twice())
    assert first[0] is first[1] and second[0] is second[1] and first[0] is not second[0]


def test_a_picture_a_request_names_is_in_the_products_folder(tmp_path_factory):
    Image = pytest.importorskip("PIL.Image")
    other = tmp_path_factory.mktemp("other") / "payroll.png"
    Image.new("RGB", (60, 30), "white").save(other)
    assert "outside the folder" in refused("ocr", {"file_path": str(other)})


@pytest.mark.parametrize("size, longest", [((1300, 132), 1800), ((800, 1100), 1650), ((1700, 2200), 2200)])
def test_a_picture_is_enlarged_by_both_its_sides(tmp_path, size, longest):
    Image = pytest.importorskip("PIL.Image")
    from app.blocks.ocr import OCRBlock

    Image.new("RGB", size, "white").save(tmp_path / "x.png")
    with Image.open(OCRBlock(config={"deskew": False})._preprocess_image(str(tmp_path / "x.png"))) as made:
        assert max(made.size) == longest


def test_a_sandbox_policy_is_kept_and_no_block_is_wrapped():
    assert "nothing was wrapped" in refused("sandbox", {"action": "wrap_block", "block_name": "chat"})
    run("sandbox", {"action": "create_policy", "name": "short", "max_cpu_time": 7})
    assert run("sandbox", {"action": "get_stats"})["policies"] == 2
    assert "other limits" in refused("sandbox", {"action": "create_policy", "name": "short", "max_cpu_time": 60})


def test_a_request_takes_no_probe_of_the_product_away():
    run("health_check", {"probe_id": "web"}, action="register_probe", target="http://127.0.0.1:9/")
    for action, more in (("register_probe", {"target": "http://8.8.8.8/"}), ("unregister_probe", {})):
        assert "the product's" in refused("health_check", {"action": action, "probe_id": "web", **more})
    assert run("health_check", {"action": "get_status"})["registered_probes"] == 1


def test_a_refused_caller_is_told_to_wait_and_a_blank_key_is_none():
    said = {"action": "check_limit", "strategy": "token_bucket", "default_limit": 60, "default_window": 60}
    run("rate_limiter", {"key": "ann", "cost": 60}, **said)
    turned_away = run("rate_limiter", {"key": "ann"}, **said)
    assert (turned_away["allowed"], turned_away["retry_after"]) == (False, 1)
    assert "key" in refused("rate_limiter", {"key": "   "}, action="check_limit")


def test_a_cache_call_that_says_nothing():
    scope = {"tenant_id": "t", "project_id": "p", "source_class": "s"}
    for nothing in (None, "  ", 7, [1]):
        refused("cache_manager", nothing)
    assert "value" in refused("cache_manager", {"action": "set", "key": "k"}, **scope)
    run("cache_manager", {"action": "set", "key": "k", "value": None}, **scope)
    assert run("cache_manager", {"action": "get", "key": "k"}, **scope)["found"] is True


@pytest.mark.parametrize("secret", [None, "   "])
def test_a_secret_that_is_not_set_lets_nobody_in(secret):
    def signed(word):
        return {"body": "Hello", "headers": {"X-Hub-Signature-256": "sha256=" + hmac.new(word.encode(), b"Hello", "sha256").hexdigest()}}

    refused("hmac_webhook_receiver", signed(str(secret)), source="github", secret=secret)
    refused("hmac_webhook_receiver", {**signed("mine"), "secret": "mine"}, source="github", secret=secret)
    refused("hmac_webhook_receiver", {"source": "github", "secret": secret, **signed(str(secret))})


def test_a_price_keeps_its_decimals_and_a_name_is_a_text():
    run("vendor_catalog", {"vendor_id": "V", "name": "Noor", "categories": ["food"]}, operation="register_vendor")
    item = {"vendor_id": "V", "item_id": "i", "name": "Oud", "price": "1.255"}
    assert run("vendor_catalog", {**item, "currency": "KWD"}, operation="add_item")["price"] == "1.255"
    assert "decimals" in refused("vendor_catalog", {**item, "item_id": "j", "currency": "SAR"}, operation="add_item")
    refused("vendor_catalog", {**item, "item_id": "k", "name": 7}, operation="add_item")
    assert run("vendor_catalog", {"keyword": "oud"}, operation="search_items")["count"] == 1


def test_one_reader_at_a_time_in_the_pdf_engine_and_no_file_left(monkeypatch, tmp_path):
    from app.blocks import marker

    inside, most = [], []

    def pages(path):
        inside.append(path)
        most.append(len(inside))
        time.sleep(0.02)
        inside.pop()
        return ["a page"]

    monkeypatch.setattr(marker, "ENGINES", (("slow", pages),))
    monkeypatch.setattr(marker.tempfile, "tempdir", str(tmp_path))
    with ThreadPoolExecutor(6) as pool:
        read = list(pool.map(lambda n: marker.extract("x.pdf")[0]["text"], range(12)))
    assert read == ["a page"] * 12 and max(most) == 1
    out = asyncio.run(marker.MarkerBlock().process({"content": "JVBERi0=", "filename": "boq.pdf"}))
    assert (out["filename"], "file_path" in out, list(tmp_path.glob("*.pdf"))) == ("boq.pdf", False, [])


def test_a_clash_nobody_could_judge_again_is_not_resolved():
    def finding(kind, a="D", b="P"):
        return {"element_a": a, "element_b": b, "kind": kind}

    diff = run("version_diff", {"findings_v1": [finding("clash")], "findings_v2": [finding("unjudged")]})
    assert [e["clash_id"] for e in diff["not_judged"]] == ["D::P"] and not diff["resolved"]
    diff = run("version_diff", {"findings_v1": [finding("clash")], "findings_v2": [finding("clash"), finding("clear", "P", "D")]})
    assert diff["persisting"] and diff["judged_twice"][0]["kinds"] == ["clash", "clear"]
    assert "list" in refused("version_diff", {"action": "score", "proposals": "abc", "diff": {"resolved": []}})


def test_a_record_has_one_id_and_is_an_object():
    assert "names itself" in refused("estate_registry", {"action": "create", "record": {"id": "mine"}}, id="est-50")
    assert "object" in refused("estate_registry", {"action": "create", "id": "est-52", "record": "just words"})


def test_a_recording_is_heard_from_its_beginning(monkeypatch, tmp_path):
    from app.blocks import voice

    heard = []

    class Recognizer:
        def record(self, source):
            return source.stream.readframes(10**9)

        def recognize_google(self, audio, **_):
            heard.append(audio)
            return "text"

        def adjust_for_ambient_noise(self, source, duration=1):
            source.stream.readframes(int(source.stream.getframerate() * duration))

    class AudioFile:
        def __init__(self, path):
            self.stream = wave.open(path, "rb")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.stream.close()

    monkeypatch.setitem(sys.modules, "speech_recognition", SimpleNamespace(Recognizer=Recognizer, AudioFile=AudioFile))
    with wave.open(str(tmp_path / "s.wav"), "wb") as sound:
        sound.setparams((1, 2, 8000, 0, "NONE", ""))
        sound.writeframes(b"\x01\x02" * 8000)
    assert voice._stt_sync(str(tmp_path / "s.wav")) == "text" and len(heard[0]) == 16000
    assert "no sound was made" in refused("voice", {"operation": "tts", "text": "hello"}, provider="mock")


def test_the_digest_a_request_asks_for(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"abc")
    assert run("file_hasher", {"file_path": "a.txt", "algorithms": ["md5"]})["hashes"] == {"md5": "900150983cd24fb0d6963f7d28e17f72"}


def test_an_outcome_is_verified_by_somebody_and_nought_is_a_figure():
    event = {"action": "record", "tenant_id": "t", "project_id": "p", "module": "demand_reorder", "payload": {"sku": "s", "lead_time_days": 0}}
    assert run("verified_outcome_learning", event)["applied"] is False
    assert "verified_by" in refused("verified_outcome_learning", {**event, "verification_status": "verified", "verified_by": "  "})
    refused("verified_outcome_learning", {**event, "tenant_id": "  "})
    assert "sku" in refused("verified_outcome_learning", {**event, "payload": {"sku": "  ", "lead_time_days": 1}})


def test_a_clash_is_committed_once_and_a_word_is_no_yes():
    ask = {"clash_id": "c", "zones": [{"zone_key": "a", "verdict": "pass"}, {"zone_key": "b", "verdict": "pass"}], "has_proposal": True}
    refused("zone_arbitration", {**ask, "has_proposal": "no"})
    refused("zone_arbitration", {**ask, "clash_id": "   "})
    run("zone_arbitration", ask)
    assert run("zone_arbitration", ask)["already_committed"] is True
    assert run("zone_arbitration", {"action": "committed"})["count"] == 1


def test_the_catalogue_of_symbols_is_no_part_of_the_drawing():
    drawing = """<PlantModel><ShapeCatalogue><Equipment ID="shape"/></ShapeCatalogue><Equipment TagName="P-101"/>
        <ProcessInstrumentationFunction TagName="FT-1"/><ActuatingSystem ID="A1"/></PlantModel>"""
    read = run("dexpi_ingest", {"xml": drawing})
    assert [(e["family"], e["tag"]) for e in read["entities"]] == [("equipment", "P-101"), ("instrument", "FT-1")]
    assert read["not_read"] == {"ActuatingSystem": 1}
