"""audit as a product uses it: a copy of its folder, saved entries, and somebody who works on them behind its back."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SECRET = "a secret of the test only"
HISTORY = [
    ("ana", "invoice.create", "2026-03-01T09:00:00+03:00", "invoice", "INV-1", {"total": "120.50", "currency": "KWD"}),
    ("bo", "door.open", "2026-03-02T22:15:00+00:00", "door", "D-7", None),
    ("ana", "invoice.approve", "2026-03-03T08:00:00Z", "invoice", "INV-1", {"lines": [1, 2, 3]}),
    ("cy", "invoice.create", "2026-03-04T10:00:00Z", "invoice", "INV-2", {"note": "تم \u2028"}),
    ("bo", "invoice.approve", "2026-03-05T10:00:00Z", "invoice", "INV-2", {}),
]


@pytest.fixture(scope="module")
def copy_of(tmp_path_factory):
    here = tmp_path_factory.mktemp("product") / "vendor" / "audit"
    shutil.copytree(ROOT / "block_registry" / "audit", here, ignore=shutil.ignore_patterns("__pycache__"))
    return here


@pytest.fixture(scope="module")
def block(copy_of):
    """The block away from the Store. Its code must be the copy's own."""
    spec = importlib.util.spec_from_file_location("audit_copy", copy_of / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert Path(sys.modules["audit_trail_core"].__file__).is_relative_to(copy_of)
    assert not [f for f in copy_of.rglob("*.py") if "import app" in f.read_text("utf-8") or "from app" in f.read_text("utf-8")]
    return module


@pytest.fixture
def path(tmp_path):
    return tmp_path / "data" / "audit.db"


def url_of(path):
    return f"sqlite:///{path.as_posix()}"


def written(block, path, tenant="yard", secret=None, history=HISTORY):
    trail = block.Trail(url_of(path), secret=secret)
    return [trail.record(tenant, who, what, when, resource_type=kind, resource_id=record, details=more)
            for who, what, when, kind, record, more in history]


def sql(path, *orders):
    with closing(sqlite3.connect(path)) as db, db:
        for order, values in orders:
            db.execute(order, values)


def numbers(proof):
    return {fault["number"] for fault in proof["violations"]}


# ---------- what is kept, and read back ----------
@pytest.mark.parametrize("secret", [None, SECRET])
def test_entries_are_there_after_a_restart_each_on_the_hash_of_the_one_before(block, path, secret):
    made = written(block, path, secret=secret)
    again = block.Trail(url_of(path), secret=secret)
    events = again.read("yard")["events"][::-1]
    assert [e["number"] for e in events] == [1, 2, 3, 4, 5]
    assert [e["previous_hash"] for e in events] == ["", *(e["hash"] for e in made[:-1])]
    assert events[0]["happened_at"] == "2026-03-01T06:00:00.000000+00:00" and events[0]["details"] == HISTORY[0][5]
    assert events[3]["details"] == HISTORY[3][5]
    proof = again.verify("yard")
    not_seen = proof.pop("not_seen")
    assert proof == {"verified": True, "records_walked": 5, "violations": [], "last": {"number": 5, "hash": made[4]["hash"]}}
    assert ["known" in not_seen[0], *("secret" in each for each in not_seen[1:])] == ([True, True] if secret is None else [True])
    assert again.verify("yard", known=proof["last"])["not_seen"] == not_seen[1:]


@pytest.mark.parametrize("asked,found", [
    ({"principal_id": "ana"}, [3, 1]), ({"resource_id": "INV-2"}, [5, 4]), ({"resource_type": "door"}, [2]),
    ({"action": "invoice.approve", "principal_id": "bo"}, [5]), ({"since": "2026-03-03T00:00:00Z"}, [5, 4, 3]),
    ({"since": "2026-03-01T06:00:00Z", "until": "2026-03-02T23:15:00+01:00"}, [2, 1]), ({"until": "2026-02-28T00:00:00Z"}, []),
    ({"limit": 2}, [5, 4]), ({"limit": 2, "before": 4}, [3, 2]), ({"principal_id": "ANA"}, []), ({"principal_id": "nobody"}, []),
])
def test_read_by_person_record_action_and_time(block, path, asked, found):
    written(block, path)
    out = block.Trail(url_of(path)).read("yard", **asked)
    assert [e["number"] for e in out["events"]] == found and out["count"] == len(found)
    assert out["total"] == (5 if "limit" in asked else len(found))


def test_one_customer_never_sees_another(block, path):
    written(block, path, "yard")
    written(block, path, "school", history=HISTORY[1:3])
    trail = block.Trail(url_of(path))
    for mine, count in (("yard", 5), ("school", 2)):
        assert {e["tenant_id"] for e in trail.read(mine)["events"]} == {mine} and trail.read(mine)["total"] == count
        assert trail.verify(mine)["records_walked"] == count and trail.counts(mine)["log"] == count
    assert trail.read("school", resource_id="INV-2")["events"] == [] and trail.read("Yard")["total"] == 0
    sql(path, ("DELETE FROM audit_trail_entries WHERE tenant_id='yard' AND number=2", ()))
    assert not trail.verify("yard")["verified"] and trail.verify("school")["verified"]


# ---------- changed, removed, inserted, cut off ----------
COLUMNS = "tenant_id, number, id, kind, principal_id, action, happened_at, created_at, category, status, details, waited, previous_hash, hash"


@pytest.mark.parametrize("column,value", [
    ("principal_id", "eve"), ("action", "invoice.read"), ("happened_at", "2026-03-01T06:00:00.000001+00:00"), ("details", '{"total":"1"}'),
    ("status", "failed"), ("resource_id", None), ("created_at", "2020"), ("details", "no json"), ("category", "x"), ("kind", "evidence"),
])
@pytest.mark.parametrize("number", [1, 3, 5])
def test_a_changed_entry_is_named(block, path, column, value, number):
    made = written(block, path)
    sql(path, (f"UPDATE audit_trail_entries SET {column}=? WHERE number=?", (value, number)))
    proof = block.Trail(url_of(path)).verify("yard")
    assert not proof["verified"] and numbers(proof) == {number}
    assert proof["violations"][0]["record"] == made[number - 1]["id"] and "changed" in proof["violations"][0]["error"]


@pytest.mark.parametrize("gone,named", [([1], {1}), ([3], {3}), ([2, 3], {2}), ([5], {5}), ([4, 5], {4}), ([1, 2, 3, 4, 5], {1})])
@pytest.mark.parametrize("then_more", [False, True])
def test_a_removed_entry_is_named_also_the_last_one_and_after_new_entries(block, path, gone, named, then_more):
    written(block, path)
    sql(path, *(("DELETE FROM audit_trail_entries WHERE number=?", (n,)) for n in gone))
    trail = block.Trail(url_of(path))
    if then_more:
        assert trail.record("yard", "ana", "later")["number"] == 6
    proof = trail.verify("yard")
    assert not proof["verified"] and numbers(proof) == named and "removed" in proof["violations"][0]["error"]


def forged(block, path, number, previous, secret=None):
    from audit_trail_core import Hasher
    from audit_trail_core.entry import new_entry

    row = {**new_entry("yard", "eve", "never.happened"), "previous_hash": previous, "number": number}
    row["hash"] = Hasher(secret).of_entry(row)
    return row, (f"INSERT INTO audit_trail_entries ({COLUMNS}) VALUES ({','.join('?' * 14)})", tuple(row[c.strip()] for c in COLUMNS.split(",")))


@pytest.mark.parametrize("place", [1, 3, 5])
def test_an_inserted_entry_is_named_with_the_numbers_moved_up(block, path, place):
    made = written(block, path)
    row, order = forged(block, path, place + 1, made[place - 1]["hash"])
    sql(path, *(("UPDATE audit_trail_entries SET number=number+1 WHERE number=?", (n,)) for n in range(5, place, -1)), order)
    proof = block.Trail(url_of(path)).verify("yard")
    assert not proof["verified"]
    assert row["id"] in {f["record"] for f in proof["violations"] if "inserted" in f["error"]}
    assert not {e["id"] for e in made[:4]} & {f["record"] for f in proof["violations"]}


@pytest.mark.parametrize("number", [0, -3])
def test_an_entry_put_before_the_first_is_named(block, path, number):
    written(block, path)
    row, order = forged(block, path, number, "")
    sql(path, order)
    assert {f["record"] for f in block.Trail(url_of(path)).verify("yard")["violations"]} == {row["id"]}


def test_an_entry_put_after_the_end_is_named_also_when_the_trail_goes_on(block, path):
    made = written(block, path)
    row, order = forged(block, path, 6, made[4]["hash"])
    sql(path, order)
    trail = block.Trail(url_of(path))
    assert [f["record"] for f in trail.verify("yard")["violations"]] == [row["id"]]
    assert trail.record("yard", "ana", "later")["number"] == 7
    assert row["id"] in {f["record"] for f in trail.verify("yard")["violations"]}


@pytest.mark.parametrize("order", [
    "DELETE FROM audit_trail_ends", "UPDATE audit_trail_ends SET last_number=4, last_hash=(SELECT hash FROM audit_trail_entries WHERE number=4)",
])
@pytest.mark.parametrize("then_more", [False, True])
def test_hiding_a_cut_off_end_is_seen(block, path, order, then_more):
    written(block, path)
    sql(path, ("DELETE FROM audit_trail_entries WHERE number=5", ()), (order, ()))
    trail = block.Trail(url_of(path))
    if then_more:  # writing on must not cover it up
        trail.record("yard", "ana", "later")
    proof = trail.verify("yard")
    assert not proof["verified"] and "where the chain ends" in str(proof["violations"])


def rehash(block, path, secret):
    """What one can do who may write to the database and knows the code: change an entry and work out every hash again."""
    from audit_trail_core import Hasher

    hasher, previous = Hasher(secret), ""
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("UPDATE audit_trail_entries SET principal_id='eve' WHERE number=2")
        for row in [dict(r) for r in db.execute("SELECT * FROM audit_trail_entries ORDER BY number")]:
            row["previous_hash"] = previous
            previous = hasher.of_entry(row)
            db.execute("UPDATE audit_trail_entries SET previous_hash=?, hash=? WHERE number=?", (row["previous_hash"], previous, row["number"]))
        db.execute("UPDATE audit_trail_ends SET last_hash=?, seal=?", (previous, hasher.of_end("yard", 5, previous)))


def test_a_whole_chain_worked_out_again_is_seen_with_a_secret_or_a_kept_receipt(block, path, tmp_path):
    made = written(block, path)
    receipt = {"number": 4, "hash": made[3]["hash"]}
    trail = block.Trail(url_of(path))
    assert trail.verify("yard", known=receipt)["verified"]
    rehash(block, path, None)
    assert trail.verify("yard")["verified"], "without either it cannot be seen; the block says so"
    assert numbers(trail.verify("yard", known=receipt)) == {4}
    sealed = tmp_path / "sealed.db"
    written(block, sealed, secret=SECRET)
    rehash(block, sealed, None)
    assert not block.Trail(url_of(sealed), secret=SECRET).verify("yard")["verified"]
    assert not block.Trail(url_of(sealed), secret="another secret of the test").verify("yard")["verified"]


def test_a_customer_wiped_out_is_seen_with_a_receipt(block, path):
    made = written(block, path)
    sql(path, ("DELETE FROM audit_trail_entries", ()), ("DELETE FROM audit_trail_ends", ()))
    trail = block.Trail(url_of(path))
    with pytest.raises(block.Refused, match="nothing is recorded"):
        trail.verify("yard")
    assert not trail.verify("yard", known={"number": 5, "hash": made[4]["hash"]})["verified"]


# ---------- many writers ----------
WRITER = """
import sys
sys.path.insert(0, sys.argv[1])
from audit_trail_core import Trail
trail = Trail(sys.argv[2])
for n in range(25):
    assert trail.record("yard" if n % 5 else "school", sys.argv[3], f"step {n}")["saved_in"] == "database"
"""


def test_two_writers_at_once_keep_one_chain(block, copy_of, path, tmp_path):
    script = tmp_path / "writer.py"
    script.write_text(WRITER, encoding="utf-8")
    writers = [subprocess.Popen([sys.executable, str(script), str(copy_of), url_of(path), who], stderr=subprocess.PIPE) for who in ("a", "b")]
    for writer in writers:
        _, said = writer.communicate(timeout=100)
        assert writer.returncode == 0, said.decode()
    trail = block.Trail(url_of(path))
    for tenant, each in (("yard", 20), ("school", 5)):
        proof = trail.verify(tenant)
        assert proof["verified"] and proof["records_walked"] == 2 * each
        assert [trail.read(tenant, principal_id=who)["total"] for who in "ab"] == [each, each]


def test_a_chain_that_grows_while_it_is_walked_is_not_called_broken(block, path):
    trail, walker = block.Trail(url_of(path)), block.Trail(url_of(path))
    trail.record("yard", "ana", "first")
    writer = threading.Thread(target=lambda: [trail.record("yard", "ana", f"step {n}") for n in range(120)])
    writer.start()
    walks = 0
    while writer.is_alive():
        assert walker.verify("yard")["verified"]
        walks += 1
    writer.join()
    assert walks > 1 and walker.verify("yard")["records_walked"] == 121


# ---------- the last resort ----------
def away(path):
    """The database stops taking entries."""
    sql(path, ("CREATE TRIGGER away BEFORE INSERT ON audit_trail_entries BEGIN SELECT RAISE(ABORT, 'away'); END", ()))


def back(path):
    sql(path, ("DROP TRIGGER away", ()))


def waiting_file(path):
    return next((path.parent / "audit_waiting").glob("*.jsonl"))


def with_entries_waiting(block, path):
    written(block, path, history=HISTORY[:2])
    trail = block.Trail(url_of(path))
    trail.verify("yard")
    away(path)
    made = [trail.record("yard", "bo", f"while away {n}", details={"n": n}) for n in range(3)]
    assert [e["saved_in"] for e in made] == ["file"] * 3
    return made


def test_entries_wait_in_a_file_and_go_in_with_the_next_one(block, path):
    made = with_entries_waiting(block, path)
    back(path)
    trail = block.Trail(url_of(path))  # after a restart
    assert trail.record("yard", "ana", "back again")["number"] == 6
    events = trail.read("yard")["events"][::-1]
    assert [e["id"] for e in events[2:5]] == [e["id"] for e in made] and [e["waited"] for e in events] == [False, False, True, True, True, False]
    assert [e["created_at"] for e in events[2:5]] == [e["created_at"] for e in made]
    assert trail.verify("yard")["verified"] and not list((path.parent / "audit_waiting").glob("*.jsonl"))


@pytest.mark.parametrize("work,named", [
    (lambda lines: [lines[0], lines[1].replace(b"while away 1", b"nothing to see"), lines[2]], "entry 2: its content changed"),
    (lambda lines: [lines[0], lines[2]], "entry 2 was removed"), (lambda lines: lines[:2], "entry 3 was removed from the end"),
    (lambda lines: [*lines, b'{"half a li'], "line 4 is no entry"), (lambda lines: [], "entries 1 to 3 were removed"),
])
def test_what_was_done_to_the_waiting_file_is_found_and_stays_found(block, path, work, named):
    with_entries_waiting(block, path)
    file = waiting_file(path)
    file.write_bytes(b"".join(line + b"\n" for line in work(file.read_bytes().splitlines())))
    back(path)
    for _ in range(2):
        trail = block.Trail(url_of(path))
        proof = trail.verify("yard")
        assert not proof["verified"] and named in str(proof["violations"])
        trail.record("yard", "ana", "goes on")
    assert list(file.parent.glob("*.damaged-*"))


def test_a_computer_that_stops_halfway_loses_and_doubles_nothing(block, path):
    made = with_entries_waiting(block, path)
    file = waiting_file(path)
    whole, end = file.read_bytes(), file.with_suffix(".end").read_bytes()
    back(path)
    trail = block.Trail(url_of(path))
    trail.record("yard", "ana", "one")
    file.write_bytes(whole), file.with_suffix(".end").write_bytes(end)  # stopped after the database, before the file was cleared
    trail.record("yard", "ana", "two")
    assert trail.read("yard")["total"] == 7 and trail.verify("yard")["verified"]
    assert [trail.read("yard", action=e["action"])["total"] for e in made] == [1, 1, 1]


def test_an_entry_nothing_takes_is_not_called_saved(block, path, tmp_path, capfd):
    (tmp_path / "a_file").write_text("x")
    trail = block.Trail(url_of(path), folder=tmp_path / "a_file" / "folder")
    trail.record("yard", "ana", "first")
    away(path)
    with pytest.raises(block.NotSaved):
        trail.record("yard", "ana", "door.open")
    said = capfd.readouterr().err
    assert "AUDIT_UNWRITTEN " in said and json.loads(said.split("AUDIT_UNWRITTEN ")[1].splitlines()[0])["action"] == "door.open"
    out = block.run(database_url=url_of(path), folder=str(tmp_path / "a_file" / "folder"), action="log", tenant_id="yard", principal_id="ana", event="x")
    assert out["status"] == "error" and "NOT saved" in out["error"]


@pytest.mark.parametrize("secret", [None, SECRET])
@pytest.mark.parametrize("table,column,at", [("audit_trail_entries", "number", 5), ("audit_trail_entries", "number", 2), ("audit_trail_ends", "last_number", 5)])
def test_a_number_turned_into_a_text_is_named_and_keeps_no_new_entry_out(block, path, table, column, at, secret):
    written(block, path, secret=secret)
    written(block, path, "school", secret, HISTORY[:2])
    sql(path, (f"UPDATE {table} SET {column} = 'none' WHERE tenant_id = 'yard' AND {column} = ?", (at,)))
    trail = block.Trail(url_of(path), secret=secret)
    assert trail.verify("yard")["verified"] is False
    entry = trail.record("yard", "ana", "door.close")
    assert entry["saved_in"] == "database" and type(entry["number"]) is int
    assert trail.verify("yard")["verified"] is False, "the next entry does not hide it"
    assert [e["id"] for e in trail.read("yard", action="door.close")["events"]] == [entry["id"]]
    assert trail.verify("school")["verified"] is True


# ---------- what the program says, and what a request says of itself ----------
@pytest.fixture(params=["run", "class", "chain run", "chain class"])
def way(request, block, path):
    """Each way in: ask(input, **what the program says beside it), on one database with two customers."""
    from app.blocks.audit import AuditBlock
    from app.blocks.audit_chain import AuditChainBlock

    written(block, path)
    written(block, path, "school", history=HISTORY[1:3])
    name, _, kind = request.param.rpartition(" ")
    if kind == "class":
        store = (AuditChainBlock if name else AuditBlock)(None, {"database": url_of(path)})
        ask = lambda sent, **beside: asyncio.run(store.execute(sent, beside))["result"]
    else:
        run = store_block("audit_chain").run if name else block.run
        ask = lambda sent, **beside: run(input=sent, database_url=url_of(path), **beside)
    ask.log = "log_action" if name else "log"
    return ask


def store_block(name):
    spec = importlib.util.spec_from_file_location(f"{name}_block", ROOT / "block_registry" / name / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def kept(block, path):
    trail = block.Trail(url_of(path))
    return {each: trail.read(each)["total"] for each in ("yard", "school")}


@pytest.mark.parametrize("sent,beside", [
    ({"principal_id": "boss"}, {"tenant_id": "school", "principal_id": "clerk"}), ({"user_id": "boss"}, {"tenant_id": "school", "principal_id": "clerk"}),
    ({"principal_id": "boss"}, {"tenant_id": "school", "user_id": "clerk"}), ({"principal_id": "boss"}, {"tenant_id": "school", "principal_id": None}),
    ({"user_id": "boss"}, {"tenant_id": "school", "principal_id": None}), ({"principal_id": "boss"}, {"tenant_id": "school"}),
    ({"tenant_id": "yard"}, {"tenant_id": "school", "principal_id": "clerk"}), ({"tenant_id": "yard"}, {"tenant_id": None, "principal_id": "clerk"}),
    ({"tenant_id": "yard"}, {"principal_id": "clerk"}), ({"action": "verify_chain"}, {"tenant_id": "school", "principal_id": "clerk"}),
    ({"resource_id": "INV-1"}, {"tenant_id": "school", "principal_id": "clerk", "resource_id": "INV-2"}),
])
def test_a_request_cannot_say_who_it_was_or_for_which_customer(block, path, way, sent, beside):
    """run(tenant_id="T1", input={"tenant_id": "T9"}) wrote on T9's chain, and principal_id="clerk" was kept as "boss"."""
    before = kept(block, path)
    out = way({"action_name": "door.open", **sent}, action=way.log, **beside)
    assert out["status"] == "error" and ("beside the input" in out["error"]), out
    assert kept(block, path) == before


@pytest.mark.parametrize("sent,beside,who", [
    ({}, {"tenant_id": "school", "principal_id": "clerk"}, "clerk"), ({"user_id": "clerk"}, {"tenant_id": "school", "principal_id": "clerk"}, "clerk"),
    ({"tenant_id": "school", "principal_id": None}, {"tenant_id": "school", "user_id": "7"}, "7"), ({"tenant_id": "school", "user_id": "ana"}, {}, "ana"),
])
def test_when_both_say_the_same_or_one_says_it_all_it_is_kept(block, path, way, sent, beside, who):
    for _ in range(2):
        out = way({"action_name": "door.open", **sent}, action=way.log, **beside)
        assert out["status"] == "success" and out["entry"]["principal_id"] == who and out["entry"]["tenant_id"] == "school"
    assert kept(block, path) == {"yard": 5, "school": 4}


@pytest.mark.parametrize("sent", [{"tenant_id": "yard"}, {"action": "export"}, {"action": "log", "event": "x"}])
def test_a_question_keeps_to_the_programs_customer_and_action(way, sent):
    out = way(sent, action="verify_chain", tenant_id="school")
    assert out["status"] == "error" and "differently" in out["error"]
    assert way({}, action="verify_chain", tenant_id="school")["records_walked"] == 2


@pytest.mark.parametrize("sent", [{"database_url": "sqlite:///{}/elsewhere.db"}, {"folder": "{}/elsewhere"}, {"secret": "x" * 20}])
@pytest.mark.parametrize("name", ["audit", "audit_chain"])
def test_a_request_never_says_where_it_is_kept(block, path, tmp_path, sent, name):
    written(block, path, "school")
    sent = {field: value.format(tmp_path.as_posix()) for field, value in sent.items()}
    for beside in ({"database_url": url_of(path), "tenant_id": "school"}, {"tenant_id": "school"}):
        out = store_block(name).run(input=sent, action="verify_chain", **beside)
        assert out["status"] == "error" and "beside the input" in out["error"]
    assert not list(tmp_path.glob("elsewhere*"))


@pytest.mark.parametrize("action,sent", [
    ("query", {"principle_id": "ana"}), ("query", {"resource": "INV-1"}), ("query", {"status": "failed"}), ("export", {"limit": 2}),
    ("get_stats", {"principal_id": "ana"}), ("verify_chain", {"project_id": "p1"}), ("log", {"event": "x", "user_id": "ana", "detail": {"a": 1}}),
])
def test_a_misspelt_filter_or_a_field_the_action_has_not_is_refused(block, path, action, sent):
    """Every entry of the customer came back as if that had been the answer."""
    from app.blocks.audit import AuditBlock

    written(block, path)
    store = AuditBlock(None, {"database": url_of(path)})
    outs = [block.run(input={"tenant_id": "yard", **sent}, action=action, database_url=url_of(path)), asyncio.run(store.process({"tenant_id": "yard", **sent}, {"action": action})),
            asyncio.run(store.process({}, {"action": action, "tenant_id": "yard", **sent}))]
    for out in outs:
        assert out["status"] == "error" and f"{action} has no field" in out["error"] and next(reversed(sent)) in out["error"]
    assert kept(block, path)["yard"] == 5


def test_both_names_of_a_filter_are_a_filter(block, path):
    """event was taken by log and left out by query, which gave everything."""
    written(block, path)
    for sent in ({"event": "door.open"}, {"action_name": "door.open"}, {"user_id": "bo", "event": "door.open"}):
        assert block.run(database_url=url_of(path), action="query", tenant_id="yard", input=sent)["total"] == 1


def test_the_scope_a_server_puts_on_every_call_is_no_unknown_field(way):
    """The Store's server says the customer and the person on every call, in both places, with a mark of its own."""
    scope = {"tenant_id": "school", "user_id": "key-7", "_namespace": "tenant:school"}
    assert way(dict(scope), action="verify_chain", **scope)["records_walked"] == 2
    assert way({"action_name": "door.open", **scope}, action=way.log, **scope)["entry"]["principal_id"] == "key-7"
    out = way({"action_name": "door.open", "principal_id": "boss", **scope}, action=way.log, **scope)
    assert out["status"] == "error"
    assert "no field '_namespace'" in way({"_namespace": "x"}, action="verify_chain", tenant_id="school")["error"]


def test_the_card_names_every_field_and_the_packages(block):
    from audit_trail_core import EVIDENCE_ACTIONS

    for name, actions, place in (("audit", block.ACTIONS, {"database_url", "folder", "secret"}), ("audit_chain", EVIDENCE_ACTIONS, {"database_url", "folder", "secret"})):
        folder = ROOT / "block_registry" / name
        card = json.loads((folder / "block.json").read_text("utf-8"))
        named = {field["name"]: field for field in card["inputs"]}
        assert {field for act in actions.values() for field in act.takes} | place | {"action"} == set(named)
        assert named["action"]["options"] == list(actions) and named["action"]["default"] == next(iter(actions))
        assert "psycopg[binary]" in (folder / "requirements.txt").read_text("utf-8")


@pytest.mark.parametrize("address", ["postgresql://u:p@h/d", "postgres://u:p@h/d", "postgresql+psycopg://u:p@h/d"])
def test_a_postgresql_address_opens_with_the_driver_the_card_names(block, address, monkeypatch):
    """SQLAlchemy 2.0 takes psycopg2 for this address and 2.1 psycopg; the advised one was the wrong one for either."""
    core = sys.modules["audit_trail_core.trail"]
    asked = []
    monkeypatch.setattr(core, "create_engine", lambda url, **_: asked.append(url.drivername) or (_ for _ in ()).throw(ImportError(name="psycopg")))
    monkeypatch.setattr(core, "find_spec", lambda name: name == "psycopg" or None)
    with pytest.raises(block.Refused, match="not installed: psycopg"):
        block.Trail(address)
    assert asked == ["postgresql+psycopg"]


# ---------- bad input ----------
@pytest.mark.parametrize("bad", [None, "", "   ", 7, [], "x" * 191, "a\nb", True])
def test_no_entry_without_who_what_and_for_whom(block, path, bad):
    trail = block.Trail(url_of(path))
    for given in ((bad, "ana", "login"), ("yard", bad, "login"), ("yard", "ana", bad)):
        with pytest.raises(block.Refused):
            trail.record(*given)
    for call in (trail.read, trail.verify, trail.counts):
        with pytest.raises(block.Refused):
            call(bad)
    assert trail.read("yard")["total"] == 0


@pytest.mark.parametrize("bad", [
    None, "", "  ", 20260301, "yesterday", "2026-03-01", "2026-03-01T09:00:00", datetime(2026, 3, 1), "2026-13-01T00:00:00Z",
    datetime.now(UTC) + timedelta(hours=1), datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=5))),
])
def test_a_time_that_is_none_is_refused(block, path, bad):
    trail = block.Trail(url_of(path))
    with pytest.raises(block.Refused):
        trail.record("yard", "ana", "login", bad)
    assert trail.read("yard")["total"] == 0


