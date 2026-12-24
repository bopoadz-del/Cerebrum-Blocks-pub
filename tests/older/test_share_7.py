"""Kernels of the universal kit, and the containers of nine kits: each fault a lane showed, and an unlike one of its kind.

The kernels are no blocks and have no adapter; they are called the way a product calls them. The PostgreSQL cases need a
database (DATABASE_URL, as CI has it) and are skipped without one.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import sqlite3
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from block_store.kits.universal_kernel.wave1.audit_evidence import AuditIntegrityError, AuditLog, verify_chain
from block_store.kits.universal_kernel.wave1.provenance_verification import ProvenanceMismatch, build_provenance, sha256_of_file, verify_kit
from block_store.kits.universal_kernel.wave1.rate_limit_guard import RateLimiter, RateLimitError, RedisBackend
from block_store.kits.universal_kernel.wave2.document_parsing import parse
from block_store.kits.universal_kernel.wave2.durable_jobs import JobStateError, PostgresJobStore
from block_store.kits.universal_kernel.wave2.secure_ingestion import IngestionRejected, IngestionRequest, validate
from block_store.kits.universal_kernel.wave2.vector_store import Chunk, PgvectorStore, VectorStore, VectorStoreError
from block_store.kits.universal_kernel.wave3.billing_entitlement import Entitlement, EntitlementError, EntitlementExceeded, EntitlementLedger
from block_store.kits.universal_kernel.wave3.notification_mailer import Message, NotificationError, NotificationMailer
from block_store.kits.universal_kernel.wave3.xlsx_export import XLSXExportError, export_table
from block_store.kits.universal_kernel.wave4.approval_action import (
    ApprovalDeniedError, ApprovalStore, approve, consume_approval, get_status, request_approval,
)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
NOBODY = "postgresql://nobody@127.0.0.1:1/none"


@pytest.fixture(autouse=True)
def _own_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


# ------------------------------------------------------------------ audit_evidence
def _chain(n):
    log = AuditLog()
    for i in range(n):
        log.record("step", {"id": "p"}, {"tenant_id": "t"}, f"a{i}", "success")
    return log


def test_audit_evidence_a_cut_chain_is_not_whole():
    log = _chain(4)
    assert verify_chain(log.records(), **log.head()) is True
    for cut in (log.records()[:2], []):
        with pytest.raises(AuditIntegrityError, match="not whole"):
            verify_chain(cut, **log.head())
        with pytest.raises(AuditIntegrityError, match="cannot be told"):
            verify_chain(cut)


def test_audit_evidence_many_writers_make_one_chain():
    log = AuditLog()
    with ThreadPoolExecutor(8) as many:
        list(many.map(lambda i: log.record("step", {"id": i}, {}, "a", "success"), range(400)))
    assert verify_chain(log.records(), count=400) is True


# --------------------------------------------------------- provenance_verification
def _kit(folder):
    folder.mkdir(parents=True)
    (folder / "code.py").write_text("x = 1", encoding="utf-8")
    return build_provenance(folder)


def test_provenance_nothing_outside_the_kit_is_vouched_for(tmp_path):
    _kit(tmp_path / "kit")
    (tmp_path / "outside.txt").write_text("not the kit's", encoding="utf-8")
    path = tmp_path / "kit" / "provenance.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for name in ("../outside.txt", str(tmp_path / "outside.txt")):
        # hashed as the manifest's own maker would: only the name is wrong
        from block_store.kits.universal_kernel.wave1.provenance_verification.code import _root_hash

        files = {**manifest["files"], name: sha256_of_file(tmp_path / "outside.txt")}
        wrong = {k: v for k, v in manifest.items() if k != "ignored"}
        path.write_text(json.dumps({**wrong, "files": files, "root_hash": _root_hash(files)}), encoding="utf-8")
        with pytest.raises(ProvenanceMismatch, match="missing file"):
            verify_kit(path)


def test_provenance_an_added_file_is_seen(tmp_path):
    kept = _kit(tmp_path / "kit")["root_hash"]
    path = tmp_path / "kit" / "provenance.json"
    assert verify_kit(path, root_hash=kept) is True
    (tmp_path / "kit" / "sub").mkdir()
    (tmp_path / "kit" / "sub" / "provenance.json").write_text("{}", encoding="utf-8")  # the manifest's name, in another folder
    with pytest.raises(ProvenanceMismatch, match="sub/provenance.json"):
        verify_kit(path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**manifest, "ignored": [*manifest["ignored"], "sub"]}), encoding="utf-8")
    with pytest.raises(ProvenanceMismatch, match="root hash"):
        verify_kit(path)
    build_provenance(tmp_path / "kit")  # made anew over the changed kit: only the hash kept apart tells
    with pytest.raises(ProvenanceMismatch, match="root hash"):
        verify_kit(path, root_hash=kept)


def test_provenance_the_folder_above_the_kit_ignores_nothing(tmp_path):
    kit = tmp_path / "node_modules" / "kit"
    assert list(_kit(kit)["files"]) == ["code.py"]
    (kit / "code.py").write_text("x = 2", encoding="utf-8")
    with pytest.raises(ProvenanceMismatch, match="digest"):
        verify_kit(kit / "provenance.json")
    (tmp_path / "empty").mkdir()
    with pytest.raises(ProvenanceMismatch, match="no file"):
        build_provenance(tmp_path / "empty")


# ---------------------------------------------------------------- rate_limit_guard
def test_rate_limit_an_address_is_used_or_refused(monkeypatch):
    with pytest.raises(RateLimitError):
        RateLimiter(redis_url="localhost:6379")
    monkeypatch.setenv("RATE_LIMIT_REDIS_URL", "cache.internal")
    with pytest.raises(RateLimitError):
        RateLimiter()
    monkeypatch.delenv("RATE_LIMIT_REDIS_URL")
    assert RateLimiter().record_and_check("u", "read")["counted_in"] == "this process only"


def test_rate_limit_one_limit_does_not_touch_another():
    limiter = RateLimiter()
    assert limiter.record_and_check("a:b", "c", 60, 1)["allowed"] is True
    assert limiter.record_and_check("a", "b:c", 60, 1)["allowed"] is True, "another identity, another action"
    backend = limiter._backend
    assert backend.record_and_check("u", "read", 86400, 1, now=1000.0)["allowed"] is True
    assert backend.record_and_check("u", "read", 1, 5, now=1010.0)["allowed"] is True
    assert backend.record_and_check("u", "read", 86400, 1, now=1020.0)["allowed"] is False, "the short window emptied the long one"


def test_rate_limit_two_servers_on_one_redis(monkeypatch):
    fakeredis = pytest.importorskip("fakeredis")
    pytest.importorskip("lupa")
    import redis

    server = fakeredis.FakeServer()
    monkeypatch.setattr(redis, "from_url", lambda url, **kw: fakeredis.FakeRedis(server=server, **kw))
    one, other = RedisBackend("redis://x"), RedisBackend("redis://x")
    said = [b.record_and_check("u", "read", 60, 2, now=1000.0)["allowed"] for b in (one, other, one)]
    assert said == [True, True, False], "two requests of one moment are two"
    one.reset()
    assert other.record_and_check("u", "read", 60, 2, now=1000.0)["allowed"] is True


# ---------------------------------------------------------------- document_parsing
def _pdf(*pages):
    """A PDF whose pages show the given texts; None is a page without any."""
    parts = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET" if text else "0 0 100 100 re f"
        parts.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        parts.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(parts)} 0 R /Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(parts)} 0 R")
    parts[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, places = "%PDF-1.4\n", []
    for number, part in enumerate(parts, start=1):
        places.append(len(out))
        out += f"{number} 0 obj\n{part}\nendobj\n"
    table = len(out)
    out += f"xref\n0 {len(parts) + 1}\n0000000000 65535 f \n" + "".join(f"{place:010d} 00000 n \n" for place in places)
    return (out + f"trailer\n<< /Size {len(parts) + 1} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF").encode()


def test_document_parsing_a_page_without_text_is_told():
    pytest.importorskip("pypdf")
    doc = parse(_pdf("first", None, "third"), "application/pdf", "a.pdf")
    assert (doc.metadata["page_count"], doc.metadata["pages_without_text"], doc.honesty) == (3, [2], "partial")
    assert "first" in doc.pages[0] and doc.pages[1] == "" and "third" in doc.pages[2] and "1 of 3" in doc.metadata["missing"][0]
    assert parse(_pdf(None), "application/pdf", "scan.pdf").honesty == "no_text"
    assert parse(_pdf("a", "b"), "application/pdf", "b.pdf").honesty == "parsed"
    with pytest.raises(Exception):
        parse(_pdf("a", "b")[:-200], "application/pdf", "b.pdf")
    changed_then_cut = _pdf("a", "b") + b"\n9 0 obj\n" + b"x" * 2000
    assert any("cut" in m for m in parse(changed_then_cut, "application/pdf", "b.pdf").metadata["missing"])


@pytest.mark.parametrize("content, said", [
    (b"name,age\nAnn,30\nBo", "row 3"),
    (b'name,note\nAnn,"a long no', "not closed"),
    ("name,town\nAnn,Köln\n".encode("latin-1"), "not UTF-8"),
])
def test_document_parsing_a_damaged_csv_is_not_whole(content, said):
    doc = parse(content, "text/csv", "a.csv")
    assert doc.honesty == "partial" and any(said in m for m in doc.metadata["missing"])


def test_document_parsing_whole_tables_stay_whole():
    doc = parse(b'item,price\nbolt,"1,000"\n', "text/csv", "a.csv")
    assert doc.honesty == "parsed" and next(csv.reader(io.StringIO(doc.text.splitlines()[1]), skipinitialspace=True)) == ["bolt", "1,000"]
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["item", "total"])
    book.active.append(["bolt", "=2*3"])
    book.create_sheet("Terms").append(["Valid for 30 days"])
    out = io.BytesIO()
    book.save(out)
    doc = parse(out.getvalue(), XLSX, "a.xlsx")
    assert doc.honesty == "partial" and "Sheet!B2" in doc.metadata["missing"][0] and "total==2*3" in doc.text and "Valid for 30 days" in doc.text


# ---------------------------------------------------------------- secure_ingestion
def _sent(name, content, **more):
    return IngestionRequest(filename=name, content_bytes=content, claimed_mime="", tenant_id="t", project_id="p", **more)


def test_secure_ingestion_a_cut_file_is_refused():
    table = export_table(["a", "b"], [[i, "text"] for i in range(200)])
    whole = {"a.json": json.dumps({"rows": list(range(50))}).encode(), "a.pdf": _pdf("one", "two"), "a.xlsx": table, "a.docx": table}
    for name, content in whole.items():
        assert validate(_sent(name, content)).whole is True
        for part in (len(content) // 2, len(content) - 30):
            with pytest.raises(IngestionRejected, match="cut"):
                validate(_sent(name, content[:part]))


def test_secure_ingestion_what_cannot_be_told_is_said():
    for name in ("a.csv", "a.txt", "a.png"):
        answer = validate(_sent(name, b"\x89PNG half,a"))
        assert answer.whole is None and any("whole cannot be told" in w for w in answer.warnings)
        assert validate(_sent(name, b"\x89PNG half,a", expected_size=11)).whole is True
        for wrong in ({"expected_size": 12}, {"expected_digest": "0" * 64}):
            with pytest.raises(IngestionRejected):
                validate(_sent(name, b"\x89PNG half,a", **wrong))


# --------------------------------------------------- durable_jobs and vector_store
def test_a_database_that_does_not_answer_makes_no_store():
    with pytest.raises(RuntimeError):
        PostgresJobStore(NOBODY)
    with pytest.raises(VectorStoreError):
        PgvectorStore(NOBODY)


def _database():
    address = os.getenv("DATABASE_URL")
    try:
        import psycopg

        psycopg.connect(address or NOBODY, connect_timeout=5).close()
    except Exception:
        pytest.skip("no PostgreSQL at DATABASE_URL")
    return address


def test_durable_jobs_another_store_knows_the_job():
    address, key = _database(), os.urandom(8).hex()
    one, other = PostgresJobStore(address), PostgresJobStore(address)
    job = one.enqueue("m", {"n": 1}, priority=2_000_000_000, idempotency_key=key)
    assert other.get(job.id) == job and other.enqueue("m", {"n": 2}, idempotency_key=key).id == job.id
    others = [one.enqueue("m", {"n": n}, priority=1_999_999_999).id for n in range(8)]
    with ThreadPoolExecutor(4) as many:
        claimed = list(many.map(lambda i: (one, other)[i % 2].claim_next(f"w{i}"), range(9)))
    assert {c.id for c in claimed} == {job.id, *others}, "each job went to one worker"
    assert other.complete(job.id, {"sum": 3}).status == "completed" and one.get(job.id).result == {"sum": 3}
    with pytest.raises(JobStateError, match="terminal"):
        one.cancel(job.id)
    for id_ in others:
        assert one.fail(id_, "stopped").error == "stopped"


def test_vector_store_two_names_are_two_names():
    stores = [VectorStore()]
    if os.getenv("DATABASE_URL"):
        stores.append(PgvectorStore(_database()))
    for store in stores:
        store.upsert("a:b", "c", [Chunk("1", "theirs", [1.0, 0.0], {"tag": "x"}), Chunk("2", "none", [0.0, 0.0])])
        assert store.search("a", "b:c", [1.0, 0.0]) == [] and store.count("a", "b:c") == 0
        assert [(r.chunk.text, round(r.score, 6)) for r in store.search("a:b", "c", [1.0, 0.0])] == [("theirs", 1.0), ("none", 0.0)]
        assert [r.chunk.id for r in store.search("a:b", "c", [1.0, 0.0], filters={"tag": "x"})] == ["1"]
        with pytest.raises(VectorStoreError):
            store.search("a:b", "c", [1.0, 0.0, 0.0])


def test_vector_store_another_store_knows_the_chunk():
    address = _database()
    PgvectorStore(address).upsert("keep", "p", [Chunk("1", "old", [1.0, 0.5]), Chunk("1", "kept", [1.0, 0.5], {"page": 3})])
    other = PgvectorStore(address)
    assert [r.chunk for r in other.search("keep", "p", [1.0, 0.5])] == [Chunk("1", "kept", [1.0, 0.5], {"page": 3})]
    other.clear("keep", "p")
    assert PgvectorStore(address).count("keep", "p") == 0


# --------------------------------------------- billing_entitlement, approval_action
class Shelf:
    """A product's persistence: one dict, no transaction."""

    def __init__(self):
        self.there = {}

    def save(self, record):
        if isinstance(record, dict):
            self.there[record["token"]] = json.dumps(record)
        else:
            self.there[record.principal_id, record.feature] = Entitlement(record.principal_id, record.feature, record.quota, record.used)

    def load(self, *key):
        found = self.there.get(key if len(key) > 1 else key[0])
        return json.loads(found) if isinstance(found, str) else found and Entitlement(found.principal_id, found.feature, found.quota, found.used)


