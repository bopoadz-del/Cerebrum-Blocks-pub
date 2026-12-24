"""Share 3 of the older blocks: each lane's own case and an unlike one, through the adapter's run()."""
from __future__ import annotations

import json
import struct
import subprocess
import sys
import wave
from importlib import import_module
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    """What the product keeps and what requests may name files in; ``tmp_path`` itself is outside it."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("DATA_DIR", str(data))
    for name in ("LOCAL_DRIVE_ROOT", "DATA_ENCRYPTION_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY", "SERPER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return data


def run(block, *inside, **beside):
    return import_module(f"block_registry.{block}.block").run(**({"input": inside[0]} if inside else {}), **beside)


def refused(block, *inside, **beside):
    with pytest.raises(RuntimeError) as why:
        run(block, *inside, **beside)
    return str(why.value)


def picture(path, **save):
    from PIL import Image
    Image.effect_noise((120, 80), 60).save(path, **save)
    return path


# -- code, files, another's data ----------------------------------------------------------------------------------------


def reply(monkeypatch, content, finish="stop"):
    import httpx
    sent = []

    async def post(self, url, headers=None, json=None, **_):
        sent.append(json)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": finish}]}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setenv("KIMI_API_KEY", "stand-in")
    return sent


def test_capture_sends_no_file_that_is_no_image_and_none_outside_the_folder(folder, tmp_path, monkeypatch):
    sent = reply(monkeypatch, '{"raw_text": "x"}')
    (folder / "note.txt").write_text("password: hunter2")
    (folder / "note.png").write_text("password: hunter2")
    for path in (folder / "note.txt", folder / "note.png"):
        assert "not an image" in refused("capture", {"file_path": str(path)})
    outside = picture(tmp_path / "other.png")
    assert "outside the folder" in refused("capture", {"file_path": str(outside)})
    assert "outside the folder" in refused("capture", {"file_path": "../other.png"})
    assert not sent
    assert run("capture", {}, file_path=str(outside))["raw_text"] == "x", "the product's own file opens where it is"
    assert "beside the input" in refused("capture", {"image": "note.png"}, file_path=str(outside))


def test_capture_a_cut_reading_or_a_cut_file_is_no_success(folder, monkeypatch):
    whole = picture(folder / "a.jpg")
    reply(monkeypatch, '{"raw_text": "half a rea', "length")
    assert "cut at its length limit" in refused("capture", {"file_path": "a.jpg"})
    assert "cut at its length limit" in refused("capture", {"text": "long"}, action="structure")
    (folder / "cut.jpg").write_bytes(whole.read_bytes()[: whole.stat().st_size // 3])
    assert "cut" in refused("capture", {"file_path": "cut.jpg"})
    reply(monkeypatch, "I cannot read this.")
    assert "nothing was read" in refused("capture", {"file_path": "a.jpg"})
    reply(monkeypatch, '{"clean_text": "s"}')
    assert "first 10 of 5000" in run("capture", {"text": "x" * 5000}, action="structure", max_chars=10)["incomplete"]


TRACK_ERROR = "secret: [hunter2\nnext: {"


def test_program_engine_quotes_no_file(folder, tmp_path):
    (folder / "mine.yaml").write_text(TRACK_ERROR)
    (tmp_path / "other.yaml").write_text(TRACK_ERROR)
    for call in ({"input": {"operation": "load_track", "path": "mine.yaml"}},
                 {"input": {"operation": "load_track"}, "path": str(tmp_path / "other.yaml")}):
        answer = import_module("block_registry.program_engine.block").run(**call)
        assert answer["status"] == "error" and "hunter2" not in answer["result"] and "line" in answer["result"]
    answer = run("program_engine", {"operation": "load_track", "path": str(tmp_path / "other.yaml")})
    assert answer["status"] == "error" and "outside the folder" in answer["result"]
    assert "beside the input" in run("program_engine", {"operation": "restore", "text": "{}"}, operation="jury_prompt")["result"]


def test_async_processor_a_job_is_run_kept_and_only_what_the_product_allows(monkeypatch):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)  # a server lets in only the blocks it admitted
    done = run("async_processor", {"action": "dispatch", "args": {"a": "B", "b": "A"}}, task="clash_triage.clash_id")
    assert done["job_status"] == "completed" and "this call" in done["backend"]
    assert run("async_processor", {"action": "result", "job_id": done["job_id"]})["result"] == done["result"]
    asked = {"action": "dispatch", "task": "code.execute", "args": {"code": "print(1)"}, "allowed_tasks": ["code.execute"]}
    assert "allowed_tasks" in refused("async_processor", asked)
    assert "beside the input" in refused("async_processor", asked, task="config.get")
    failed = run("async_processor", {"action": "dispatch", "task": "offer_bidding.accept"}, allowed_tasks=["offer_bidding.accept"])
    assert failed["job_status"] == "failed" and run("async_processor", {"action": "list"})["count"] == 2
    assert "already" in refused("async_processor", {"action": "cancel", "job_id": done["job_id"]})


def test_inbound_webhook_the_products_secret_verifies_and_the_senders_does_not():
    mine, payload = {"erp": "whsec_mine"}, {"id": 7}
    signed = run("inbound_webhook", {"source": "erp", "payload": payload}, sources=mine, action="sign")["result"]["signature"]
    answer = run("inbound_webhook", {"source": "erp", "payload": payload, "signature": signed}, config={"sources": mine})
    assert answer["result"]["verified"] is True and "whsec_mine" not in json.dumps(answer)
    theirs = run("inbound_webhook", {"source": "erp", "payload": payload}, sources={"erp": "theirs"}, action="sign")["result"]["signature"]
    call = {"source": "erp", "payload": payload, "signature": theirs}
    assert "invalid_signature" in refused("inbound_webhook", call, sources=mine)
    assert "unknown source" in refused("inbound_webhook", {**call, "sources": {"erp": "theirs"}})
    assert "product's own action" in refused("inbound_webhook", {"action": "sign", "source": "erp", "payload": payload}, sources=mine)


# -- money ---------------------------------------------------------------------------------------------------------------


def test_payment_escrow_the_products_fee_exact_and_kept():
    held = run("payment_escrow", {"operation": "hold", "payment_id": "p", "amount": 100000}, platform_fee_rate=0.125, currency="AED")
    assert (held["platform_fee"], held["provider_net"], held["currency"]) == ("12500.00", "87500.00", "AED")
    quote = {"operation": "fee_quote", "amount": 100}
    assert run("payment_escrow", {**quote, "amount": 100000}, platform_fee_rate="0.004", currency="AED")["platform_fee"] == "400.00"
    assert "duplicate_hold" in refused("payment_escrow", {"operation": "hold", "payment_id": "p", "amount": 900}, platform_fee_rate=0.125, currency="AED")
    assert run("payment_escrow", {"operation": "status", "payment_id": "p"})["state"] == "held"
    for fee in (0, 0.5):
        assert "request's to change" in refused("payment_escrow", {**quote, "platform_fee_rate": fee}, platform_fee_rate=0.10, currency="AED")
    assert "none is assumed" in refused("payment_escrow", quote)
    assert "not the request's to add" in refused("payment_escrow", {**quote, "platform_fee_fixed": -50}, platform_fee_rate=0.10, currency="AED")


def test_payment_escrow_the_parts_add_up_and_a_release_is_made_once():
    run("payment_escrow", {"operation": "hold", "payment_id": "q", "amount": "100.00"}, platform_fee_rate="0.1001", currency="SAR")
    part = {"operation": "partial_release", "payment_id": "q", "amount": "33.33"}
    first = run("payment_escrow", part, release_id="r1")
    assert run("payment_escrow", part, release_id="r1")["idempotent"] is True
    second = run("payment_escrow", part, release_id="r2")
    assert "currency_mismatch" in refused("payment_escrow", {**part, "currency": "USD"})
    last = run("payment_escrow", {**part, "amount": "33.34"}, release_id="r3")
    assert sum(float(x["platform_fee"]) for x in (first, second, last)) == pytest.approx(10.01)


FARES = {"base_fare": 5, "per_km": "2.125", "per_min": 0, "currency": "AED"}


def test_pricing_surge_the_products_fares_and_cap():
    trip = {"distance_km": 10, "duration_min": 4}
    assert run("pricing_surge", trip, **FARES)["total"] == "26.25"
    capped = run("pricing_surge", {**trip, "demand_supply_ratio": 9}, **FARES, surge_tiers=[[3, 2], [1.2, "1.25"]], max_multiplier=1.00)
    assert (capped["total"], capped["currency"]) == ("26.25", "AED")
    assert "none is built in" in refused("pricing_surge", {**trip, "currency": "AED"})
    assert "request's to add" in refused("pricing_surge", {**trip, "max_multiplier": 1}, **FARES)
    assert "surge_tiers" in refused("pricing_surge", {**trip, "demand_supply_ratio": 9}, **FARES)


def contract(**more):
    return {"id": "c1", "customer": "k", "contract": "n", "start": "2026-01-01", "currency": "AED", "mrr": "100", **more}


def test_finance_import_a_record_is_taken_in_once():
    batch = {"operation": "ingest", "source_type": "crm_contract", "rows": [contract()]}
    assert run("finance_import", batch)["accepted"] == 1
    assert run("finance_import", batch)["already_ingested"] is True
    both = run("finance_import", {**batch, "rows": [contract(), contract(id="c2")]})
    assert (both["accepted"], both["duplicates"]) == (1, 1)
    assert run("finance_import", {**batch, "rows": [contract(mrr="999"), contract(id="c3")]})["changed"] == ["c1"]
    assert "nothing was taken in" in refused("finance_import", {**batch, "rows": [{"id": "z"}]})
    # rows without an id of their own are not taken for the rows of another batch that stood in their place
    line = {"entity_id": "e", "account_id": "a", "period": "2026-01", "currency": "AED", "net_amount": "1"}
    for amount in ("1", "2"):
        assert run("finance_import", {"operation": "ingest", "source_type": "gl", "rows": [{**line, "net_amount": amount}]})["accepted"] == 1


def test_finance_import_a_cut_file_says_so_and_another_folder_is_closed(folder, tmp_path):
    text = "id,customer,contract,start,currency,mrr\nc1,k,n,2026-01-01,AED,100\nc2,k,n,2026-0"
    (folder / "a.csv").write_text(text)
    (tmp_path / "b.csv").write_text(text)
    call = {"operation": "parse_file", "source_type": "crm_contract"}
    answer = run("finance_import", {**call, "file_path": "a.csv"})
    assert answer["stats"]["accepted_rows"] == 1 and "line 3 has 4 cells" in answer["incomplete"][0]
    assert "outside the folder" in refused("finance_import", {**call, "file_path": str(tmp_path / "b.csv")})
    from openpyxl import Workbook
    book = Workbook()
    book.active.append(list(contract()))
    book.active.append(list(contract().values()))
    book.create_sheet("2027")
    book.save(tmp_path / "c.xlsx")
    assert "2027" in run("finance_import", call, file_path=str(tmp_path / "c.xlsx"))["incomplete"][0]


def policy(number, **more):
    return {"policy_no": number, "producer_code": "a", "lob": "x", "period": "2026-01", **more}


def test_bordereaux_ingest_an_amount_keeps_its_currency():
    answer = run("bordereaux_ingest", {"rows": [policy("1", premium="1,000", currency="AED"), policy("2", premium="USD 1,000"),
                                                policy("3", **{"Premium (SAR)": "1000"}), policy("4", premium=1000)]})
    assert [r.get("currency") for r in answer["normalized_records"]] == ["AED", "USD", "SAR", None]
    assert answer["currency_not_stated"] == ["4"]
    assert run("bordereaux_ingest", [policy("1", premium=5)], currency="AED")["normalized_records"][0]["currency"] == "AED"
    assert "more than one currency" in refused("bordereaux_ingest", {"rows": [policy("1", premium="AED 5", commission="USD 1")]})
    assert "must be a number" in refused("bordereaux_ingest", {"rows": [policy("1", premium="1.000,50")]})
    assert "may be cut" in refused("bordereaux_ingest", "policy_no,producer_code,lob,period,premium,commission\n1,a,x,2026-01,5,1\n2,a,x,2026-01,5")


def test_portfolio_rollup_two_currencies_are_never_added():
    mixed = run("portfolio_rollup", {"properties": [{"id": 1, "value": 100, "currency": "AED"}, {"id": 2, "value": 100, "currency": "USD"}, {"id": 3}]})
    assert mixed["total_value"] is None and mixed["count"] == 2 and mixed["without_value"] == [3]
    assert mixed["by_currency"]["AED"]["total_value"] == 100
    one = run("portfolio_rollup", [{"id": 1, "value": 100}, {"id": 2, "value": 50, "currency": "aed"}], currency="AED")
    assert (one["total_value"], one["currency"]) == (150, "AED")
    assert run("portfolio_rollup", {"properties": [{"value": 1}, {"value": 1, "currency": "AED"}]})["total_value"] is None


def test_offer_bidding_an_offer_is_kept_with_its_currency():
    placed = run("offer_bidding", {"task_id": "t", "provider_id": "p1", "amount": 100, "currency": "AED", "customer_id": "k"})
    assert run("offer_bidding", {"operation": "status", "offer_id": placed["offer_id"]})["currency"] == "AED"
    assert "beside the input" in refused("offer_bidding", {"task_id": "t", "provider_id": "p2", "amount": 1}, provider_id="p1", amount=100)
    assert "already_open" in refused("offer_bidding", {"task_id": "t", "provider_id": "p1", "amount": 1, "currency": "AED"})
    assert "not_the_customer" in refused("offer_bidding", {"operation": "accept", "offer_id": placed["offer_id"], "customer_id": "other"})
    assert "exceeds_limit" in refused("offer_bidding", {"task_id": "t", "provider_id": "p3", "amount": 11}, max_offer_amount=10)
    run("offer_bidding", {"task_id": "t", "provider_id": "p4", "amount": 90, "currency": "JPY"})
    assert "not ranked against each other" in refused("offer_bidding", {"operation": "rank", "task_id": "t"})


RFM = {"r_thresholds": [30, 90], "f_thresholds": [5, 2], "m_thresholds": [5000, 1500], "currency": "USD"}


def test_guest_rfm_segmentation_the_products_thresholds_in_their_currency():
    guest = {"recency_days": 3, "frequency": 9, "monetary": 6000}
    assert run("guest_rfm_segmentation", guest, **RFM)["segment"] == "champions"
    for code in ("JPY", "AED"):
        why = refused("guest_rfm_segmentation", {"action": "batch", "guests": [{**guest, "currency": code}]}, **RFM)
        assert code in why and "not compared" in why
    assert "none is built in" in refused("guest_rfm_segmentation", guest)
    assert "request's to change" in refused("guest_rfm_segmentation", {**guest, "m_thresholds": [1, 0]}, **RFM)


# -- kept from call to call ---------------------------------------------------------------------------------------------


def test_geolocation_tracking_positions_and_zones_are_kept():
    run("geolocation_tracking", {"operation": "define_zone", "zone_id": "z", "lat": 25.0, "lng": 55.0, "radius_m": 100})
    assert run("geolocation_tracking", {"entity_id": "e", "lat": 25.0, "lng": 55.0, "seq": 1})["zone_events"][0]["event"] == "enter"
    assert run("geolocation_tracking", {"entity_id": "e", "lat": 26.0, "lng": 55.0, "seq": 2})["zone_events"][0]["event"] == "exit"
    assert run("geolocation_tracking", {"operation": "distance_traveled", "entity_id": "e"})["distance_km"] == pytest.approx(111.19, abs=0.1)
    assert "no_positions_yet" in refused("geolocation_tracking", {"operation": "distance_traveled", "entity_id": "nobody"})


def test_documentation_docs_and_examples_are_kept():
    run("documentation", {"action": "add_example", "block_id": "b", "code": "x = 1"})
    assert run("documentation", {"block_id": "b"}, action="get_examples")["total"] == 1
    source = 'class A:\n    """Reads tides."""\n    def go(self):\n        """Goes."""\n'
    assert "# B Block" in run("documentation", {"action": "generate_docs", "block_id": "b", "source_code": source})["markdown"]
    assert run("documentation", {"action": "search_docs", "query": "tides"})["count"] == 1
    assert "source_code required" in refused("documentation", {"action": "generate_docs", "block_id": "b"})
    compile(run("documentation", {"action": "create_playground", "block_id": "pdf"})["code"], "example", "exec")


def test_microsoft_365_a_connection_is_kept_and_its_token_is_not_in_the_open(folder, monkeypatch):
    from cryptography.fernet import Fernet
    from app.blocks import microsoft_365
    seen = []

    class Answer:
        content = b"{}"
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: {"id": "me"})

    monkeypatch.setattr(microsoft_365.requests, "get", lambda url, headers=None, timeout=None: seen.append(headers["Authorization"]) or Answer())
    new = {"action": "create_connection", "organization_id": "o1", "access_token": "tok-1", "token_expires_at": "2099-01-01T00:00:00Z"}
    first = run("microsoft_365", {**new, "connection_id": "c1"})
    assert "not set" in first["connection"]["tokens_kept"] and "tok-1" not in json.dumps(first)
    assert run("microsoft_365", {"action": "get_connection", "connection_id": "c1"})["connection"]["organization_id"] == "o1"
    ask = {"action": "get_user_profile", "connection_id": "c1"}
    assert "no usable access token" in refused("microsoft_365", ask)
    assert run("microsoft_365", ask, access_token="tok-2")["profile"] == {"id": "me"}
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    run("microsoft_365", {**new, "connection_id": "c2"})
    run("microsoft_365", {**ask, "connection_id": "c2"})
    assert seen == ["Bearer tok-2", "Bearer tok-1"]
    assert "not found" in refused("microsoft_365", {**ask, "connection_id": "c2"}, organization_id="o2")
    assert b"tok-1" not in b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())


def test_zone_arbitration_what_is_committed_is_kept():
    def zones(*named):
        return {"clash_id": "c", "has_proposal": True, "zones": [{"zone_key": k, "verdict": v} for k, v in named]}

    run("zone_arbitration", zones(("a", "pass"), ("b", "pass")))
    assert run("zone_arbitration", {"action": "committed"})["count"] == 1
    assert "named twice" in refused("zone_arbitration", zones(("a", "pass"), ("a", "pass")))
    monitors = zones(("a", "fail"), ("b", "pass"))["zones"]
    assert "beside the input" in refused("zone_arbitration", zones(("a", "pass"), ("b", "pass")), zones=monitors)
    assert run("zone_arbitration", action="committed")["count"] == 1


def test_vector_search_a_collection_is_kept_with_its_ids_and_lists_whole():
    pytest.importorskip("sklearn")
    texts = [f"text number {i}" for i in range(120)]
    run("vector_search", {"documents": texts, "ids": [f"id{i}" for i in range(120)]}, operation="add", collection="acme")
    listed = run("vector_search", {"operation": "list", "n_results": 500}, collection="acme")
    assert (listed["returned"], listed["total"], listed["documents"][0]["id"]) == (120, 120, "id119")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from block_registry.vector_search.block import run; "
            "print(run(input={'operation': 'count', 'collection': 'acme'})['count'])")
    out = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, cwd=ROOT)
    assert out.stdout.strip() == "120", out.stderr[-500:]
    assert run("vector_search", {"documents": ["new words"], "ids": ["id5"]}, operation="add", collection="acme")["replaced"] == ["id5"]
    assert "beside the input" in refused("vector_search", {"query": "text", "collection": "rival"}, collection="acme")
    run("vector_search", ["other"], operation="add", collection="rival")
    assert run("vector_search", {"operation": "list_collections"}, collection="acme")["collections"] == ["acme"]


# -- whole, or what is missing is said -----------------------------------------------------------------------------------


def pages(count, chars=2500):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    for i in range(1, count + 1):
        text = "\n".join([f"page {i} begins"] + ["word " * 12] * (chars // 60) + [f"page {i} ends"])
        doc.new_page().insert_text((20, 30), text, fontsize=6)
    return doc


def test_pdf_the_whole_text_or_what_is_missing(folder, tmp_path):
    data = pages(130).tobytes()
    (folder / "long.pdf").write_bytes(data)
    answer = run("pdf", {"file_path": "long.pdf"})
    assert "page 130 ends" in answer["text"] and answer["total_chars"] == len(answer["text"]) > 200000 and "incomplete" not in answer
    short = run("pdf", {"file_path": "long.pdf", "max_chars": 1000})
    assert len(short["text"]) == 1000 and "first 1000 of" in short["incomplete"]
    (folder / "half.pdf").write_bytes(data[: len(data) // 2])
    assert "cut" in refused("pdf", {"file_path": "half.pdf", "allow_partial": True})
    (tmp_path / "other.pdf").write_bytes(pages(1).tobytes())
    assert "outside the folder" in refused("pdf", {"file_path": str(tmp_path / "other.pdf")})
    assert run("pdf", {}, file_path=str(tmp_path / "other.pdf"))["pages"] == 1
    for named in ({"file_path": "long.pdf"}, {"path": "long.pdf"}, "long.pdf"):
        assert "beside the input" in refused("pdf", named, file_path=str(tmp_path / "other.pdf"))


def test_pdf_a_page_without_text_is_named_and_a_sheet_keeps_its_currency(folder):
    doc = pages(3)
    doc.new_page()
    doc.save(folder / "blank.pdf")
    answer = run("pdf", {"file_path": "blank.pdf"})
    assert answer["pages_without_text"] == [4] and "1 of 4 pages" in answer["incomplete"]
    from openpyxl import Workbook
    book = Workbook()
    for value, shown in ((100, '"AED" #,##0.00'), (200, "#,##0 [$SAR]"), (0.155, "0.0%"), (7, "General")):
        book.active.append([value])
        book.active.cell(book.active.max_row, 1).number_format = shown
    book.save(folder / "a.xlsx")
    assert run("pdf", {"file_path": "a.xlsx"})["text"].splitlines()[1:] == ["AED 100", "200 SAR", "15.5%", "7"]


def test_pdf_reads_the_tables_of_a_word_file(folder):
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_paragraph("before")
    table = doc.add_table(1, 2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Rate", "AED 40"
    doc.add_paragraph("after")
    doc.save(folder / "a.docx")
    assert run("pdf", {"file_path": "a.docx"})["text"] == "before\nRate\tAED 40\nafter"


def test_image_every_page_is_read_and_a_cut_picture_is_refused(folder, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PIL import Image
    read = []
    stand_in = SimpleNamespace(image_to_string=lambda page: read.append(page.size) or f"text {len(read)}",
                               image_to_data=lambda page, output_type: {"conf": [90]}, Output=SimpleNamespace(DICT="dict"))
    monkeypatch.setitem(sys.modules, "pytesseract", stand_in)
    sheets = [Image.new("L", (50 + i, 40)) for i in range(3)]
    sheets[0].save(folder / "three.tiff", save_all=True, append_images=sheets[1:])
    answer = run("image", {"file_path": "three.tiff", "operation": "extract_text"})
    assert answer["pages"] == 3 and all(f"text {i}" in answer["extracted_text"] for i in (1, 2, 3))
    assert "page 1 of 3" in run("image", {"file_path": "three.tiff"}, operation="metadata")["incomplete"]
    whole = picture(folder / "a.jpg").read_bytes()
    (folder / "cut.jpg").write_bytes(whole[: len(whole) // 3])
    for operation in ("metadata", "analyze", "extract_text"):
        assert "cut" in refused("image", {"file_path": "cut.jpg"}, operation=operation)
    assert "outside the folder" in refused("image", {"file_path": str(picture(tmp_path / "b.png"))})
    assert "beside the input" in refused("image", {"path": "a.jpg"}, file_path=str(tmp_path / "b.png"))


def test_voice_the_whole_text_is_spoken_in_the_language_asked(folder, monkeypatch):
    from app.blocks import voice
    spoken = []
    monkeypatch.setattr(voice, "_tts_sync", lambda text, lang: spoken.append((len(text), lang)) or (b"x", "mp3"))
    monkeypatch.setattr(voice, "_stt_sync", lambda path, lang=None: spoken.append((Path(path).name, lang)) or "heard")
    assert run("voice", {"text": "a" * 5000, "lang": "ar"})["chars"] == 5000
    assert "not supported" in refused("voice", {"text": "hello"}, language="xx")
    with wave.open(str(folder / "a.wav"), "wb") as sound:
        sound.setnchannels(1), sound.setsampwidth(2), sound.setframerate(8000)
        sound.writeframes(struct.pack("<h", 0) * 16000)
    assert run("voice", {"file_path": "a.wav", "language": "ar"}, operation="stt")["text"] == "heard"
    (folder / "cut.wav").write_bytes((folder / "a.wav").read_bytes()[:16000])
    assert "of 2.0 seconds" in refused("voice", {"file_path": "cut.wav"}, operation="stt")
    assert spoken == [(5000, "ar"), ("a.wav", "ar")]


def test_search_the_products_query_and_the_number_asked(monkeypatch):
    from app.blocks import search
    asked = []

    async def found(query, num, engines, sent_to):
        asked.append((query, num))
        sent_to.append(engines[0])
        return []

    monkeypatch.setattr(search, "_search_engines", found)
    assert run("search", {"query": "q", "num_results": 3})["asked"] == 3
    assert "beside the input" in refused("search", {"text": "theirs"}, query="ours")
    assert "from 1 to 20" in refused("search", "q", num_results=50)
    assert run("search", {}, query="ours")["query"] == "ours" and asked == [("q", 3), ("ours", 10)]


def finding(a, b, **more):
    return {"kind": "clash", "element_a": a, "element_b": b, "category_a": a, "category_b": b, **more}


def test_clash_triage_an_overlap_is_measured_in_millimetres_and_json_is_read(tmp_path):
    near = finding("A", "B", kind="clearance", distance_m=0.045, required_clearance_m=0.05)
    cube = finding("C", "D", penetration_volume_m3=0.001)
    answer = run("clash_triage", {"findings": [near, cube, finding("E", "F", kind="unjudged")]})
    assert [(q["element_a"], q["severity_mm"]) for q in answer["queue"]] == [("C", 100.0), ("A", pytest.approx(5.0))]
    assert answer["unjudged"] == ["E::F"]
    unknown = run("clash_triage", [near, cube, finding("G", "H")])["queue"][0]
    assert (unknown["element_a"], unknown["severity_mm"]) == ("G", None)
    assert "finding 1" in refused("clash_triage", {"findings": [{"kind": "clash"}]})
    (tmp_path / "p.csv").write_text("zone,planned_install_date\nz,2026-01-01\n")
    assert "outside the folder" in refused("clash_triage", {"action": "programme", "csv_path": str(tmp_path / "p.csv")})
    assert run("clash_triage", {"action": "programme"}, csv_path=str(tmp_path / "p.csv")) == {"z": "2026-01-01"}


@pytest.mark.parametrize("block,kind,text,expected", [
    ("automotive_v2", "mileage", "Odometer 45,000 miles, then 45,000 km and 1,145,000 km.", [("45,000", "miles"), ("45,000", "km"), ("1,145,000", "km")]),
    ("manufacturing_v2", "quantities", "Ship 12 kg and 12 meters, 1,250 pcs, 12.5 kg.", [("12", "kg"), ("12", "meters"), ("1,250", "pcs"), ("12.5", "kg")]),
    ("education_v2", "credit_hours", "She has 30 quarter hours and 30 semester hours.", [("30", "quarter hours"), ("30", "semester hours")]),
])
def test_v2_a_quantity_keeps_its_unit(block, kind, text, expected):
    assert [(e["value"], e["unit"]) for e in run(block, {"text": text})["entities"][kind]] == expected


@pytest.mark.parametrize("block,kind,text", [
    ("education_v2", "student_ids", "Student ID {}"), ("automotive_v2", "parts_numbers", "Part number {}"), ("manufacturing_v2", "batch_numbers", "Batch {}"),
])
def test_v2_no_entry_is_left_out_and_no_rule_stays_for_the_next_caller(block, kind, text):
    document = ".\n".join(text.format(700000 + i) for i in range(80)) + "."
    rule = [{"id": "mine", "type": "keyword", "pattern": "700001"}]
    first = run(block, {"text": document}, custom_rules=rule)
    assert len(first["entities"][kind]) == 80 and first["custom_rule_hits"][0]["rule_id"] == "mine"
    assert run(block, {"text": document})["custom_rule_hits"] == []


def test_v2_a_counted_word_comes_with_its_sentence():
    said = run("automotive_v2", {"text": "All is well. There was no missed recall this year."})["metadata"]["risk_words_said"]
    assert {"word": "missed recall", "sentence": "There was no missed recall this year."} in said