@pytest.mark.parametrize("more", [
    {"details": ["a"]}, {"details": "text"}, {"details": {"x": float("nan")}}, {"details": {"x": {1, 2}}}, {"details": {1: "a"}}, {"details": {"x": (1, 2)}},
    {"resource_id": 5}, {"resource_type": " "}, {"category": ""}, {"status": None}, {"kind": "damage"},
])
def test_what_cannot_be_kept_as_given_is_refused(block, path, more):
    with pytest.raises(block.Refused):
        block.Trail(url_of(path)).record("yard", "ana", "login", **more)


@pytest.mark.parametrize("asked", [{"limit": 0}, {"limit": 1001}, {"limit": True}, {"limit": "5"}, {"before": 0}, {"principal_id": " "}, {"since": "x"},
                                   {"since": "2026-03-02T00:00:00Z", "until": "2026-03-01T00:00:00Z"}])
def test_a_question_that_makes_no_sense_is_refused(block, path, asked):
    with pytest.raises(block.Refused):
        block.Trail(url_of(path)).read("yard", **asked)


@pytest.mark.parametrize("bad", [None, "", " ", 5, "nonsense", "sqlite://", "sqlite:///:memory:", "nosuchdb://host/x"])
def test_a_place_that_cannot_keep_anything_is_refused(block, bad):
    with pytest.raises(block.Refused):
        block.Trail(bad)


