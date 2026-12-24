"""The migration block as a product uses it: a copy of its folder, and real SQLite files."""

from __future__ import annotations

import asyncio
import importlib.util
import re
import shutil
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SHOP = {
    "0001_make_orders.sql": "-- the first; of all\nCREATE TABLE orders (id INTEGER PRIMARY KEY, what TEXT, pieces INTEGER, cents INTEGER);\n"
                            "INSERT INTO orders (what, pieces, cents) VALUES ('nails; 40 mm', 3, 250), ('it''s tape', 2, 999);",
    "0002_fill_totals.py": "def up(connection):\n    connection.execute('ALTER TABLE orders ADD COLUMN total INTEGER')\n"
                           "    for key, pieces, cents in connection.execute('SELECT id, pieces, cents FROM orders').fetchall():\n"
                           "        connection.execute('UPDATE orders SET total = ? WHERE id = ?', (pieces * cents, key))\n",
}
SCHOOL = {
    "3_pupils.sql": "CREATE TABLE class (name TEXT PRIMARY KEY); CREATE TABLE pupil (name TEXT, class TEXT REFERENCES class(name));"
                    "CREATE TABLE log (line TEXT);\nCREATE TRIGGER told AFTER INSERT ON pupil BEGIN INSERT INTO log VALUES ('in; ' || new.name); SELECT 1; END;\n",
    "10_first_class.sql": "INSERT INTO class VALUES ('4b');\nINSERT INTO pupil VALUES ('Ana', '4b')",
    "README.md": "not a step",
}


