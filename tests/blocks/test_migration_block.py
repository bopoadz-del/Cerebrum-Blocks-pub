"""The migration block as a product uses it: a copy of its folder, and real SQLite files."""

from __future__ import annotations

import asyncio
import importlib.util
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
    assert out == {"applied": [{"number": 2, "name": "fill_totals"}], "copy": None, "tried_only": True} and (tmp_path / "app.db").read_bytes() == before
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
    for ask in (lambda m: m.migrate(), lambda m: m.status()):
        with pytest.raises(block.Refused, match=words):
            ask(made(steps))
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
    assert _whole(tmp_path / "app.db") == late and m.status()["current"] == 2
    m.go_back(copy)
    m.migrate()
    assert [t for (t,) in _ask(tmp_path / "app.db", "SELECT total FROM orders ORDER BY id")] == [750, 1998, 500]


def test_a_database_that_had_its_tables_before_is_adopted(block, made, tmp_path):
    _change(tmp_path / "app.db", "CREATE TABLE orders (id INTEGER PRIMARY KEY, what TEXT, pieces INTEGER, cents INTEGER); INSERT INTO orders VALUES (1, 'rope', 6, 70);")
    m = made(SHOP)
    assert m.adopt(1) == {"adopted": [{"number": 1, "name": "make_orders"}]}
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
    assert block.run(input={"action": "migrate", "to_version": 1, **where})["migrations_run"] == 1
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
