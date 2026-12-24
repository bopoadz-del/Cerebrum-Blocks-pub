"""The database block as a product uses it: its folder copied away from the Store, then real tables on disk.

SQLite always. With STORE_TEST_POSTGRES set to an empty test database's address, the same tests run on PostgreSQL too.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import MetaData, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

ROOT = Path(__file__).resolve().parents[2]
POSTGRES = os.environ.get("STORE_TEST_POSTGRES", "")
INVOICES = {"customer": {"type": "text", "required": True}, "number": {"type": "integer", "required": True},
            "amount": {"type": "decimal", "places": 2, "required": True}, "currency": "text"}
READINGS = {"tag": {"type": "text", "key": True}, "litres": {"type": "decimal", "places": 4}, "taken": "datetime", "on_day": "date",
            "good": "boolean", "extra": "json"}


@pytest.fixture(scope="module")
def block(tmp_path_factory):
    here = tmp_path_factory.mktemp("product") / "vendor" / "database"
    shutil.copytree(ROOT / "block_registry" / "database", here, ignore=shutil.ignore_patterns("__pycache__"))
    for name in [n for n in sys.modules if n.partition(".")[0] == "kdatabase"]:
        del sys.modules[name]  # another test file's copy
    spec = importlib.util.spec_from_file_location("database_block", here / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert Path(sys.modules["kdatabase"].__file__).is_relative_to(here), "the code that runs is the block's own"
    return module


@pytest.fixture(params=["sqlite", "postgresql"] if POSTGRES else ["sqlite"])
def setting(request, tmp_path):
    return str(tmp_path / "data" / "app.db") if request.param == "sqlite" else POSTGRES


@pytest.fixture()
def db(block, setting):
    database = block.Database(setting)
    if database.backend == "postgresql":
        old = MetaData()
        old.reflect(database.engine)
        old.drop_all(database.engine)
    database.create_table("invoices", INVOICES, unique=[["customer", "number"]])
    database.create_table("readings", READINGS)
    yield database
    database.close()


def refusal(block, call, *given, **named):
    with pytest.raises(block.Refused) as told:
        call(*given, **named)
    return str(told.value)


def test_rows_are_saved_read_changed_removed_and_counted(db):
    first = db.insert("invoices", {"customer": "c-1", "number": 7, "amount": "12.5", "currency": "EUR"})
    others = db.insert_many("invoices", [
        {"customer": "c-1", "number": 8, "amount": Decimal(100), "currency": "USD"},
        {"customer": "c-2", "number": 7, "amount": 9, "currency": "EUR"},
    ])
    assert db.get("invoices", first) == {"id": first, "customer": "c-1", "number": 7, "amount": Decimal("12.50"), "currency": "EUR"}
    # 100 is more than 12.50 and 12.50 more than 9: by value, not letter by letter
    assert [r["amount"] for r in db.read("invoices", order="-amount")] == [Decimal("100.00"), Decimal("12.50"), Decimal("9.00")]
    assert db.count("invoices", {"amount": {">": "9", "<=": 100}}) == 2
    assert db.update("invoices", {"amount": "13.00"}, {"id": first}) == 1
    assert db.delete("invoices", {"id": {"in": others[1:]}}) == 1
    assert [(r["number"], str(r["amount"])) for r in db.read("invoices", order=["currency", "number"])] == [(7, "13.00"), (8, "100.00")]
    assert db.get("invoices", others[1]) is None and db.count("invoices") == 2


def test_only_with_nobody_named_is_not_everybody(block, db):
    db.insert_many("invoices", [{"customer": "c-1", "number": 1, "amount": "5"}, {"customer": "c-2", "number": 1, "amount": "900.10"}])
    assert block.act(db, "read", {"table": "invoices", "only": {"customer": "c-2"}})["rows"][0]["amount"] == "900.10"
    for action, more in (("read", {}), ("count", {}), ("total", {"column": "amount", "per": "currency"}), ("delete", {"where": {"number": 1}})):
        for nobody in (None, {}, {"customer": None}, {"customer": " "}):
            refusal(block, block.act, db, action, {"table": "invoices", "only": nobody, **more})
    assert db.count("invoices") == 2


def test_contains_finds_a_word_in_either_case_in_other_alphabets(db):
    db.insert_many("readings", [{"tag": t} for t in ("M\u00dcLLER & S\u00f6hne", "\u0397\u039b\u0395\u039a\u03a4\u03a1\u039f\u039d", "\u041d\u0430\u0441\u043e\u0441 50%", "plain")])
    for part, tag in (("m\u00fcller", "M\u00dcLLER & S\u00f6hne"), ("S\u00d6HNE", "M\u00dcLLER & S\u00f6hne"), ("\u03b7\u03bb\u03b5\u03ba", "\u0397\u039b\u0395\u039a\u03a4\u03a1\u039f\u039d"), ("\u041d\u0410\u0421\u041e\u0421", "\u041d\u0430\u0441\u043e\u0441 50%"), ("LAI", "plain"),
                      ("\u03bb\u03b5\u03ba\u03c4\u03c1\u03bf\u03bd", "\u0397\u039b\u0395\u039a\u03a4\u03a1\u039f\u039d"), ("s 50%", None), ("\u043e\u0441 50%", "\u041d\u0430\u0441\u043e\u0441 50%"), ("l_i", None), ("R & S", "M\u00dcLLER & S\u00f6hne")):
        assert [r["tag"] for r in db.read("readings", {"tag": {"contains": part}})] == ([tag] if tag else [])
    assert db.count("readings", {"tag": {"contains": "muller"}}) == 0


def test_what_no_database_can_hold_is_refused_in_plain_words(block, db):
    half = "\ud83d"  # half of an emoji, as a cut text has it
    endless: list = []
    for _ in range(100_000):
        endless = [endless]
    for extra in ({"note": half}, {half: 1}, endless):
        assert "'extra'" in refusal(block, db.insert, "readings", {"tag": "t", "extra": extra})
    for taken in ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"):
        assert refusal(block, db.insert, "readings", {"tag": "t", "taken": taken}) == "column 'taken': the time is out of range"
    db.insert("readings", {"tag": "old", "taken": "0987-06-05T04:03:02Z"})
    assert db.get("readings", "old")["taken"] == datetime(987, 6, 5, 4, 3, 2, tzinfo=UTC)
    for page in ({"limit": 2**63}, {"offset": 10**30}, {"limit": 1, "offset": -1}):
        assert "whole number" in refusal(block, db.read, "readings", **page)
    assert "'extra'" in refusal(block, db.total, "readings", "litres", "extra")
    if db.backend == "sqlite":
        for given in (2**63, half):
            assert "was not run" in refusal(block, db.query, "SELECT :a AS a", {"a": given})
    assert db.count("readings") == 1


def test_every_kind_of_value_comes_back_as_it_went_in(db):
    extra = {"valve": "V-2", "checks": [1, None, True], "note": "ποσότητα"}
    db.insert("readings", {"tag": "t/1", "litres": "412.5075", "taken": "2026-10-01T09:30:00+03:00", "on_day": "2026-10-01", "good": False, "extra": extra})
    db.insert("readings", {"tag": "it's; DROP TABLE readings", "taken": datetime(2026, 10, 1, 7, tzinfo=UTC)})
    row = db.get("readings", "t/1")
    assert row == {"tag": "t/1", "litres": Decimal("412.5075"), "taken": datetime(2026, 10, 1, 6, 30, tzinfo=UTC),
                   "on_day": date(2026, 10, 1), "good": False, "extra": extra}
    # 06:30 UTC is before 07:00 UTC, whatever zone each was given in
    assert [r["tag"] for r in db.read("readings", order="taken")] == ["t/1", "it's; DROP TABLE readings"]
    assert db.get("readings", "it's; DROP TABLE readings")["litres"] is None
    assert db.count("readings", {"extra": {"is_null": True}}) == 1


def test_a_row_without_a_value_is_not_lost_from_not_equal(db):
    db.insert_many("invoices", [{"customer": "a", "number": 1, "amount": 1, "currency": c} if c else {"customer": "a", "number": 2, "amount": 1} for c in ("EUR", None)])
    db.insert("invoices", {"customer": "a_b", "number": 3, "amount": 1, "currency": "USD"})
    assert [r["number"] for r in db.read("invoices", {"currency": {"!=": "EUR"}})] == [2, 3]
    assert [r["number"] for r in db.read("invoices", {"currency": {"not_in": ["EUR", "USD"]}})] == [2]
    assert [r["number"] for r in db.read("invoices", {"currency": None})] == [2]
    assert [r["number"] for r in db.read("invoices", {"customer": {"contains": "_"}})] == [3], "_ is a letter here, not a wildcard"


def test_a_total_is_exact_and_apart_for_each_currency(db):
    # 0.10 thirty times and 0.20 is 3.20; a binary fraction gives 3.2000000000000015
    db.insert_many("invoices", [{"customer": "a", "number": n, "amount": 0.1, "currency": "EUR"} for n in range(30)])
    last = db.insert("invoices", {"customer": "a", "number": 30, "amount": "0.20", "currency": "EUR"})
    db.insert("invoices", {"customer": "b", "number": 1, "amount": "99999999999999999999.99", "currency": "USD"})
    totals = {"EUR": Decimal("3.20"), "USD": Decimal("99999999999999999999.99")}
    assert {t["currency"]: t["total"] for t in db.total("invoices", "amount", per="currency")} == totals
    row = db.get("invoices", last)
    db.delete("invoices", {"id": last})
    assert db.total("invoices", "amount", "currency", {"currency": "EUR"}) == [{"currency": "EUR", "total": Decimal("3.00"), "rows": 30, "without": 0}]
    db.insert("invoices", {k: v for k, v in row.items() if k != "id"})
    assert {t["currency"]: t["total"] for t in db.total("invoices", "amount", per="currency")} == totals


@pytest.mark.parametrize("name", ["invoices; DROP TABLE invoices", 'invoices" --', "in voices", "", "   ", None, 5, "sqlite_master", "1a", "a" * 64, "ïnvoices"])
def test_a_name_can_never_carry_sql(block, db, name):
    db.insert("invoices", {"customer": "a", "number": 1, "amount": 1})
    for call in (lambda: db.read(name), lambda: db.insert(name, {"a": 1}), lambda: db.create_table(name, {"a": "text"}), lambda: db.delete(name, {"a": 1}),
                 lambda: db.create_table("other", {name: "text"}), lambda: db.insert("invoices", {name: 1}), lambda: db.update("invoices", {name: 1}, {"id": 1}),
                 lambda: db.read("invoices", {name: 1}), lambda: db.read("invoices", order=[name]), lambda: db.total("invoices", "amount", name)):
        refusal(block, call)
    assert db.count("invoices") == 1 and db.list_tables() == ["invoices", "readings"]


@pytest.mark.parametrize("where", [None, {}, [], "", "1=1", "id = 1", 5, {"customer": {}}, {"customer": {"like": "a"}}, {"id": {"in": []}}, {"nobody": 1}, {"id": "1"}])
def test_a_change_or_removal_without_a_real_condition_is_refused(block, db, where):
    db.insert("invoices", {"customer": "a", "number": 1, "amount": 1})
    assert "where" in refusal(block, db.delete, "invoices", where) or where in ({"nobody": 1}, {"id": "1"})
    refusal(block, db.update, "invoices", {"amount": 2}, where)
    assert db.read("invoices")[0]["amount"] == 1


@pytest.mark.parametrize("change,why", [
    ({"amount": "12.505"}, "2 places"), ({"amount": "1e3"}, "takes a number"), ({"amount": " "}, "takes a number"), ({"amount": True}, "takes a number"),
    ({"amount": float("nan")}, "takes a number"), ({"amount": 10**26}, "out of range"), ({"amount": None}, "required"), ({"customer": "  "}, "blank"),
    ({"customer": 5}, "takes text"), ({"customer": "a\x00b"}, "cannot be saved"), ({"number": "7"}, "whole number"), ({"number": 7.0}, "whole number"), ({"number": True}, "whole number"),
    ({"number": 2**63}, "out of range"), ({"nobody": 1}, "no column"), ({"id": 9}, "numbers the rows"),
])
def test_a_wrong_value_is_refused_by_name_and_none_of_its_rows_saved(block, db, change, why):
    good = {"customer": "a", "number": 1, "amount": "1.00"}
    assert why in refusal(block, db.insert_many, "invoices", [good, {**good, "number": 2, **change}])
    assert db.count("invoices") == 0
    for nothing in (None, {}, [], "row", 5):
        refusal(block, db.insert, "invoices", nothing)
    refusal(block, db.insert_many, "invoices", [])


@pytest.mark.parametrize("values,why", [
    ({"taken": "2026-10-01T09:30:00"}, "zone"), ({"taken": 5}, "zone"), ({"on_day": "01/10/2026"}, "2026-01-31"), ({"on_day": datetime(2026, 1, 1)}, "without a time"),
    ({"good": 1}, "true or false"), ({"extra": {"x": Decimal(1)}}, "JSON"), ({"extra": {"x": float("inf")}}, "JSON"), ({}, "'tag' is required"),
])
def test_other_kinds_of_wrong_value(block, db, values, why):
    assert why in refusal(block, db.insert, "readings", {"tag": "t", **values} if values else {"good": True})


@pytest.mark.parametrize("columns", [None, {}, [], "text", {"a": "varchar(10); --"}, {"a": 5}, {"a": {"type": "decimal"}}, {"a": {"type": "decimal", "places": 5, "digits": 2}},
                                     {"a": {"type": "text", "places": 2}}, {"a": {"type": "text", "size": 2}}, {"a": "text", "A": "text"}, {"id": "text"},
                                     {"a": {"type": "text", "key": True}, "b": {"type": "text", "key": True}}, {"a": {"type": "text", "required": "yes"}}])
def test_a_table_that_makes_no_sense_is_refused(block, db, columns):
    refusal(block, db.create_table, "other", columns)
    assert "other" not in db.list_tables()


def test_a_table_that_is_there_is_kept_and_a_different_one_refused(block, db):
    db.insert("invoices", {"customer": "a", "number": 1, "amount": 1})
    assert db.create_table("invoices", INVOICES, unique=[["customer", "number"]]) is False
    assert "other columns" in refusal(block, db.create_table, "invoices", {**INVOICES, "paid": "boolean"}, [["customer", "number"]])
    assert "other columns" in refusal(block, db.create_table, "invoices", {**INVOICES, "amount": {"type": "decimal", "places": 3, "required": True}}, [["customer", "number"]])
    assert "other columns" in refusal(block, db.create_table, "readings", READINGS, [["good"]])
    assert db.count("invoices") == 1 and "paid" not in db.columns("invoices")
    assert "already there" in refusal(block, db.insert, "invoices", {"customer": "a", "number": 1, "amount": 5})
    db.insert("invoices", {"customer": "b", "number": 1, "amount": 5})


def test_a_number_is_not_given_twice(db):
    gone = db.insert("invoices", {"customer": "a", "number": 1, "amount": 1})
    db.delete("invoices", {"id": gone})
    assert db.insert("invoices", {"customer": "a", "number": 2, "amount": 1}) == gone + 1


def test_two_customers_are_kept_apart_from_both_sides(block, db):
    one, two = db.only(customer="c-1"), db.only(customer="c-2")
    mine = one.insert("invoices", {"number": 1, "amount": 5, "currency": "EUR"})
    theirs = two.insert("invoices", {"number": 1, "amount": 70, "currency": "EUR"})
    for me, other_key, amount in ((one, theirs, 5), (two, mine, 70)):
        assert [r["amount"] for r in me.read("invoices")] == [amount]
        assert me.get("invoices", other_key) is None
        assert me.update("invoices", {"amount": 0}, {"id": other_key}) == 0
        assert me.delete("invoices", {"number": 1, "id": other_key}) == 0
        assert me.count("invoices") == 1 and me.total("invoices", "amount", "currency")[0]["total"] == amount
        assert me.read("invoices", {"customer": {"!=": "nobody"}}) == me.read("invoices")
        refusal(block, me.query, "SELECT * FROM invoices")
        refusal(block, me.read, "readings")
        with me.transaction() as t:
            assert t.count("invoices") == 1
    refusal(block, one.insert, "invoices", {"customer": "c-2", "number": 2, "amount": 1})
    refusal(block, one.update, "invoices", {"customer": "c-2"}, {"id": mine})
    refusal(block, one.only, customer="c-2")
    for wrong in ({}, {"customer": None}, {"customer": " "}, {"a b": 1}):
        refusal(block, db.only, **wrong)


def test_a_transaction_is_all_or_nothing(block, db):
    with db.transaction() as t:
        t.insert("invoices", {"customer": "a", "number": 1, "amount": 10})
        assert "already there" in refusal(block, t.insert, "invoices", {"customer": "a", "number": 1, "amount": 10})
        t.insert("invoices", {"customer": "a", "number": 2, "amount": 20})  # one refused row does not spoil the rest
        assert "use the object it gave you" in refusal(block, db.count, "invoices")
    assert db.count("invoices") == 2
    with pytest.raises(ZeroDivisionError), db.transaction() as t:
        t.delete("invoices", {"number": 1})
        t.update("invoices", {"amount": 0}, {"number": 2})
        assert t.count("invoices") == 1
        raise ZeroDivisionError
    assert [r["amount"] for r in db.read("invoices", order="number")] == [10, 20]
    assert "over" in refusal(block, t.count, "invoices")


def test_many_threads_lose_no_change(db):
    key = db.insert("invoices", {"customer": "a", "number": 1, "amount": 0})
    faults = []

    def work(n):
        try:
            for i in range(10):
                with db.transaction() as t:
                    t.update("invoices", {"amount": t.get("invoices", key)["amount"] + 1}, {"id": key})
                db.insert("readings", {"tag": f"{n}-{i}", "litres": 1})
        except Exception as error:  # noqa: BLE001 - told by the test
            faults.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert faults == [] and db.get("invoices", key)["amount"] == 120 and db.count("readings") == 120


def together(count, work):
    """The work at one moment in many threads; what each gave, or the error it ended in."""
    gate, out = threading.Barrier(count), []

    def go(n):
        gate.wait()
        try:
            out.append(work(n))
        except Exception as error:  # noqa: BLE001 - told by the test
            out.append(repr(error))

    threads = [threading.Thread(target=go, args=(n,)) for n in range(count)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return out


def left(t, account):
    return sum(r["total"] for r in t.total("moves", "amount", "currency", {"account": account}))


#: what a caller looks at in a transaction, when it goes on, the row it saves then, and how many of ten may
CHECKS = {
    "a total": (lambda t, k: left(t, k) >= 60, lambda k, n: {"account": k, "amount": -60, "currency": "EUR"}, 1),
    "no such row": (lambda t, k: not t.read("moves", {"account": k, "amount": {"<": 0}}), lambda k, n: {"account": k, "amount": -1, "note": str(n)}, 1),
    "a count": (lambda t, k: t.count("moves", {"account": k, "note": "seat"}) < 3, lambda k, n: {"account": k, "amount": 0, "note": "seat"}, 3),
    "no row by its key": (lambda t, k: t.get("holders", k) is None, None, 1),
    "own SQL": (lambda t, k: t.query("SELECT count(*) AS n FROM moves m WHERE m.account = :k AND m.note = 'own'", {"k": k})[0]["n"] < 2,
                lambda k, n: {"account": k, "amount": 0, "note": "own"}, 2),
}


@pytest.mark.parametrize("what", CHECKS)
def test_what_a_transaction_looked_at_stays_true_until_it_ends(block, db, setting, what):
    db.create_table("moves", {"account": "text", "amount": {"type": "decimal", "places": 2}, "currency": "text", "note": "text"})
    db.create_table("holders", {"account": {"type": "text", "key": True}, "by": "text"})
    looks, row, may = CHECKS[what]
    others = [db, block.Database(setting)]  # another process has a pool of its own

    def work(n):
        with others[n % 2].transaction() as t:
            if not looks(t, account):
                return "stopped"
            if row is None:
                t.insert("holders", {"account": account, "by": str(n)})  # a second one would break the key, not just the rule
            else:
                t.insert("moves", row(account, n))
            return "went on"

    for account in ("a-1", "a-2", "\u03bb-3", "a-4", "a-5"):
        db.insert("moves", {"account": account, "amount": 100, "currency": "EUR"})
        assert sorted(together(10, work)) == ["stopped"] * (10 - may) + ["went on"] * may
        assert left(db, account) == {"a total": 40, "no such row": 99}.get(what, 100)
    others[1].close()


def test_single_changes_go_on_beside_transactions_and_each_other(block, db):
    db.create_table("stock", {"item": {"type": "text", "key": True}, "pieces": "integer"})
    db.insert_many("stock", [{"item": "bolt", "pieces": 0}, {"item": "nut", "pieces": 0}])

    def work(n):
        for i in range(8):
            if n % 3 == 0:
                with db.transaction() as t:
                    was = {r["item"]: r["pieces"] for r in t.read("stock")}
                    time.sleep(0.001)
                    assert {r["item"]: r["pieces"] for r in t.read("stock")} == was and t.count("invoices") == t.count("invoices")
                    for item in ("bolt", "nut") if n % 2 else ("nut", "bolt"):  # in the other order: no ring of waiting
                        t.update("stock", {"pieces": was[item] + 1}, {"item": item})
            elif n % 3 == 1:
                db.insert_many("invoices", [{"customer": f"c{n}", "number": 2 * i + m, "amount": 1} for m in (0, 1)])
            else:
                db.insert("readings", {"tag": f"{n}-{i}"})
                db.delete("readings", {"tag": f"{n}-{i}"})
        return "done"

    assert together(9, work) == ["done"] * 9
    assert [r["pieces"] for r in db.read("stock")] == [24, 24]
    assert (db.count("invoices"), db.count("readings")) == (48, 0)


def test_who_waits_too_long_is_told_to_try_again_and_then_can(block, setting, db, monkeypatch):
    monkeypatch.setattr(sys.modules["kdatabase.opening"], "WAIT_S", 1)
    other, inside, go_on = block.Database(setting), threading.Event(), threading.Event()

    def hold():
        with db.transaction() as t:
            t.count("invoices")
            inside.set()
            go_on.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    inside.wait(30)
    row = {"customer": "a", "number": 1, "amount": 1}
    try:
        assert other.count("invoices") == 0, "who only reads does not wait"
        for change in (lambda: other.insert("invoices", row), lambda: other.delete("invoices", {"number": 1}), lambda: other.create_table("later", {"a": "text"})):
            with pytest.raises(block.TryAgain) as told:
                change()
            assert "nothing" in str(told.value) and "again" in str(told.value) and "rocess" not in str(told.value)
        answer = sys.modules["kdatabase.actions"].answer(lambda: other, {"table": "invoices", "values": row}, {"action": "insert"})
        assert answer["status"] == "error" and answer["try_again"] is True
    finally:
        go_on.set()
        holder.join()
    assert other.insert("invoices", row) and other.count("invoices") == 1
    other.close()


def test_a_refused_read_does_not_undo_what_the_transaction_saved(block, db, setting):
    db.create_table("gone", {"a": "text"})
    db.count("gone")  # so this object knows it
    other = block.Database(setting)
    with other.transaction() as t:
        t.query("SELECT 1 AS a")
        t._connection.execute(text("DROP TABLE gone"))
    other.close()
    refusals = (lambda t: t.count("gone"), lambda t: t.read("gone"), lambda t: t.total("invoices", "amount", "nobody"),
                lambda t: t.query("SELECT nobody FROM invoices"), lambda t: t.query("SELECT * FROM gone"), lambda t: t.query("DELETE FROM invoices"))
    for n, refused in enumerate(refusals):
        with db.transaction() as t:
            t.insert("invoices", {"customer": "a", "number": n, "amount": 1})
            with pytest.raises((block.Refused, block.DatabaseError)) as told:
                refused(t)
            assert "\n" not in str(told.value), "the reason is one line, without the statement below it"
            t.insert("invoices", {"customer": "b", "number": n, "amount": 1})
        assert db.count("invoices", {"number": n}) == 2


def test_a_transaction_the_database_gave_up_never_ends_as_if_it_was_saved(block, db):
    for later in (False, True):
        with pytest.raises(block.DatabaseError) as told, db.transaction() as t:
            t.insert("invoices", {"customer": "a", "number": 1, "amount": 1})
            if db.backend == "postgresql":  # past the block, on its own connection
                with pytest.raises(Exception, match="nobody"):
                    t._connection.exec_driver_sql("SELECT nobody")
            else:
                t._connection.exec_driver_sql("ROLLBACK")  # as SQLite does by itself when the disk is full
            if later:
                t.insert("invoices", {"customer": "a", "number": 2, "amount": 1})
        assert "nothing of it is saved" in str(told.value) and db.count("invoices") == 0


@pytest.mark.parametrize("fixed,column,other", [
    ({"on_day": "2026-10-01"}, "on_day", "2026-10-02"), ({"on_day": date(2026, 10, 1)}, "on_day", "2026-10-02"), ({"litres": "12.5"}, "litres", 12.51),
    ({"litres": 3}, "litres", "3.0001"), ({"taken": "2026-10-01T09:30:00+03:00"}, "taken", "2026-10-01T09:30:00Z"), ({"good": False}, "good", True),
])
def test_rows_can_be_held_apart_by_a_column_of_any_kind(block, db, fixed, column, other):
    mine = db.only(**fixed)
    mine.insert("readings", {"tag": "without it"})
    mine.insert("readings", {"tag": "with it", **fixed})
    assert "held to another value" in refusal(block, mine.insert, "readings", {"tag": "x", column: other})
    db.insert("readings", {"tag": "theirs", column: other})
    assert [r["tag"] for r in mine.read("readings")] == ["with it", "without it"] and mine.delete("readings", {"tag": "theirs"}) == 0
    held = db.only(extra={"a": 1})
    for call in (lambda: held.read("readings"), lambda: held.insert("readings", {"tag": "y"}), lambda: held.count("readings")):
        assert "json" in refusal(block, call)
    assert db.count("readings") == 3


def test_what_own_sql_sets_is_gone_when_it_ends(block, setting):
    db = block.Database(setting, pool_size=1)  # so the next call gets the same connection
    if db.backend == "sqlite":
        assert "was not run" in refusal(block, db.query, "PRAGMA query_only = 1")
        db.close()
        return
    asks = "SELECT current_setting('application_name') AS a, current_setting('search_path') AS b"
    was = db.query(asks)
    db.query("SELECT set_config('application_name', 'left behind', false) AS a, set_config('search_path', 'nowhere', false) AS b")
    assert db.query(asks) == was
    with db.transaction() as t:
        t.query("SELECT set_config('search_path', 'nowhere', false) AS b, pg_advisory_lock(7) AS c")
        assert t.query(asks) == was
    db.query("SELECT pg_advisory_lock(7) AS a")
    assert db.query("SELECT count(*) AS n FROM pg_locks WHERE locktype = 'advisory' AND objid = 7") == [{"n": 0}]
    assert "read-only" in refusal(block, db.query, "SELECT set_config('transaction_read_only', 'off', true) AS a")
    db.close()

def test_own_sql_reads_and_can_never_change(block, db):
    db.insert_many("invoices", [{"customer": c, "number": 1, "amount": a} for c, a in (("a", 5), ("b", 70))])
    assert db.query("SELECT customer FROM invoices WHERE amount > :low", {"low": 9}) == [{"customer": "b"}]
    assert db.query("SELECT customer, count(*) AS n FROM invoices GROUP BY customer ORDER BY customer") == [{"customer": "a", "n": 1}, {"customer": "b", "n": 1}]
    assert db.query("SELECT customer FROM invoices WHERE customer = :c", {"c": "a' OR '1'='1"}) == []
    for sql in ("DELETE FROM invoices", "DROP TABLE invoices", "UPDATE invoices SET amount = 0", "SELECT 1 AS a; DELETE FROM invoices", "COMMIT", "CREATE TABLE x (a int)",
                "INSERT INTO invoices (customer, number, amount) VALUES ('x', 1, '1') RETURNING id", "SELECT 1 AS a, 2 AS a", "SELECT :gone AS a", "nonsense", "SELECT * FROM nobody", "", "  ", None, 5):
        refusal(block, db.query, sql)
    with db.transaction() as t:
        refusal(block, t.query, "DELETE FROM invoices")
        t.insert("invoices", {"customer": "c", "number": 1, "amount": 1})
        assert t.query("SELECT count(*) AS n FROM invoices") == [{"n": 3}]
    assert db.count("invoices") == 3


@pytest.mark.parametrize("wrong", ["", "  ", 5, True, ["a.db"], "postgres", "localhost:5432/shop", "sqlite://", "sqlite:///:memory:", "mysql://a/b", "://", "postgresql://user:pw-7@host"])
def test_a_wrong_setting_is_refused(block, wrong):
    assert "pw-7" not in refusal(block, block.Database, wrong)


def test_the_one_setting(block, tmp_path, monkeypatch):
    for name in ("DATABASE_URL", "DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    assert "no database is set" in refusal(block, block.Database)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "disk"))
    block.Database().create_table("a", {"b": "text"})
    assert (tmp_path / "disk" / "app.db").is_file()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'two.db').as_posix()}")
    assert block.Database().list_tables() == [] and (tmp_path / "two.db").is_file()
    for text in ("postgres://user:pw-7@127.0.0.1:1/shop", "postgresql+asyncpg://user:pw-7@127.0.0.1:1/shop"):
        away = block.Database(text)
        assert away.engine.url.drivername == "postgresql+psycopg"
        with pytest.raises(block.DatabaseError) as told:
            away.list_tables()
        assert "pw-7" not in str(told.value)
    (tmp_path / "not.db").write_text("this is a letter, not a database" * 40)
    with pytest.raises(block.DatabaseError):
        block.Database(tmp_path / "not.db").list_tables()


def test_postgresql_gets_exact_numbers_and_zoned_times(block):
    from kdatabase.columns import make_columns
    from sqlalchemy import Table

    made = Table("t", MetaData(), *make_columns({"amount": {"type": "decimal", "places": 2}, "at": "datetime", "more": "json"}))
    sql = str(CreateTable(made).compile(dialect=postgresql.dialect()))
    assert "amount NUMERIC(28, 2)" in sql and "at TIMESTAMP WITH TIME ZONE" in sql and "more JSONB" in sql and "id BIGSERIAL" in sql


def test_copied_alone_it_runs_and_the_rows_are_there_after_a_restart(tmp_path):
    shutil.copytree(ROOT / "block_registry" / "database", tmp_path / "database", ignore=shutil.ignore_patterns("__pycache__"))
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "DATABASE_URL")} | {"DATA_DIR": str(tmp_path / "disk")}

    def process(**given):
        code = "import json, sys; from block import run; print(json.dumps(run(**json.loads(sys.argv[1])))); assert 'app' not in sys.modules"
        ran = subprocess.run([sys.executable, "-c", code, json.dumps(given)], cwd=tmp_path / "database", env=env, capture_output=True, text=True, check=False)
        assert ran.returncode == 0, ran.stderr
        return json.loads(ran.stdout)

    assert process(action="create_table", input={"table": "invoices", "schema": INVOICES})["created"] is True
    saved = process(action="insert", input={"table": "invoices", "values": {"customer": "a", "number": 1, "amount": 12.5, "currency": "EUR"}})
    assert process(action="read", table="invoices")["rows"] == [{"id": saved["id"], "customer": "a", "number": 1, "amount": "12.50", "currency": "EUR"}]
    assert process(input={"action": "total", "table": "invoices", "column": "amount", "per": "currency"})["totals"][0]["total"] == "12.50"
    assert process()["status"] == "error"


@pytest.fixture()
def shop(db):
    """Two customers' rows; the actions below come once from run() and once from the Store's class."""
    db.create_table("orders", {"customer": "text", "pieces": "integer"})
    db.insert_many("orders", [{"customer": "a", "pieces": 1}, {"customer": "b", "pieces": 5}, {"customer": "b", "pieces": 7}])
    return db


@pytest.fixture(params=["run", "class"])
def ask(request, block, shop, setting, monkeypatch):
    if request.param == "run":
        monkeypatch.setenv("DATABASE_URL", setting)
        return lambda given=None, **beside: block.run(input=given, **beside)
    from app.blocks.database import DatabaseBlock

    store = DatabaseBlock(None, {"connection_string": setting})
    return lambda given=None, **beside: asyncio.run(store.process(given, beside))


def test_what_the_program_says_beside_the_input_is_used(ask, shop):
    a, b = {"customer": "a"}, {"customer": "b"}
    assert [r["pieces"] for r in ask({"table": "orders"}, action="read", only=a)["rows"]] == [1]
    assert [r["pieces"] for r in ask({"table": "orders", "order": "-pieces"}, action="read", only=b, limit=1)["rows"]] == [7]
    assert ask({"table": "orders"}, action="count", where={"pieces": {">": 5}})["count"] == 1
    assert ask(None, action="count", table="orders", only=b)["count"] == 2
    assert ask({"where": {"pieces": {">": 0}}}, action="delete", table="orders", only=a)["rows_affected"] == 1
    assert ask({"table": "orders", "values": {"pieces": 9}}, action="insert", only=a)["status"] == "ok"
    assert [(r["customer"], r["pieces"]) for r in shop.read("orders", order="pieces")] == [("b", 5), ("b", 7), ("a", 9)]
    assert ask({"table": "orders", "only": a}, action="count", only=a)["count"] == 1, "said twice and the same"


def test_what_is_not_used_or_disagrees_is_refused(ask, shop):
    a, b = {"customer": "a"}, {"customer": "b"}
    for given, beside in (
        ({"table": "orders", "only": b}, {"action": "read", "only": a}), ({"table": "orders", "only": None}, {"action": "read", "only": a}),
        ({"table": "orders", "only": {}}, {"action": "count", "only": a}), ({"table": "orders"}, {"action": "read", "only": None}),
        ({"table": "orders", "where": {"pieces": 5}}, {"action": "delete", "where": {"pieces": 7}}), ({"table": "orders", "action": "read"}, {"action": "count"}),
        ({"table": "orders"}, {"action": "read", "customer": "a"}), ({"table": "orders"}, {"action": "count", "Only": a}), ({"table": "orders", "limit": True}, {"action": "read", "limit": 1}),
        ({"table": "orders", "\ud800": 1}, {"action": "read"}), ("orders", {"action": "read", "table": "orders"}), ([], {"action": "count", "table": "orders"}),
    ):
        answer = ask(given, **beside)
        assert answer["status"] == "error" and json.dumps(answer, ensure_ascii=False).encode("utf-8") and "rows" not in answer and "count" not in answer
    assert shop.count("orders") == 3


async def test_the_stores_block_reads_the_one_setting_too(tmp_path, monkeypatch, block):
    from app.blocks.database import DatabaseBlock

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "disk"))
    for name in ("one.db", "two.db"):
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / name).as_posix()}")
        assert (await DatabaseBlock().process({"table": "t", "schema": {"a": "text"}}, {"action": "create_table"}))["created"] is True
        assert block.run(action="insert", table="t", values={"a": name})["status"] == "ok", "run() finds the same table"
        assert (await DatabaseBlock().process({"action": "read", "table": "t"}))["rows"] == [{"id": 1, "a": name}]
    own = DatabaseBlock(None, {"connection_string": str(tmp_path / "own.db")})
    assert (await own.process({"action": "list_tables"}))["tables"] == [], "a setting of its own goes first"
    assert not (tmp_path / "disk").exists()
    monkeypatch.setenv("DATABASE_URL", "mysql://a/b")
    assert "not a database this block opens" in (await DatabaseBlock().process({"action": "list_tables"}))["error"]
    monkeypatch.delenv("DATABASE_URL")
    assert (await DatabaseBlock().process({"action": "list_tables"}))["status"] == "ok" and (tmp_path / "disk" / "cerebrum.db").is_file()
    for more in ({"only": {"customer": "a"}}, {"database_url": "x.db"}):
        assert "config takes" in (await DatabaseBlock(None, {"connection_string": str(tmp_path / "own.db"), **more}).process({"action": "list_tables"}))["error"]

async def test_the_stores_block_opens_by_itself_and_answers_the_same(tmp_path):
    from app.blocks.database import DatabaseBlock

    store = DatabaseBlock(None, {"connection_string": str(tmp_path / "store.db")})
    made = await store.process({"table": "invoices", "schema": INVOICES}, {"action": "create_table"})
    assert (made["status"], made["created"], made["table"]) == ("ok", True, "invoices")
    ids = [(await store.process({"action": "insert", "table": "invoices", "values": {"customer": "a", "number": n, "amount": a}}))["id"] for n, a in ((1, "2.50"), (2, "4"))]
    read = await store.process({"action": "read", "table": "invoices", "where": {"amount": {">": 3}}})
    assert (read["count"], read["rows"][0]["id"], read["rows"][0]["amount"]) == (1, ids[1], "4.00")
    assert (await store.process({"action": "update", "table": "invoices", "values": {"amount": 3}, "where": {"id": ids[0]}}))["rows_affected"] == 1
    assert (await store.process({"action": "delete", "table": "invoices", "where": {"id": 999}})) == {"status": "ok", "deleted": False, "rows_affected": 0}
    assert (await store.process({"action": "query", "sql": "SELECT count(*) AS n FROM invoices"}))["rows"] == [{"n": 2}]
    assert (await store.process({"action": "count", "table": "invoices", "only": {"customer": "b"}}))["count"] == 0
    assert (await store.process({"action": "health"}))["healthy"] is True and store.health()["connected"] is True
    assert len(inspect(store._connection.engine).get_table_names()) == 1
    again = DatabaseBlock(None, {"connection_string": str(tmp_path / "store.db")})
    assert (await again.process({"action": "list_tables"}))["tables"] == ["invoices"]


@pytest.mark.parametrize("given", [None, {}, 5, "   ", [], {"action": "  "}, {"action": 5}, {"action": "drop"}, {"action": "read"}, {"action": "read", "table": "invoices", "wher": {}},
                                   {"action": "delete", "table": "invoices"}, {"action": "read", "table": "invoices", "only": 5}, {"action": "insert", "table": "invoices", "values": []}])
async def test_the_stores_block_never_says_success_on_nothing(given, tmp_path):
    from app.blocks.database import DatabaseBlock

    store = DatabaseBlock(None, {"connection_string": str(tmp_path / "store.db")})
    await store.process({"action": "create_table", "table": "invoices", "schema": INVOICES})
    answer = await store.execute(given)
    assert answer["status"] == "error" and answer["result"]["error"] and "object has no attribute" not in answer["result"]["error"]


@pytest.mark.parametrize("more", [{}, {"per": ""}, {"per": None}])
def test_a_total_without_per_says_that_per_is_missing(block, db, more):
    """It said "the column needs a name", and a column was given."""
    said = refusal(block, block.act, db, "total", {"table": "invoices", "column": "amount", **more})
    assert "per is needed" in said and "currency or the unit" in said