@pytest.mark.parametrize("bad", ["", "short", 5, " " * 20])
def test_a_weak_secret_is_refused(block, path, bad):
    with pytest.raises(block.Refused):
        block.Trail(url_of(path), secret=bad)


# ---------- the actions ----------
def test_run_and_the_stores_class_do_every_action_alike(block, tmp_path):
    from app.blocks.audit import AuditBlock

    urls = [url_of(tmp_path / name) for name in ("one.db", "two.db")]
    steps = [
        {"action": "log", "event": "login", "user_id": "7", "when": "2026-03-01T00:00:00Z", "category": "auth"},
        {"action": "log", "action_name": "order.pay", "principal_id": "8", "when": "2026-03-02T00:00:00Z", "resource_type": "order", "resource_id": "9",
         "details": {"amount": "4.250 KWD"}},
        {"action": "log", "event": "login", "when": "2026-03-01T00:00:00Z"}, {"action": "log", "event": "login", "user_id": "7", "when": None},
        {"category": "auth", "action": "query"}, {"action": "query", "user_id": "8", "since": "2026-03-01T12:00:00Z"}, {"action": "export"},
        {"action": "verify_chain"}, {"action": "tamper_check"}, {"action": "get_stats"}, {"action": "erase"},
    ]
    assert {s["action"] for s in steps} - {"erase"} == set(block.ACTIONS)
    store = AuditBlock(None, {"database": urls[1]})

    def same(out):
        """Without what no two runs share: the ids, the clock, and the hashes over them."""
        return json.loads(json.dumps(out), object_hook=lambda o: {k: v for k, v in o.items() if k not in ("id", "evidence_id", "created_at", "hash", "previous_hash")})

    ran = [block.run(database_url=urls[0], tenant_id="c1", **s) for s in steps]
    assert same(ran) == same([asyncio.run(store.process({**s, "tenant_id": "c1"})) for s in steps])
    assert [r["status"] for r in ran] == ["success"] * 2 + ["error"] * 2 + ["success"] * 6 + ["error"]
    assert [r.get("count") for r in ran[4:7]] == [1, 1, 2] and ran[6]["events"][0]["details"] == {"amount": "4.250 KWD"}
    assert ran[7]["verified"] is ran[8]["verified"] is True and ran[9]["log_count"] == 2
    two = asyncio.run(store.process({"action": "query", "tenant_id": "c2"}, {"tenant_id": "c1"}))
    assert two["status"] == "error" and "tenant_id is said beside the input and differently in it" in two["error"]


@pytest.mark.parametrize("given", [{}, None, 12345, "   ", [], {"action": ["log"]}, {"text": "  "}, {"tenant_id": "c1"}, *(
    {"action": a} for a in ("log", "query", "export", "verify_chain", "tamper_check", "get_stats"))])
@pytest.mark.parametrize("name", ["AuditBlock", "AuditChainBlock"])
def test_nothing_in_is_an_error_out(block, tmp_path, given, name):
    from app.blocks import audit, audit_chain

    store = getattr(audit if name == "AuditBlock" else audit_chain, name)(None, {"database": url_of(tmp_path / "x.db")})
    for out in (asyncio.run(store.process(given)), block.run(input=given, database_url=url_of(tmp_path / "x.db"))):
        assert out["status"] == "error" and out["error"]
