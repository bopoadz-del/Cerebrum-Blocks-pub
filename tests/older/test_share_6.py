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