class File(Shelf):
    """A product's persistence that several processes share: a connection for each, as each process has."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=20)
        self.db.execute("CREATE TABLE IF NOT EXISTS kept (name TEXT PRIMARY KEY, is_ TEXT)")
        self.asked = 0

    @contextmanager
    def transaction(self):
        self.asked += 1
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def save(self, record):
        name, value = (record["token"], record) if isinstance(record, dict) else (f"{record.principal_id} {record.feature}", [record.quota, record.used])
        self.db.execute("INSERT OR REPLACE INTO kept VALUES (?, ?)", (name, json.dumps(value)))

    def load(self, *key):
        row = self.db.execute("SELECT is_ FROM kept WHERE name = ?", (" ".join(key),)).fetchone()
        value = row and json.loads(row[0])
        return Entitlement(*key, *value) if isinstance(value, list) else value


def test_billing_two_ledgers_share_one_quota(tmp_path):
    for shelf in (Shelf(), File(tmp_path / "kept.db")):
        one, other = EntitlementLedger(shelf), EntitlementLedger(shelf)
        one.set(Entitlement("p", "f", quota=10))
        assert other.check_entitlement("p", "f", 8)["allowed"] is True
        assert one.record_usage("p", "f", 8)["remaining"] == 2
        with pytest.raises(EntitlementExceeded):
            other.record_usage("p", "f", 8)
        assert shelf.load("p", "f").used == 8 and other.check_entitlement("p", "f")["remaining"] == 2
    assert shelf.asked, "the persistence's own transaction holds between processes"


def test_billing_many_spenders_never_pass_the_quota(tmp_path):
    EntitlementLedger(File(tmp_path / "kept.db")).set(Entitlement("p", "f", quota=10))
    ledgers = [EntitlementLedger(File(tmp_path / "kept.db")) for _ in range(4)]

    def spend(i):
        try:
            return ledgers[i % 4].record_usage("p", "f", 1)["recorded"]
        except EntitlementExceeded:
            return 0

    with ThreadPoolExecutor(8) as many:
        assert sum(many.map(spend, range(40))) == 10
    assert ledgers[0].get("p", "f").used == 10


def test_billing_what_it_cannot_do_it_says():
    with pytest.raises(EntitlementError, match="load"):
        EntitlementLedger(type("OnlySaves", (), {"save": lambda self, e: None})())
    ledger = EntitlementLedger()
    ledger.set(Entitlement("a:b", "c", quota=5))
    assert ledger.check_entitlement("a", "b:c")["reason"] == "entitlement not found"
    assert "memory" in ledger.record_usage("a:b", "c")["kept"]
    ledger = EntitlementLedger(Shelf())
    ledger.set(Entitlement("p", "f", quota=5))
    assert "no transaction()" in ledger.record_usage("p", "f")["kept"]


def test_approval_a_new_store_knows_the_approval(tmp_path):
    for shelf, among in ((Shelf(), "within this process"), (File(tmp_path / "kept.db"), "for every process on the persistence")):
        token = request_approval("pay", "ann", {"tenant_id": "t"}, {"amount": "10 USD"}, required_approvers=2, store=ApprovalStore(shelf))
        approve(token, "bob", store=ApprovalStore(shelf))
        with pytest.raises(ApprovalDeniedError, match="already approved"):
            approve(token, "bob", store=ApprovalStore(shelf))
        with pytest.raises(ApprovalDeniedError, match="not been approved"):
            consume_approval(token, "pay", store=ApprovalStore(shelf))
        approve(token, "cy", store=ApprovalStore(shelf))
        first, second = ApprovalStore(shelf), ApprovalStore(shelf)
        assert get_status(token, store=second)["status"] == "approved"
        answer = consume_approval(token, "pay", store=first)
        assert (answer["payload"], answer["single_use"]) == ({"amount": "10 USD"}, among)
        with pytest.raises(ApprovalDeniedError, match="already consumed"):
            consume_approval(token, "pay", store=second)


def test_approval_is_consumed_once_however_many_ask(tmp_path):
    token = request_approval("pay", "ann", {}, {}, store=ApprovalStore(File(tmp_path / "kept.db")))
    approve(token, "bob", store=ApprovalStore(File(tmp_path / "kept.db")))

    def take(_):
        try:
            return consume_approval(token, "pay", store=ApprovalStore(File(tmp_path / "kept.db")))["consumed"]
        except ApprovalDeniedError:
            return False

    with ThreadPoolExecutor(6) as many:
        assert sum(many.map(take, range(12))) == 1
    with pytest.raises(ValueError, match="load"):
        ApprovalStore(type("OnlySaves", (), {"save": lambda self, r: None})())


# ------------------------------------------------------------- notification_mailer
class Post:
    def __init__(self, answer=None):
        self.sent, self.answer = [], answer

    def deliver(self, message):
        self.sent.append(message)
        return self.answer


def test_mailer_there_is_no_queue(monkeypatch):
    for name in ("SMTP_HOST", "WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    for channel in ("sms", "email", "webhook", "slack"):
        answer = NotificationMailer().send(Message("+100", channel, body="x"))
        assert (answer["sent"], answer["queued"]) == (False, False) and "not kept" in answer["reason"]
    post = Post({"sent": True})
    assert NotificationMailer(transport=post).send(Message("+100", "sms", body="x"))["sent"] is True and len(post.sent) == 1
    with pytest.raises(NotificationError, match="whether"):
        NotificationMailer(transport=Post()).send(Message("+100", "sms"))


def test_mailer_the_product_says_where_a_webhook_goes():
    post = Post({"sent": True})
    mailer = NotificationMailer(webhook_url="https://ours.example/hook", transport=post)
    for channel in ("webhook", "slack"):
        with pytest.raises(NotificationError, match="another address"):
            mailer.send(Message("https://theirs.example/hook", channel))
        mailer.send(Message("", channel))
    mailer.send(Message("#site", "slack"))
    assert [m.recipient for m in post.sent] == ["https://ours.example/hook"] * 2 + ["#site"]


# --------------------------------------------------------------------- xlsx_export
def test_xlsx_export_text_stays_text():
    said = ["=1+1", '=HYPERLINK("http://x.example","y")', "#N/A", "+1 555", "plain", 7]
    raw = export_table(headers=["=SUM(A1)"], rows=[[value] for value in said])
    from openpyxl import load_workbook

    cells = [row[0] for row in load_workbook(io.BytesIO(raw))["export"].iter_rows()]
    assert [c.value for c in cells] == ["=SUM(A1)", *said] and [c.data_type for c in cells] == ["s"] * 6 + ["n"]
    assert b"<f>" not in zipfile.ZipFile(io.BytesIO(raw)).read("xl/worksheets/sheet1.xml")
    doc = parse(raw, XLSX, "a.xlsx")
    assert doc.honesty == "parsed" and "=1+1" in doc.text and "HYPERLINK" in doc.text


def test_xlsx_export_no_text_is_cut():
    with pytest.raises(XLSXExportError, match="40000"):
        export_table(rows=[["x" * 40_000]])


# -------------------------------------------------------- the containers of the kits
KITS = {
    "agriculture": "AgricultureContainer", "automotive": "AutomotiveContainer", "education": "EducationContainer",
    "hotel_management": "HotelManagementContainer", "hr": "HRContainer", "manufacturing": "ManufacturingContainer",
    "oil_gas": "OilGasContainer", "retail": "RetailContainer", "supply_chain": "SupplyChainContainer",
}


class Reader:
    """Stands in for the block of the kit, which another share repairs."""

    async def process(self, input_data, params=None):
        self.saw = params
        return {"status": "success", "entities": {"a": [1]}, "metrics": {}, "financials": {}, "compliance_flags": {}, "risk_scores": {"r": 1},
                "custom_rule_hits": params.get("custom_rules") or [], "confidence": 0.5, "metadata": {"said": "No risk here."}, "missing": "page 2"}


def _container(kit, monkeypatch, block):
    import importlib

    container = getattr(importlib.import_module(f"app.containers.{kit}"), KITS[kit])()
    monkeypatch.setattr(container, "_resolve_block", lambda name: block)
    return container


@pytest.mark.parametrize("kit", KITS)
def test_kit_a_part_keeps_what_the_block_says_of_the_whole(kit, monkeypatch):
    container = _container(kit, monkeypatch, Reader())
    for action, part, left in (("extract_entities", "entities", "risk_scores"), ("score_risk", "risk_scores", "entities"),
                               ("calculate_metrics", "metrics", "entities"), ("check_compliance", "custom_rule_hits", "metrics")):
        answer = asyncio.run(container.execute({"text": "x"}, {"action": action}))["result"]
        assert part in answer and left not in answer
        assert answer["missing"] == "page 2" and answer["metadata"] == {"said": "No risk here."}


@pytest.mark.parametrize("kit", KITS)
def test_kit_nothing_said_is_dropped(kit, monkeypatch):
    block = Reader()
    container = _container(kit, monkeypatch, block)
    asked = {"text": "x", "action": "check_compliance", "custom_rules": [{"name": "r"}]}
    assert asyncio.run(container.execute(asked))["result"]["custom_rule_hits"] == [{"name": "r"}]
    assert asyncio.run(container.execute({"text": "x"}, {"action": "analyze"}))["result"]["custom_rule_hits"] == []
    assert asyncio.run(container.execute(asked, {"action": "analyze"}))["status"] == "error"
    gone = _container(kit, monkeypatch, None)
    assert asyncio.run(gone.execute({}, {"action": "health"}))["status"] == "error"