@pytest.fixture(scope="module")
def block(tmp_path_factory):
    here = tmp_path_factory.mktemp("product") / "vendor" / "blocks" / "migration"
    shutil.copytree(ROOT / "block_registry" / "migration", here, ignore=shutil.ignore_patterns("__pycache__"))
    spec = importlib.util.spec_from_file_location("migration_block", here / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import kmigration

    assert Path(kmigration.__file__).is_relative_to(here), "the code that runs is the block's own"
    return module


@pytest.fixture
def made(block, tmp_path):
    def make(steps, **more):
        folder = tmp_path / "steps"
        folder.mkdir(exist_ok=True)
        for name, text in steps.items():
            (folder / name).write_text(text, encoding="utf-8")
        return block.Migrations(tmp_path / "app.db", folder, **more)

    return make


def _ask(path, sql):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def _change(path, sql):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(sql)


def _whole(path):
    with closing(sqlite3.connect(path)) as db:
        return list(db.iterdump())


# ---------- applying ----------
@pytest.mark.parametrize("steps,numbers,sql,rows", [
    (SHOP, [1, 2], "SELECT what, total FROM orders ORDER BY id", [("nails; 40 mm", 750), ("it's tape", 1998)]),
    (SCHOOL, [3, 10], "SELECT line FROM log", [("in; Ana",)]),
])
def test_steps_run_in_the_order_of_their_numbers_and_once_also_after_a_restart(made, tmp_path, steps, numbers, sql, rows):
    before = made(steps).status()
    assert [w["number"] for w in before["waiting"]] == numbers and before["applied"] == [] and before["current"] is None
    assert not (tmp_path / "app.db").exists(), "asking makes no file"
    out = made(steps).migrate()
    assert [a["number"] for a in out["applied"]] == numbers and out["copy"] is None, "a new file has nothing to copy"
    assert _ask(tmp_path / "app.db", sql) == rows
    again = made({})
    assert again.migrate()["applied"] == [] and _ask(tmp_path / "app.db", sql) == rows
    now = again.status()
    assert [a["number"] for a in now["applied"]] == numbers and now["waiting"] == [] and now["current"] == numbers[-1] and now["problems"] == []
    assert _ask(tmp_path / "app.db", "SELECT number, ran FROM schema_migrations") == [(n, 1) for n in numbers]


def test_a_new_step_is_applied_on_a_checked_copy_and_the_rows_are_kept(made, tmp_path):
    made(SHOP).migrate(to=1)
    _change(tmp_path / "app.db", "INSERT INTO orders (what, pieces, cents) VALUES ('glue', 4, 125)")
    m = made(SHOP)
    out = m.migrate()
    assert [a["number"] for a in out["applied"]] == [2] and m.copies() == [out["copy"]]
    assert [t for (t,) in _ask(tmp_path / "app.db", "SELECT total FROM orders ORDER BY id")] == [750, 1998, 500]
    copy = tmp_path / "backups" / out["copy"]
    assert _ask(copy, "PRAGMA integrity_check") == [("ok",)] and len(_ask(copy, "SELECT * FROM orders")[0]) == 4
    assert [f.name for f in (tmp_path / "backups").iterdir()] == [out["copy"]]


@pytest.mark.parametrize("bad,words", [
    ({"0003_x.sql": "UPDATE orders SET pieces = 0; INSERT INTO nowhere VALUES (1);"}, "no such table: nowhere"),
    ({"0003_x.py": "def up(connection):\n    connection.execute('DELETE FROM orders')\n    raise ValueError('no rate for item 7')\n"}, "no rate for item 7"),
    ({"0003_x.py": "def up(connection):\n    connection.execute('DELETE FROM orders')\n    connection.commit()\n"}, "may not begin, commit"),
    ({"0003_x.sql": "DELETE FROM orders; COMMIT; DROP TABLE orders;"}, "may not begin, commit"),
    ({"0003_x.py": "def up(connection):\n    connection.execute('DELETE FROM orders')\n    connection.executescript('DROP TABLE orders;')\n"}, "may not begin, commit"),
    ({"0003_x.py": "def up(connection):\n    connection.execute('DELETE FROM orders')\n    connection.close()\n"}, "closed database"),
    ({"0003_x.sql": "ATTACH 'other.db' AS other;"}, "attach another file"),
    ({"0003_x.sql": "CREATE TABLE part (of INTEGER REFERENCES orders(id)); INSERT INTO part VALUES (1), (99);"}, "rows in part that point to a row that is not there: 1"),
])
def test_when_a_step_fails_the_database_is_as_it_was_and_the_reason_names_the_step(block, made, tmp_path, bad, words):
    made(SHOP).migrate(to=1)
    before = _whole(tmp_path / "app.db")
    m = made(SHOP | bad | {"0004_after.sql": "CREATE TABLE later (x);"})
    with pytest.raises(block.StepFailed, match=r"step 3 \(x\) failed: .*" + words) as why:
        m.migrate()
    assert _whole(tmp_path / "app.db") == before, "step 2, which was fine, is taken back too"
    assert why.value.step == 3 and _whole(tmp_path / "backups" / why.value.copy) == before
    assert [w["number"] for w in m.status()["waiting"]] == [2, 3, 4]
    for name in bad:
        (tmp_path / "steps" / name).unlink()
    assert [a["number"] for a in made({"0003_y.sql": "CREATE TABLE y (x);"}).migrate()["applied"]] == [2, 3, 4]


def test_a_first_run_that_fails_leaves_no_tables(block, made, tmp_path):
    m = made(SHOP | {"0003_x.sql": "SELECT * FROM nowhere;"})
    with pytest.raises(block.StepFailed) as why:
        m.migrate()
    assert why.value.copy is None and m.status()["applied"] == [] and _ask(tmp_path / "app.db", "SELECT * FROM sqlite_master") == []


def test_a_damaged_file_is_put_back_from_the_copy_and_rows_of_others_are_no_damage(block, made, tmp_path, monkeypatch):
    made(SHOP).migrate(to=1)
    before, calls = _whole(tmp_path / "app.db"), []
    from kmigration import files

    m, real = made(SHOP | {"0002_fill_totals.py": "def up(connection):\n    raise ValueError('stop')\n"}), files.check

    def check(path):
        calls.append(path.name)
        if path.name == "app.db" and damaged:
            raise block.MigrationError("damaged")
        return real(path)

    monkeypatch.setattr(files, "check", check)
    monkeypatch.setattr(files, "put_back", lambda copy, path, limit, put=files.put_back: (calls.append("put back"), put(copy, path, limit)))
    for damaged in (False, True):
        calls.clear()
        with pytest.raises(block.StepFailed):
            m.migrate()
        assert ("put back" in calls) is damaged and _whole(tmp_path / "app.db") == before


def test_steps_are_tried_out_and_taken_back(block, made, tmp_path):
    assert [a["number"] for a in made(SHOP).migrate(try_only=True)["applied"]] == [1, 2] and not (tmp_path / "app.db").exists()
    made(SHOP).migrate(to=1)
    before = (tmp_path / "app.db").read_bytes()
    out = made(SHOP).migrate(try_only=True)
    assert (out["applied"], out["copy"], out["tried_only"]) == ([{"number": 2, "name": "fill_totals"}], None, True) and "only tried" in out["why_no_copy"]
    assert (tmp_path / "app.db").read_bytes() == before and sorted(f.name for f in tmp_path.iterdir()) == ["app.db", "steps"], "nothing is left of the trial"
    with pytest.raises(block.StepFailed, match="nowhere"):
        made({"0003_x.sql": "SELECT * FROM nowhere;"}).migrate(try_only=True)


def test_a_table_can_be_made_anew_while_others_point_to_it(made, tmp_path):
    made(SCHOOL).migrate()
    made({"11_with_room.sql": "CREATE TABLE new (name TEXT PRIMARY KEY, room TEXT); INSERT INTO new SELECT name, 'A1' FROM class; DROP TABLE class; ALTER TABLE new RENAME TO class;"}).migrate()
    assert _ask(tmp_path / "app.db", "SELECT pupil.name, room FROM pupil JOIN class ON class.name = pupil.class") == [("Ana", "A1")]


def test_two_that_start_at_once_apply_each_step_once(block, made, tmp_path):
    made(SHOP)
    done, wrong = [], []

    def start():
        try:
            done.extend(block.Migrations(tmp_path / "app.db", tmp_path / "steps").migrate()["applied"])
        except Exception as exc:  # noqa: BLE001 - told below
            wrong.append(exc)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert wrong == [] and sorted(d["number"] for d in done) == [1, 2]


def test_a_database_in_use_is_copied_whole_and_one_that_is_held_is_left_alone(block, made, tmp_path):
    made(SHOP).migrate(to=1)
    with closing(sqlite3.connect(tmp_path / "app.db", isolation_level=None)) as other:
        other.execute("PRAGMA journal_mode = WAL")
        other.execute("INSERT INTO orders (what, pieces, cents) VALUES ('still in the side file', 1, 1)")
        out = made(SHOP).migrate()
        assert _ask(tmp_path / "backups" / out["copy"], "SELECT count(*) FROM orders") == [(3,)]
        assert other.execute("SELECT sum(total) FROM orders").fetchone() == (2749,)
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(block.MigrationError, match="cannot be changed now"):
            made({"0003_y.sql": "CREATE TABLE y (x);"}, timeout_s=0.1).migrate()


# ---------- the folder and the record ----------
@pytest.mark.parametrize("change,words", [
    (lambda f: (f / "0001_make_orders.sql").write_text(SHOP["0001_make_orders.sql"] + "\n-- more"), r"step 1 \(make_orders\) was changed after it was applied"),
    (lambda f: (f / "0002_fill_totals.py").unlink(), r"step 2 \(fill_totals\) was applied and its file is gone"),
    (lambda f: (f / "0000_late.sql").write_text("CREATE TABLE late (x);"), r"step 0 \(late\) waits and is numbered before 2"),
])
def test_where_folder_and_record_do_not_agree_nothing_is_applied(block, made, tmp_path, change, words):
    made(SHOP).migrate()
    m = made({"0003_y.sql": "CREATE TABLE y (x);"})
    change(tmp_path / "steps")
    before = _whole(tmp_path / "app.db")
    with pytest.raises(block.Refused, match=words):
        m.migrate()
    assert _whole(tmp_path / "app.db") == before and len(m.status()["problems"]) == 1 and m.copies() == []


def test_the_line_ends_of_another_system_are_no_change(made, tmp_path):
    made(SHOP).migrate()
    file = tmp_path / "steps" / "0001_make_orders.sql"
    file.write_bytes(file.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert made({}).status()["problems"] == []


@pytest.mark.parametrize("steps,words", [
    ({}, "holds no step"), ({"1_a.sql": ""}, "holds no statement"), ({"1_a.sql": " \n-- only words;\n/* and; more */ ;;"}, "holds no statement"),
    ({"1_a.sql": "CREATE TABLE a (x); INSERT INTO a VALUES ('open"}, "middle of a statement"), ({"make.sql": "SELECT 1;"}, "not named like"),
    ({"1_a.sql": "SELECT 1;", "01_b.sql": "SELECT 1;"}, "same number"), ({"1_a.py": "def up(:"}, "no Python"), ({"1_a.py": "x = 1"}, r"no plain function up"),
    ({"1_a.py": "async def up(connection):\n    return 1\n"}, r"no plain function up"), ({"1_a.py": "def up():\n    return 1\n"}, r"no plain function up"),
])
def test_a_folder_that_cannot_be_applied_is_refused_before_anything_is_touched(block, made, tmp_path, steps, words):
    with pytest.raises(block.Refused, match=words):
        made(steps).migrate()
    try:
        told = "; ".join(made(steps).status()["problems"])
    except block.Refused as why:
        told = str(why)
    assert re.search(words, told)
    assert not (tmp_path / "app.db").exists()


@pytest.mark.parametrize("database", ["", "   ", None, 5, ":memory:", "postgresql://db.invalid/app", ".", "no/such/folder/app.db", ["a"]])
def test_what_is_no_sqlite_file_is_refused(block, tmp_path, database):
    with pytest.raises(block.Refused):
        block.Migrations(database, tmp_path)


def test_a_file_that_is_something_else_or_damaged_is_refused(block, made, tmp_path):
    (tmp_path / "app.db").write_text("name,price\nnails,2\n")
    with pytest.raises(block.Refused, match="no SQLite database"):
        made(SHOP)
    (tmp_path / "app.db").unlink()
    made(SHOP).migrate(to=1)
    data = bytearray((tmp_path / "app.db").read_bytes())
    data[4096:] = b"\x07" * (len(data) - 4096)
    (tmp_path / "app.db").write_bytes(data)
    with pytest.raises(block.MigrationError):
        made(SHOP).migrate()
    assert (tmp_path / "app.db").read_bytes() == bytes(data)


@pytest.mark.parametrize("ask", [
    lambda m: m.migrate(to=9), lambda m: m.migrate(to="1"), lambda m: m.migrate(to=True), lambda m: m.adopt(None), lambda m: m.adopt(9), lambda m: m.adopt(1),
    lambda m: m.go_back(""), lambda m: m.go_back("../app.db"), lambda m: m.go_back(None), lambda m: m.new_step(""), lambda m: m.new_step("a b"),
    lambda m: m.new_step("../x"), lambda m: m.new_step("x", "exe"), lambda m: m.new_step(5),
])
def test_what_cannot_be_done_is_refused_with_a_reason(block, made, ask):
    with pytest.raises(block.Refused) as why:
        ask(made(SHOP))
    assert str(why.value)


def test_a_table_of_that_name_that_is_anothers_is_left_alone(block, made, tmp_path):
    _change(tmp_path / "app.db", "CREATE TABLE schema_migrations (version TEXT)")
    with pytest.raises(block.Refused, match="another table name"):
        made(SHOP).migrate()
    assert made(SHOP, table="our_steps").migrate()["copy"] and _ask(tmp_path / "app.db", "SELECT count(*) FROM our_steps") == [(2,)]


# ---------- going back, adopting, starting a step ----------
def test_a_copy_is_put_back_and_that_too_can_be_undone(made, tmp_path):
    made(SHOP).migrate(to=1)
    _change(tmp_path / "app.db", "INSERT INTO orders (what, pieces, cents) VALUES ('glue', 4, 125)")
    m = made(SHOP)
    copy = m.migrate()["copy"]
    _change(tmp_path / "app.db", "DELETE FROM orders WHERE id > 1")
    late = _whole(tmp_path / "app.db")
    back = m.go_back(copy)
    assert (back["rows_before"]["orders"], back["rows_after"]["orders"]) == (1, 3) and m.status()["current"] == 1
    m.go_back(back["kept"])
    assert [line for line in _whole(tmp_path / "app.db") if "migration_mark" not in line] == [line for line in late if "migration_mark" not in line] and m.status()["current"] == 2
    m.go_back(copy)
    m.migrate()
    assert [t for (t,) in _ask(tmp_path / "app.db", "SELECT total FROM orders ORDER BY id")] == [750, 1998, 500]


def test_a_database_that_had_its_tables_before_is_adopted(block, made, tmp_path):
    _change(tmp_path / "app.db", "CREATE TABLE orders (id INTEGER PRIMARY KEY, what TEXT, pieces INTEGER, cents INTEGER); INSERT INTO orders VALUES (1, 'rope', 6, 70);")
    m = made(SHOP)
    before = _whole(tmp_path / "app.db")
    out = m.adopt(1)
    assert out["adopted"] == [{"number": 1, "name": "make_orders"}] and m.copies() == [out["copy"]] and _whole(tmp_path / "backups" / out["copy"]) == before
    again = m.adopt(1)
    assert (again["adopted"], again["copy"]) == ([], None) and "nothing was changed" in again["why_no_copy"] and len(m.copies()) == 1
    assert m.status()["applied"][0]["ran"] is False
    assert [a["number"] for a in m.migrate()["applied"]] == [2] and _ask(tmp_path / "app.db", "SELECT what, total FROM orders") == [("rope", 420)]


@pytest.mark.parametrize("kind,written", [("sql", "ALTER TABLE orders ADD COLUMN note TEXT;"), ("py", "def up(connection):\n    connection.execute('ALTER TABLE orders ADD COLUMN note TEXT')\n")])
def test_a_started_step_is_not_applied_until_something_is_written_in_it(block, made, tmp_path, kind, written):
    made(SHOP).migrate()
    m = made({})
    file = m.new_step("add_note", kind)
    assert file.name == f"0003_add_note.{kind}"
    with pytest.raises(block.MigrationError, match="no statement|not written yet"):
        m.migrate()
    assert "note" not in str(_whole(tmp_path / "app.db"))
    file.write_text(written)
    assert [a["number"] for a in m.migrate()["applied"]] == [3] and m.new_step("next").name == "0004_next.sql"


# ---------- by name: run() and the Store's class ----------
@pytest.fixture
def bare(monkeypatch):
    for name in ("MIGRATION_DATABASE", "MIGRATION_STEPS", "MIGRATION_COPIES"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.parametrize("given", [{}, {"input": 5}, {"input": "  "}, {"input": []}, {"action": "seed_data"}, {"action": "migrate"}, {"action": "status", "database": "x.db"},
                                   {"action": "status", "city": "x"}])
def test_a_call_with_nothing_or_something_else_is_refused(block, bare, given):
    out = block.run(**given)
    assert out["status"] in ("refused", "unavailable") and out["error"]


def test_run_by_name_from_arguments_and_from_the_environment(block, made, bare, tmp_path):
    made(SHOP)
    where = {"database": f"sqlite:///{tmp_path / 'app.db'}", "steps": str(tmp_path / "steps")}
    assert block.run(action="migrate", dry_run=True, **where)["migrations_run"] == 0
    assert block.run(input={"action": "migrate", "to_version": 1}, **where)["migrations_run"] == 1
    bare.setenv("MIGRATION_DATABASE", str(tmp_path / "app.db"))
    bare.setenv("MIGRATION_STEPS", str(tmp_path / "steps"))
    bare.setenv("MIGRATION_COPIES", str(tmp_path / "elsewhere"))
    assert block.run(action="list_pending") == {"status": "ok", "waiting": [{"number": 2, "name": "fill_totals"}], "count": 1}
    copy = block.run(action="migrate")["copy"]
    assert (tmp_path / "elsewhere" / copy).is_file() and block.run(action="verify") == {"status": "ok", "valid": True, "problems": [], "checked": 2}
    assert block.run(action="rollback", copy=copy)["rows_after"]["orders"] == 2 and block.run(action="status")["current"] == 1
    (tmp_path / "steps" / "0002_fill_totals.py").write_text("def up(connection):\n    raise ValueError('stop')\n")
    failed = block.run(action="migrate")
    assert (failed["status"], failed["failed_version"], failed["applied"]) == ("error", 2, []) and "stop" in failed["error"]


def test_the_stores_class_runs_the_same_code_on_a_real_file(made, bare, tmp_path):
    from app.blocks import get_block

    made(SHOP)
    block = get_block("migration")(config={"database": str(tmp_path / "app.db"), "migrations_dir": str(tmp_path / "steps")})
    out = asyncio.run(block.execute({"action": "migrate"}))
    assert out["status"] == "success" and out["result"]["migrations_run"] == 2 and _ask(tmp_path / "app.db", "SELECT sum(total) FROM orders") == [(2748,)]
    assert asyncio.run(get_block("migration")(config=dict(block.config)).execute({"action": "status"}))["result"]["current"] == 2
    unset = asyncio.run(get_block("migration")().execute({"action": "migrate"}))
    assert unset["status"] == "error" and unset["result"]["error_kind"] == "unavailable" and "MIGRATION_DATABASE" in unset["result"]["error"]
    for given in ({}, None, 12345, {"text": "  "}, {"action": "migrate", "database": "other.db"}):
        assert asyncio.run(block.process(given, {}))["status"] == "error"


# ---------- what a second lane broke ----------
@pytest.mark.parametrize("other", ["app-test.db", "app.sqlite", "app-20260101T000000000000Z.db"])
def test_the_copies_of_a_database_beside_it_are_not_its_own(block, made, tmp_path, other):
    """app.db listed the copies of app-test.db as its own, the last one first to be put back: another customer's rows."""
    first = {"0001_rows.sql": "CREATE TABLE rows (whose TEXT);"}
    mine = made(first)
    theirs = block.Migrations(tmp_path / other, tmp_path / "steps")
    for m, whose in ((mine, "mine"), (theirs, "theirs")):
        m.migrate()
        _change(m.path, f"INSERT INTO rows VALUES ('{whose}')")
    made({"0002_more.sql": "ALTER TABLE rows ADD COLUMN more TEXT;"})
    copies = [m.migrate()["copy"] for m in (mine, theirs)]
    assert [mine.copies(), theirs.copies()] == [[copies[0]], [copies[1]]]
    with pytest.raises(block.Refused, match="there is no copy"):
        mine.go_back(copies[1])
    mine.go_back(mine.copies()[-1])
    assert _ask(mine.path, "SELECT * FROM rows") == [("mine",)] and _ask(theirs.path, "SELECT whose FROM rows") == [("theirs",)]


def test_a_name_with_brackets_finds_its_copies(block, made, tmp_path):
    made(SHOP)
    m = block.Migrations(tmp_path / "app [2].db", tmp_path / "steps")
    m.migrate(to=1)
    copy = m.migrate()["copy"]
    assert m.copies() == [copy] and m.go_back(m.copies()[0])["rows_after"]["orders"] == 2


@pytest.mark.parametrize("body", ["    connection.execute('CREATE TABLE t (a)')\n    yield\n",
                                  "    async def later():\n        connection.execute('CREATE TABLE t (a)')\n    return later()\n"])
@pytest.mark.filterwarnings("ignore:coroutine")
def test_a_python_step_that_did_not_run_is_not_recorded_as_applied(block, made, tmp_path, body):
    m = made({**SHOP, "0003_later.py": "def up(connection):\n" + body})
    with pytest.raises(block.StepFailed, match="did not run"):
        m.migrate()
    assert m.status()["applied"] == []
    assert _ask(tmp_path / "app.db", "SELECT * FROM sqlite_master") == []


@pytest.mark.parametrize("part", [2, 3])
def test_a_file_cut_short_is_refused_in_plain_words_and_left_as_it_is(block, made, tmp_path, part):
    m = made({"0001_rows.sql": "CREATE TABLE rows (a);" + "".join(f"INSERT INTO rows VALUES ('{n:0200}');" for n in range(400))})
    m.migrate()
    made({"0002_more.sql": "CREATE TABLE more (a);"})
    cut = (tmp_path / "app.db").read_bytes()
    cut = cut[:len(cut) // part]
    (tmp_path / "app.db").write_bytes(cut)
    for action, more in (("migrate", {}), ("force_version", {"to_version": 2})):
        out = block.run(action=action, input=more, database=str(tmp_path / "app.db"), steps=str(tmp_path / "steps"))
        assert out["status"] == "error" and "malformed" in out["error"]
    assert (tmp_path / "app.db").read_bytes() == cut


# ---------- a step that ends the common transaction by itself ----------
_FREE = "    connection.set_authorizer(None)\n"
LETS_GO = {
    "commits and fails": _FREE + "    connection.execute('DELETE FROM orders')\n    connection.execute('COMMIT')\n    raise ValueError('late')\n",
    "commits and is content": _FREE + "    connection.execute('DELETE FROM orders')\n    connection.commit()\n",
    "commits and begins again": _FREE + "    connection.execute('DELETE FROM orders')\n    connection.commit()\n    connection.execute('BEGIN')\n"
                                         "    connection.execute('CREATE TABLE late (x)')\n",
    "rolls back and saves alone": _FREE + "    connection.rollback()\n    connection.execute(\"INSERT INTO orders (what) VALUES ('alone')\")\n",
    "goes on after SQLite rolled back": "    try:\n        connection.execute(\"INSERT OR ROLLBACK INTO orders (id, what) VALUES (1, 'twice')\")\n    except Exception:\n        pass\n"
                                        "    connection.execute(\"INSERT INTO orders (what) VALUES ('alone')\")\n",
    "closes and opens its own": "    file = connection.execute('PRAGMA database_list').fetchone()[2]\n    connection.close()\n    import sqlite3\n    own = sqlite3.connect(file)\n"
                                "    own.execute('DELETE FROM orders')\n    own.commit()\n    own.close()\n",
}


@pytest.mark.parametrize("how", LETS_GO)
def test_what_a_step_saved_by_itself_is_put_right_and_only_then_called_as_before(block, made, tmp_path, how):
    """It said 'the database is as it was before', and the step's rows were in it."""
    made(SHOP).migrate(to=1)
    before = _whole(tmp_path / "app.db")
    m = made(SHOP | {"0003_x.py": "def up(connection):\n" + LETS_GO[how]})
    out = block.act(lambda: m, "migrate", {})
    assert (out["status"], out["failed_version"], out["as_it_was"]) == ("error", 3, True) and "its copy was put back" in out["error"]
    assert _whole(tmp_path / "app.db") == before and _whole(tmp_path / "backups" / out["copy"]) == before
    aside = _whole(tmp_path / "backups" / out["kept"])
    assert aside != before and out["kept"] in out["error"], "what stood there is kept, since others may have saved something too"
    tried = block.act(lambda: m, "migrate", {"dry_run": True})
    assert tried["status"] == "error" and "not touched" in tried["error"] and _whole(tmp_path / "app.db") == before


def test_a_first_step_that_saves_by_itself_leaves_an_empty_database(block, made, tmp_path):
    m = made({"0001_x.py": "def up(connection):\n" + _FREE + "    connection.execute('CREATE TABLE a (x)')\n    connection.commit()\n    raise ValueError('late')\n"})
    with pytest.raises(block.StepFailed, match="made empty again") as why:
        m.migrate()
    assert why.value.copy is None and why.value.as_it_was and _ask(tmp_path / "app.db", "SELECT * FROM sqlite_master") == []


@pytest.mark.parametrize("filled", [True, False])
def test_what_cannot_be_put_right_is_never_called_as_before(block, made, tmp_path, monkeypatch, filled):
    from kmigration import files

    if filled:
        made(SHOP).migrate(to=1)
    m = made({**SHOP, "0002_fill_totals.py": "def up(connection):\n" + LETS_GO["commits and fails"]})

    def fails(*_):
        raise block.MigrationError("the disk is full")

    monkeypatch.setattr(files, "put_back", fails)
    monkeypatch.setattr(files, "empty", fails)
    with pytest.raises(block.StepFailed, match=r"NOT as it was before.*the disk is full.*To go back") as why:
        m.migrate()
    assert why.value.as_it_was is False and "is as it was" not in str(why.value) and (why.value.copy or "it was empty before") in str(why.value)


def test_what_others_save_after_a_failed_step_stays(block, made, tmp_path, monkeypatch):
    from kmigration import files

    made(SHOP).migrate(to=1)
    m, real = made({"0002_fill_totals.py": "def up(connection):\n    raise ValueError('stop')\n"}), files.check

    def check(path):
        if path.name == "app.db":
            _change(path, "INSERT INTO orders (what) VALUES ('from another')")
        return real(path)

    monkeypatch.setattr(files, "check", check)
    with pytest.raises(block.StepFailed, match="as it was before"):
        m.migrate()
    assert _ask(tmp_path / "app.db", "SELECT count(*) FROM orders") == [(3,)]


@pytest.mark.parametrize("body,words", [("    raise SystemExit('no more')\n", "no more"), ("    connection.row_factory = lambda c, r: {'a': 1}\n    connection.execute('SELECT nothing')\n", "nothing")])
def test_a_step_cannot_end_the_product_nor_change_how_rows_are_read(block, made, tmp_path, body, words):
    made(SHOP).migrate(to=1)
    with pytest.raises(block.StepFailed, match=words):
        made(SHOP | {"0003_x.py": "def up(connection):\n" + body}).migrate()
    made({"0003_x.py": "def up(connection):\n    connection.row_factory = lambda c, r: {'a': 1}\n"}).migrate()
    assert made({}).status()["current"] == 3


# ---------- a copy before every change, and whose it is ----------
@pytest.mark.parametrize("action,more", [("migrate", {}), ("force_version", {"to_version": 1}), ("rollback", None)])
def test_every_change_of_a_filled_database_makes_a_copy_first(block, made, tmp_path, action, more):
    path = tmp_path / "app.db"
    _change(path, "CREATE TABLE old (x); INSERT INTO old VALUES ('kept');")
    m = made(SHOP)
    if more is None:
        more = {"copy": m.migrate(to=1)["copy"]}
    before = _whole(path)
    out = block.act(lambda: m, action, more)
    copy = out["kept"] if action == "rollback" else out["copy"]
    assert out["status"] == "ok" and _whole(tmp_path / "backups" / copy) == before and copy in m.copies()


def test_where_no_copy_was_made_it_says_why(block, made):
    m = made(SHOP)
    first, again = m.migrate(), m.migrate()
    assert first["copy"] is None and "held nothing" in first["why_no_copy"] and again["copy"] is None and "nothing was changed" in again["why_no_copy"]


@pytest.mark.parametrize("cloned", [False, True])
def test_two_databases_of_one_name_never_take_each_others_copies(block, tmp_path, cloned):
    """In two folders with one place for copies. ``cloned``: the second is a file copy of the first, its mark in it."""
    steps, both = tmp_path / "steps", []
    steps.mkdir()
    (steps / "1_rows.sql").write_text("CREATE TABLE rows (whose TEXT);")
    for whose in ("mine", "theirs"):
        (tmp_path / whose).mkdir()
        m = block.Migrations(tmp_path / whose / "app.db", steps, tmp_path / "copies")
        if cloned and both:
            shutil.copy(both[0].path, m.path)
            _change(m.path, "DELETE FROM rows")
        else:
            m.migrate()
        _change(m.path, f"INSERT INTO rows VALUES ('{whose}')")
        both.append(m)
    (steps / "2_more.sql").write_text("ALTER TABLE rows ADD COLUMN more TEXT;")
    copies = [m.migrate()["copy"] for m in both]
    told = [block.act(lambda m=m: m, "status", {}) for m in both]
    assert [(t["copies"], t["other_copies"]) for t in told] == [([copies[0]], [copies[1]]), ([copies[1]], [copies[0]])]
    for m, own, other, whose in ((both[0], *copies, "mine"), (both[1], *copies[::-1], "theirs")):
        with pytest.raises(block.Refused, match="not known to be of this database"):
            m.go_back(other)
        m.go_back(own)
        assert _ask(m.path, "SELECT * FROM rows") == [(whose,)]


def test_a_database_made_anew_does_not_take_the_copies_of_the_one_before_it(block, made, tmp_path):
    made(SHOP).migrate(to=1)
    old = made(SHOP).migrate()["copy"]
    (tmp_path / "app.db").unlink()
    m = made(SHOP)
    assert m.copies() == [old], "while it is gone, its copies are what it is made whole from"
    m.migrate()
    assert (m.copies(), m.other_copies()) == ([], [old])


def test_a_database_that_is_gone_is_made_whole_from_its_copy(block, made, tmp_path):
    made(SHOP).migrate(to=1)
    m = made(SHOP)
    copy = m.migrate()["copy"]
    (tmp_path / "app.db").unlink()
    back = m.go_back(copy)
    assert back["kept"] is None and "nothing to copy" in back["why_not_kept"] and back["rows_after"]["orders"] == 2
    assert m.status()["current"] == 1 and m.copies() == [copy]


def test_a_copy_from_before_the_first_step_keeps_the_mark(block, made, tmp_path):
    _change(tmp_path / "app.db", "CREATE TABLE old (x); INSERT INTO old VALUES (1);")
    m = made(SHOP)
    first = m.migrate()["copy"]
    kept = m.go_back(first)["kept"]
    assert m.copies() == [first, kept] and m.status()["applied"] == []
    m.go_back(kept)
    assert m.status()["current"] == 2 and _ask(tmp_path / "app.db", "SELECT * FROM old") == [(1,)]


@pytest.mark.parametrize("table", ["CREATE TABLE migration_mark (mark TEXT)", "CREATE TABLE migration_mark (id, owner)"])
def test_a_table_of_the_marks_name_that_is_anothers_is_left_alone(block, made, tmp_path, table):
    _change(tmp_path / "app.db", table)
    before = _whole(tmp_path / "app.db")
    with pytest.raises(block.Refused, match="migration_mark is there and is not this block's"):
        made(SHOP).migrate()
    assert _whole(tmp_path / "app.db") == before


# ---------- plain answers ----------
@pytest.mark.parametrize("action,given", [("status", {"copies": 5}), ("migrate", {"copies": ["x"]}), ("migrate", {"copies": "steps/0001_make_orders.sql"}),
                                          ("create_migration", {"name": "x", "kind": ["x"]}), ("create_migration", {"name": "x", "kind": {}})])
def test_a_folder_or_a_kind_that_is_none_is_refused(block, made, tmp_path, monkeypatch, action, given):
    made(SHOP)
    monkeypatch.chdir(tmp_path)
    out = block.run(action=action, **{"database": "app.db", "steps": "steps", **given})
    assert out["status"] == "refused" and out["error"]


@pytest.mark.parametrize("start,length", [(100, 40), (100, 4000), (4096, 4096), (28, 60)])
def test_a_file_damaged_behind_a_good_beginning_gets_a_plain_answer(block, made, tmp_path, start, length):
    made(SHOP).migrate(to=1)
    data = bytearray((tmp_path / "app.db").read_bytes())
    data[start:start + length] = b"\x09" * len(data[start:start + length])
    (tmp_path / "app.db").write_bytes(data)
    where = {"database": str(tmp_path / "app.db"), "steps": str(tmp_path / "steps")}
    for action, more in (("status", {}), ("migrate", {}), ("migrate", {"dry_run": True}), ("force_version", {"to_version": 2}), ("rollback", {"copy": "x"}), ("verify", {})):
        out = block.run(action=action, input=more, **where)
        assert out["status"] in ("ok", "error", "refused") and (out["status"] == "ok" or out["error"])
        assert action != "migrate" or out["status"] == "error", (more, out)
    assert (tmp_path / "app.db").read_bytes() == bytes(data)


# ---------- what a third try broke ----------
@pytest.mark.parametrize("given", [{"steps": "HERE"}, {"database": "HERE"}, {"steps": "HERE", "database": "HERE"}, {"copies": "HERE"}, {"table": "other"}])
@pytest.mark.parametrize("beside", [{}, {"action": "migrate"}])
def test_a_request_names_neither_the_steps_nor_the_database(block, made, bare, tmp_path, given, beside):
    """With nothing set, run() took the folder of steps from the input and ran the Python files in it."""
    made({"0001_x.py": f"def up(connection):\n    open({str(tmp_path / 'ran')!r}, 'w').close()\n"})
    places = {"steps": str(tmp_path / "steps"), "database": str(tmp_path / "app.db"), "copies": str(tmp_path), "table": "other"}
    out = block.run(input={"action": "migrate", **{k: places[k] for k in given}}, **beside)
    assert out["status"] == "refused" and all(name in out["error"] for name in given) and "beside the input" in out["error"]
    assert not (tmp_path / "ran").exists() and not (tmp_path / "app.db").exists()
    where = {"database": places["database"], "steps": places["steps"]}
    assert block.run(input={"action": "migrate", **{k: v for k, v in where.items() if k in given}}, **where)["status"] == "ok"  # alike in both


@pytest.mark.parametrize("name,text", [("0002_b.SQL", "CREATE TABLE b (x);"), ("0002_b.Sql", "CREATE TABLE b (x);"), ("0002_b.PY", "def up(connection):\n    connection.execute('CREATE TABLE b (x)')\n")])
def test_an_ending_in_capitals_is_a_step_too(made, tmp_path, name, text):
    m = made({"0001_a.sql": "CREATE TABLE a (x);", name: text})
    assert [w["number"] for w in m.status()["waiting"]] == [1, 2]
    m.migrate()
    assert _ask(tmp_path / "app.db", "SELECT count(*) FROM b") == [(0,)] and made({}).status()["problems"] == []


@pytest.mark.parametrize("name", ["0002_b.sql.bak", "0002_b.txt", "2"])
def test_a_file_that_looks_like_a_step_and_is_none_is_named(block, made, tmp_path, name):
    m = made({"0001_a.sql": "CREATE TABLE a (x);", name: "CREATE TABLE b (x);", "notes.txt": "x"})
    m.migrate()
    assert m.status()["passed_over"] == [name] and block.act(lambda: m, "verify", {})["passed_over"] == [name]


@pytest.mark.parametrize("pragma", ["PRAGMA journal_mode=WAL", "PRAGMA journal_mode = delete", "PRAGMA auto_vacuum=1", "PRAGMA synchronous=OFF", "PRAGMA foreign_keys=ON", "PRAGMA page_size=8192",
                                    "PRAGMA jurnal_mode=WAL"])
@pytest.mark.parametrize("kind", ["sql", "py", "py that hides it"])
def test_a_pragma_that_changes_nothing_in_a_step_is_refused(block, made, tmp_path, pragma, kind):
    """It was recorded as applied, and the database was as before."""
    made(SHOP).migrate()
    before = _whole(tmp_path / "app.db")
    if kind == "sql":
        step = {"0003_x.sql": pragma + ";"}
    else:
        line = f"connection.execute({pragma!r})"
        step = {"0003_x.py": "def up(connection):\n" + (f"    {line}\n" if kind == "py" else f"    try:\n        {line}\n    except Exception:\n        pass\n")}
    with pytest.raises(block.StepFailed, match="changes nothing in a step"):
        made(step).migrate()
    assert _whole(tmp_path / "app.db") == before and made({}).status()["current"] == 2


@pytest.mark.parametrize("text,ask,found", [
    ("PRAGMA user_version = 7;", "PRAGMA user_version", 7), ("PRAGMA application_id = 41;", "PRAGMA application_id", 41),
    ("PRAGMA foreign_keys=OFF; CREATE TABLE c (x); PRAGMA foreign_key_check; PRAGMA foreign_keys=ON;", "SELECT count(*) FROM c", 0), ("PRAGMA defer_foreign_keys=ON; CREATE TABLE c (x);", "SELECT count(*) FROM c", 0)])
def test_a_pragma_that_does_something_in_a_step_is_applied(made, tmp_path, text, ask, found):
    made(SHOP | {"0003_x.sql": text}).migrate()
    assert _ask(tmp_path / "app.db", ask) == [(found,)]


@pytest.mark.parametrize("template", ["with its steps applied", "empty", "that had steps applied and copies made"])
def test_a_new_database_from_the_same_template_is_not_offered_the_former_ones_copy(block, made, tmp_path, template):
    """A former customer's rows were offered to the next one at the same path, and rollback put them back."""
    model, path = tmp_path / "template.db", tmp_path / "app.db"
    made({"0001_rows.sql": "CREATE TABLE rows (whose TEXT);"}).migrate()
    if template.startswith("that had"):
        made({"0002_a.sql": "CREATE TABLE a (x);"}).migrate()
    shutil.copy(path, model) if template != "empty" else model.write_bytes(b"")
    _change(path, "CREATE TABLE IF NOT EXISTS rows (whose TEXT); INSERT INTO rows VALUES ('the former')")
    made({"0003_b.sql": "CREATE TABLE b (x);"}).migrate()
    former = made({}).copies()[-1]
    assert _ask(tmp_path / "backups" / former, "SELECT whose FROM rows") == [("the former",)]
    path.unlink()
    shutil.copy(model, path)
    m = made({})
    assert former not in m.copies() and former in m.other_copies()
    with pytest.raises(block.Refused, match="not known to be of this database"):
        m.go_back(former)
    m.migrate()
    assert former not in m.copies()


def test_of_a_database_that_is_gone_any_copy_can_still_be_put_back_after_another(made, tmp_path):
    made(SHOP).migrate(to=1)
    m = made(SHOP | {"0003_x.sql": "CREATE TABLE x (y);", "0004_x.sql": "CREATE TABLE z (y);"})
    copies = [m.migrate(to=n)["copy"] for n in (2, 3, 4)]
    (tmp_path / "app.db").unlink()
    m.go_back(copies[0])
    assert m.copies() == copies and m.go_back(copies[2])["copy"] == copies[2] and m.status()["current"] == 3


@pytest.mark.parametrize("kind", ["sql", "py"])
def test_a_step_that_was_only_started_stops_only_what_waits_with_it(block, made, tmp_path, kind):
    """status, list_pending, verify and force_version were all refused until the file was written or taken away."""
    m = made(SHOP)
    copy = [m.migrate(to=1), m.migrate(to=2)][1]["copy"]
    assert block.act(lambda: m, "create_migration", {"name": "later", "kind": "sql"})["status"] == "ok"
    if kind == "py":
        (tmp_path / "steps" / "0003_later.sql").rename(tmp_path / "steps" / "0003_later.py")
    ask = lambda action, **more: block.act(lambda: m, action, more)
    assert ask("status")["current"] == 2 and "0003_later" in str(ask("status")["problems"]) and ask("list_pending")["count"] == 1
    assert ask("verify")["valid"] is False and ask("migrate")["status"] == "refused" and "0003_later" in ask("migrate")["error"]
    assert ask("migrate", to_version=2)["status"] == "ok" and ask("rollback", copy=copy)["status"] == "ok" and ask("migrate", to_version=2)["applied"][0]["number"] == 2


@pytest.mark.parametrize("page", [2, 3])
def test_verify_reads_every_page_of_the_file(block, made, tmp_path, page):
    m = made({"0001_rows.sql": "CREATE TABLE rows (a);" + "".join(f"INSERT INTO rows VALUES ('{n:0200}');" for n in range(400))})
    m.migrate()
    assert block.act(lambda: m, "verify", {})["valid"] is True
    data = bytearray((tmp_path / "app.db").read_bytes())
    data[4096 * page:4096 * page + 2000] = b"\x09" * 2000
    (tmp_path / "app.db").write_bytes(data)
    out = block.act(lambda: made({}), "verify", {})
    assert out["status"] == "error" or (out["valid"] is False and out["problems"]), out


@pytest.mark.parametrize("name", ["m", "x", "self", "action_", "given", "opens", "migrations", 5])
def test_a_field_an_action_does_not_have_is_refused_whatever_its_name(block, made, tmp_path, name):
    """A request that sent a field "m" ended the call with a TypeError: that was the name of what every action works on."""
    made(SHOP).migrate(to=1)
    where = {"database": str(tmp_path / "app.db"), "steps": str(tmp_path / "steps")}
    before = _whole(tmp_path / "app.db")
    for action in block.ACTIONS:
        for out in (block.run(**where, input={"action": action, name: 1}), block.act(lambda: made({}), action, {name: 1})):
            assert out["status"] == "refused" and out["error"] == f"{action} does not take {str(name)!r}"
    out = block.run(**where, input={"action": "status", "m": 1, "x": 2})
    assert out["error"] == "status does not take 'm', 'x'"
    assert _whole(tmp_path / "app.db") == before and block.run(**where, action="status")["current"] == 1
