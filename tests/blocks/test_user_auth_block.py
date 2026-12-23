"""The sign-in block as a product uses it: its folder copied away from the Store, people saved on disk.

SQLite always. With STORE_TEST_POSTGRES set to an empty test database's address, the same tests run on PostgreSQL too.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[2]
POSTGRES = os.environ.get("STORE_TEST_POSTGRES", "")
SECRET = "".join(chr(ord("a") + (n * 7) % 26) for n in range(40))  # for these tests only
OTHER_SECRET = SECRET[::-1]
ANA, BEN = ("ana@example.com", "correct horse battery"), ("ben@example.org", "κωδικός μου 42")
NEW = "another long phrase"


def _load(folder: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, folder / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def vendor(tmp_path_factory):
    folder = tmp_path_factory.mktemp("product") / "vendor"
    for block in ("user_auth", "database"):
        shutil.copytree(ROOT / "block_registry" / block, folder / block, ignore=shutil.ignore_patterns("__pycache__"))
    return folder


@pytest.fixture(scope="module")
def block(vendor):
    module = _load(vendor / "user_auth", "user_auth_block")
    assert Path(sys.modules["kaccounts"].__file__).is_relative_to(vendor), "the code that runs is the block's own"
    return module


@pytest.fixture(autouse=True)
def quick(block, monkeypatch):
    """bcrypt's lowest cost, so the tests do not take minutes; one test below looks at the real one."""
    monkeypatch.setattr(sys.modules["kaccounts.secrets_and_codes"], "ROUNDS", 4)
    monkeypatch.delenv("AUTH_SECRET", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)


class Clock:
    now = 1_800_000_000

    def __call__(self):
        return self.now


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture(params=["sqlite", "postgresql"] if POSTGRES else ["sqlite"])
def setting(request, tmp_path, block):
    if request.param == "sqlite":
        return str(tmp_path / "data" / "app.db")
    engine = create_engine(POSTGRES.replace("postgres://", "postgresql://").replace("postgresql://", "postgresql+psycopg://"))
    sys.modules["kaccounts.tables"].TABLES.drop_all(engine)
    engine.dispose()
    return POSTGRES


@pytest.fixture()
def accounts(block, setting, clock):
    made = block.Accounts(setting, SECRET, clock=clock)
    for email, password in (ANA, BEN):
        made.register(email, password)
    yield made
    made.close()


@pytest.fixture()
def refused(block):
    def refusal(call, *given, **named):
        with pytest.raises(block.Refused) as told:
            call(*given, **named)
        assert str(told.value)
        return told.value

    return refusal


def code_at(secret, when):
    return sys.modules["kaccounts.secrets_and_codes"].totp_at(secret, when)


def test_two_people_sign_in_and_each_token_is_their_own(accounts, refused):
    pairs = {email: accounts.sign_in(email.upper() + " ", password) for email, password in (ANA, BEN)}
    for email, pair in pairs.items():
        me = accounts.who(pair["access_token"])
        assert (me["email"], me["role"], me["session"]) == (email, "user", pair["session"])
        assert "password" not in " ".join(me) and pair["expires_in"] == 900
        claims = json.loads(base64.urlsafe_b64decode(pair["access_token"].split(".")[1] + "=="))
        assert claims["exp"] - claims["iat"] == 900 and claims["sub"] == me["id"]
    ana, ben = pairs[ANA[0]], pairs[BEN[0]]
    # neither can end the other's session, and each sees their own only
    for me, other in ((ana, ben), (ben, ana)):
        assert refused(accounts.end_session, me["access_token"], other["session"]).code == "unknown session"
        assert [s["session"] for s in accounts.sessions(me["access_token"])] == [me["session"]]
    assert accounts.who(ana["access_token"]) and accounts.who(ben["access_token"])


def test_nothing_that_opens_a_door_is_saved_as_it_is(block, tmp_path, clock):
    file = tmp_path / "app.db"
    accounts = block.Accounts(file, SECRET, clock=clock)
    accounts.register(*ANA)
    pair, link = accounts.sign_in(*ANA), accounts.start_reset(ANA[0])
    accounts.register(*BEN)
    waiting, on = accounts.start_totp(BEN[0])["secret"], accounts.start_totp(ANA[0])["secret"]
    accounts.confirm_totp(ANA[0], code_at(on, clock.now))
    accounts.close()
    with sqlite3.connect(file) as raw:
        everything = " ".join(str(row) for (name,) in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() for row in raw.execute(f'SELECT * FROM "{name}"'))
    raw.close()
    assert ANA[0] in everything and "$2b$04$" in everything
    raw_file = b"".join(f.read_bytes() for f in tmp_path.iterdir())
    for secret in (ANA[1], pair["refresh_token"], pair["access_token"], link["token"], SECRET, waiting, on):
        assert secret not in everything and secret.encode() not in raw_file
        assert base64.b32decode(secret) not in raw_file if secret in (waiting, on) else True


def test_wrong_password_and_unknown_email_get_the_same_answer(accounts, refused, monkeypatch):
    codes, checked = sys.modules["kaccounts.secrets_and_codes"], []
    real = codes.bcrypt.checkpw
    monkeypatch.setattr(codes.bcrypt, "checkpw", lambda *given: checked.append(1) or real(*given))
    wrong, unknown = refused(accounts.sign_in, ANA[0], "not the one"), refused(accounts.sign_in, "nobody@example.com", "not the one")
    assert (wrong.code, str(wrong)) == (unknown.code, str(unknown)) == ("invalid credentials", "the email or the password is wrong")
    assert len(checked) == 2, "the same work is done for an email that is not here"
    assert refused(accounts.sign_in, ANA[0], ANA[1] + "x" * 60).code == "invalid credentials"


def test_a_refresh_token_works_once_and_a_copy_ends_the_session(accounts, refused, clock):
    first = accounts.sign_in(*ANA)
    clock.now += 901
    assert refused(accounts.who, first["access_token"]).code == "not signed in"
    second = accounts.refresh(first["refresh_token"])
    assert accounts.who(second["access_token"])["email"] == ANA[0] and second["session"] == first["session"]
    apart = accounts.sign_in(*ANA)
    assert refused(accounts.refresh, first["refresh_token"]).code == "invalid refresh token"
    assert refused(accounts.refresh, second["refresh_token"]).code == "invalid refresh token"
    assert refused(accounts.who, second["access_token"]).code == "not signed in"
    assert accounts.who(apart["access_token"]), "another session of the same person goes on"
    clock.now += 604_801
    assert refused(accounts.refresh, apart["refresh_token"]).code == "invalid refresh token"
    accounts.sign_in(*ANA)
    assert len(accounts.sessions(accounts.sign_in(*ANA)["access_token"])) == 2, "what has run out is cleared away"


def test_the_same_refresh_token_at_the_same_moment_gives_one_pair(accounts, block):
    token, won, lost = accounts.sign_in(*ANA)["refresh_token"], [], []
    gate = threading.Barrier(6)

    def go():
        gate.wait()
        try:
            won.append(accounts.refresh(token))
        except block.Refused as error:
            lost.append(error.code)

    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(won) == 1 and lost == ["invalid refresh token"] * 5


def test_signing_out_ends_one_session_or_all(accounts, refused):
    one, two, three = (accounts.sign_in(*ANA, device=d) for d in ("laptop", "phone", "tablet"))
    assert {(s["device"], s["this"]) for s in accounts.sessions(one["access_token"])} == {("laptop", True), ("phone", False), ("tablet", False)}
    accounts.sign_out(one["access_token"])
    for call, given in ((accounts.who, one["access_token"]), (accounts.refresh, one["refresh_token"]), (accounts.sign_out, one["access_token"])):
        refused(call, given)
    accounts.sign_out(refresh_token=two["refresh_token"])
    refused(accounts.who, two["access_token"])
    refused(accounts.sign_out, refresh_token=two["refresh_token"])
    four, ben = accounts.sign_in(*ANA), accounts.sign_in(*BEN)
    assert accounts.end_session(three["access_token"], four["session"]) == {"ended": 1}
    accounts.sign_in(*ANA)
    assert accounts.end_all_sessions(accounts.who(three["access_token"])["id"]) == {"ended": 2}
    refused(accounts.who, three["access_token"])
    assert accounts.who(ben["access_token"])


def together(*works):
    """Each work in a thread of its own, at one moment; what each gave, or the error it ended in."""
    gate, out = threading.Barrier(len(works)), [None] * len(works)

    def go(n, work):
        gate.wait()
        try:
            out[n] = work()
        except Exception as error:  # noqa: BLE001 - told by the test
            out[n] = error

    threads = [threading.Thread(target=go, args=given) for given in enumerate(works)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return out


def test_right_passwords_at_the_same_moment_are_all_let_in(accounts):
    for _ in range(6):
        for (email, password), many in ((ANA, 8), (BEN, 12)):
            came = together(*[lambda: accounts.sign_in(email, password)] * many)
            assert [c for c in came if isinstance(c, Exception)] == [] and len({c["session"] for c in came}) == many


def test_a_right_password_among_many_guesses_is_no_way_round_the_wait(accounts, block, clock):
    for (email, password), wrong in ((ANA, 11), (BEN, 7)):
        came = together(*[lambda n=n: accounts.sign_in(email, f"guess number {n}") for n in range(wrong)], lambda: accounts.sign_in(email, password))
        codes = [getattr(c, "code", "in") for c in came]
        assert codes.count("invalid credentials") <= 10 and set(codes[:-1]) <= {"invalid credentials", "too many tries"} and codes[-1] in ("in", "too many tries")
        if codes[-1] != "in":
            assert codes.count("invalid credentials") == 5
        clock.now += 900


def test_two_requests_at_once_leave_one_link(block, accounts, refused, setting):
    for (email, _), start, finish, many in ((ANA, "start_reset", lambda t: accounts.finish_reset(t, NEW), 2), (BEN, "start_reset", lambda t: accounts.finish_reset(t, NEW), 5),
                                            (BEN, "start_confirm", lambda t: accounts.confirm_email(t), 3)):
        for _ in range(6):
            if start == "start_confirm":  # the reset proved the email: another person each time
                email = f"p{time.perf_counter_ns()}@example.com"
                accounts.register(email, NEW)
            links = [link["token"] for link in together(*[lambda: getattr(accounts, start)(email)] * many)]
            with accounts.engine.connect() as c:
                kept = [row[0] for row in c.execute(text("SELECT digest FROM auth_links"))]
            assert len(kept) == 1, "the newest link only"
            works = [t for t in links if sys.modules["kaccounts.secrets_and_codes"].digest(t) in kept]
            for other in set(links) - set(works):
                assert refused(finish, other).code == "invalid link"
            finish(works[0])


def test_changes_to_the_same_people_never_wait_for_each_other_in_a_ring(accounts, block):
    people = [ANA[0], BEN[0], "cy@example.net"]
    accounts.register(people[2], NEW)
    end, faults = time.monotonic() + 6, []

    def one(n):
        done = 0
        while time.monotonic() < end:
            person = people[(n + done) % 3]
            acts = (lambda: accounts.finish_reset(accounts.start_reset(person)["token"], NEW), lambda: accounts.unblock(accounts.block(person)["id"]),
                    lambda: accounts.refresh(accounts.sign_in(person, NEW)["refresh_token"]), lambda: accounts.end_all_sessions(person),
                    lambda: accounts.sign_in(person, "wrong one"), lambda: accounts.confirm_email(accounts.start_confirm(person)["token"]))
            try:
                acts[(n * 5 + done // 2) % len(acts)]()
            except block.Refused:
                pass
            except Exception as error:  # noqa: BLE001 - told by the test
                faults.append(repr(error))
            done += 1
        return done

    assert sum(together(*[lambda n=n: one(n) for n in range(12)])) > 100 and faults == []


def test_who_waits_too_long_is_told_to_try_again_and_then_can(accounts, block, setting, clock, monkeypatch):
    monkeypatch.setattr(sys.modules["kaccounts.tables"], "WAIT_S", 1)
    other = block.Accounts(setting, SECRET, clock=clock)
    with accounts.engine.connect() as c, c.begin():
        c.execute(text("UPDATE auth_people SET name = 'held'"))
        for call in (lambda: other.block(ANA[0]), lambda: other.start_reset(BEN[0]), lambda: other.sign_in(*ANA)):
            took = together(call)[0]  # in a thread of its own, as another request is
            assert isinstance(took, block.TryAgain) and "nothing" in str(took) and "rocess" not in str(took)
            assert sys.modules["kaccounts.actions"].told(took)["try_again"] is True
    assert other.block(ANA[0])["blocked"] is True and other.sign_in(*BEN)
    other.close()


def test_inside_the_products_own_transaction(vendor, block, tmp_path, setting, clock, refused):
    """In SQLite it would wait 30 seconds for itself; in PostgreSQL it is a change of its own."""
    database = _load(vendor / "database", "database_block_inside").Database(setting)
    accounts = block.Accounts(engine=database.engine, secret=SECRET, clock=clock)
    accounts.register(*BEN)
    database.create_table("own_orders", {"person": "text"})
    started = time.monotonic()
    with database.transaction() as t:
        t.insert("own_orders", {"person": "x"})
        if database.backend == "sqlite":
            for call in (lambda: accounts.register(*ANA), lambda: accounts.sign_in(*BEN), lambda: accounts.block(BEN[0])):
                assert "a transaction is open" in str(refused(call))
            assert accounts.person(BEN[0])["blocked"] is False, "a reader need not wait"
        else:
            assert accounts.register(*ANA) and accounts.sign_in(*BEN)
    assert time.monotonic() - started < 10
    assert database.backend == "postgresql" or accounts.register(*ANA)
    assert accounts.sign_in(*ANA)
    with database.transaction() as t:
        t.delete("own_orders", {"person": "x"})
        assert not isinstance(together(lambda: accounts.person(ANA[0]))[0], Exception)
    database.close()


def test_the_products_own_engine_with_nothing_set_up_loses_no_wrong_try(block, tmp_path, clock):
    engine = create_engine(f"sqlite:///{(tmp_path / 'own.db').as_posix()}", connect_args={"timeout": 30})
    accounts = block.Accounts(engine=engine, secret=SECRET, clock=clock)
    accounts.register(*ANA)
    came = together(*[lambda n=n: accounts.sign_in(ANA[0], f"guess number {n}") for n in range(9)])
    assert sorted(c.code for c in came) == ["invalid credentials"] * 5 + ["too many tries"] * 4
    engine.dispose()

def test_a_new_password_ends_the_other_sessions_and_old_links(accounts, refused):
    here, there = accounts.sign_in(*ANA), accounts.sign_in(*ANA)
    link = accounts.start_reset(ANA[0])["token"]
    for old, new, why in (("wrong one", NEW, "invalid credentials"), (ANA[1], ANA[1], "bad input"), (ANA[1], "short", "bad input"), ("", NEW, "bad input"), (None, NEW, "bad input")):
        assert refused(accounts.change_password, here["access_token"], old, new).code == why
    assert accounts.who(there["access_token"]), "a refused change ends nothing"
    assert accounts.change_password(here["access_token"], ANA[1], NEW) == {"changed": True, "ended": 1}
    assert accounts.who(here["access_token"])
    refused(accounts.who, there["access_token"])
    refused(accounts.refresh, there["refresh_token"])
    assert refused(accounts.finish_reset, link, "yet another phrase").code == "invalid link"
    assert refused(accounts.sign_in, *ANA).code == "invalid credentials"
    assert accounts.sign_in(ANA[0], NEW) and accounts.sign_in(*BEN)


def test_a_reset_link_works_once_for_its_own_person(accounts, refused, clock):
    session = accounts.sign_in(*ANA)
    assert accounts.start_reset("nobody@example.com") == {"email": "nobody@example.com", "token": None}
    older, link = (accounts.start_reset(ANA[0])["token"] for _ in range(2))
    assert refused(accounts.finish_reset, older, NEW).code == "invalid link", "only the newest link works"
    refused(accounts.finish_reset, link, "short")  # and the link is not used up by it
    assert refused(accounts.confirm_email, link).code == "invalid link"
    assert refused(accounts.finish_reset, session["access_token"], NEW).code == "invalid link"
    assert refused(accounts.who, link).code == "not signed in"
    assert accounts.finish_reset(link, NEW) == {"changed": True, "ended": 1}
    refused(accounts.who, session["access_token"])
    assert refused(accounts.finish_reset, link, "yet another phrase").code == "invalid link"
    assert accounts.sign_in(ANA[0], NEW) and accounts.sign_in(*BEN)
    late = accounts.start_reset(BEN[0])["token"]
    clock.now += 3_600
    assert refused(accounts.finish_reset, late, NEW).code == "invalid link"


def test_wrong_tries_in_a_row_must_wait_longer_each_time(accounts, refused, clock):
    for email in (ANA[0], "nobody@example.com"):  # the wait does not tell who has an account
        assert [refused(accounts.sign_in, email, "wrong one").code for _ in range(5)] == ["invalid credentials"] * 5
        told = refused(accounts.sign_in, email, ANA[1])
        assert (told.code, told.wait_s) == ("too many tries", 30)
        clock.now += 30
        assert refused(accounts.sign_in, email, "wrong one").code == "invalid credentials"
        assert refused(accounts.sign_in, email, "wrong one").wait_s == 60
    assert accounts.sign_in(*BEN), "another person is not held up"
    clock.now += 60
    assert accounts.sign_in(*ANA)
    assert refused(accounts.sign_in, ANA[0], "wrong one").code == "invalid credentials", "a right one starts the count again"
    for _ in range(4):
        refused(accounts.sign_in, ANA[0], "wrong one")
    assert refused(accounts.sign_in, *ANA).code == "too many tries"
    accounts.finish_reset(accounts.start_reset(ANA[0])["token"], NEW)
    assert accounts.sign_in(ANA[0], NEW), "a reset by email ends the wait"


def test_many_guesses_at_once_are_no_way_round_the_wait(accounts, block):
    seen, gate = [], threading.Barrier(12)

    def guess(n):
        gate.wait()
        try:
            accounts.sign_in(ANA[0], f"guess number {n}")
        except block.Refused as error:
            seen.append(error.code)

    threads = [threading.Thread(target=guess, args=(n,)) for n in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(seen) == ["invalid credentials"] * 5 + ["too many tries"] * 7


def test_a_blocked_account_is_out_at_once_and_comes_back(accounts, refused):
    pair, ben, link = accounts.sign_in(*ANA), accounts.sign_in(*BEN), accounts.start_reset(ANA[0])["token"]
    assert accounts.block(ANA[0])["blocked"] is True
    assert refused(accounts.who, pair["access_token"]).code == "not signed in"
    assert refused(accounts.refresh, pair["refresh_token"]).code == "invalid refresh token"
    assert refused(accounts.sign_in, *ANA).code == "account blocked"
    assert refused(accounts.sign_in, ANA[0], "wrong one").code == "invalid credentials", "only the holder of the password is told"
    assert refused(accounts.finish_reset, link, NEW).code == "invalid link" and accounts.start_reset(ANA[0])["token"] is None
    assert accounts.who(ben["access_token"])
    assert accounts.unblock(accounts.person(ANA[0])["id"])["blocked"] is False
    refused(accounts.who, pair["access_token"])
    assert accounts.who(accounts.sign_in(*ANA)["access_token"])


def test_a_stranger_cannot_sign_up_as_an_admin(accounts, refused, block):
    for role in ("admin", "user", ""):
        told = refused(block.act, accounts, "register", {"email": "eve@example.net", "password": NEW, "role": role})
        assert told.code == "bad input" and "role" in str(told)
    assert [p["email"] for p in accounts.people()] == [ANA[0], BEN[0]]
    for email in ("eve@example.net", "zoe@example.org"):
        assert block.act(accounts, "register", {"email": email, "password": NEW})["role"] == "user"
    assert block.act(accounts, "set_role", {"user": "zoe@example.org", "role": "admin"})["role"] == "admin", "the product's own server still can"


def test_a_role_is_refused_what_is_not_its_own(accounts, refused, block, tmp_path):
    ana, ben = accounts.sign_in(*ANA)["access_token"], accounts.sign_in(*BEN)["access_token"]
    accounts.set_role(ANA[0], "admin")
    assert accounts.who(ana, role="admin")["email"] == ANA[0]
    assert refused(accounts.who, ben, role="admin").code == "not allowed"
    accounts.set_role(ANA[0], "user")
    assert refused(accounts.who, ana, role="admin").code == "not allowed", "it holds from the next call"
    for role in ("owner", "", None, 5, ["admin"]):
        refused(accounts.set_role, ANA[0], role)
    own = block.Accounts(tmp_path / "own.db", SECRET, roles=("nurse", "doctor"))
    assert own.register(*ANA)["role"] == "nurse" and own.register(*BEN, role="doctor")["role"] == "doctor"
    refused(own.register, "third@example.com", NEW, role="admin")
    own.close()


def test_two_customers_in_one_database_are_kept_apart(accounts, refused, block, clock):
    north, south = (block.Accounts(engine=accounts.engine, secret=SECRET, customer=c, clock=clock) for c in ("north", "south"))
    north.register(ANA[0], ANA[1])
    south.register(ANA[0], NEW)  # the same email, another person
    in_north, in_south = north.sign_in(*ANA), south.sign_in(ANA[0], NEW)
    for here, mine, theirs, other_password in ((north, in_north, in_south, NEW), (south, in_south, in_north, ANA[1])):
        assert here.who(mine["access_token"])["customer"] == here.customer
        assert refused(here.who, theirs["access_token"]).code == "not signed in"
        assert refused(here.refresh, theirs["refresh_token"]).code == "invalid refresh token"
        assert refused(here.sign_out, refresh_token=theirs["refresh_token"]).code == "not signed in"
        assert refused(here.sign_in, ANA[0], other_password).code == "invalid credentials"
        assert refused(here.end_session, mine["access_token"], theirs["session"]).code == "unknown session"
        assert [p["email"] for p in here.people()] == [ANA[0]]
    their_id = south.person(ANA[0])["id"]
    for call in (north.person, north.block, north.end_all_sessions, north.clear_totp, north.start_totp):
        assert refused(call, their_id).code == "unknown user"
    assert refused(north.finish_reset, south.start_reset(ANA[0])["token"], "yet another phrase").code == "invalid link"
    # what was tried from the other side used nothing up
    assert south.refresh(in_south["refresh_token"]) and north.refresh(in_north["refresh_token"])


def test_a_token_that_was_changed_or_made_elsewhere_is_refused(accounts, refused, block, setting, clock):
    token = accounts.sign_in(*ANA)["access_token"]
    head, body, mark = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=="))

    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    ben = accounts.person(BEN[0])["id"]
    unsigned = part({"alg": "none", "typ": "JWT"})
    for wrong in (f"{head}.{part({**claims, 'sub': ben})}.{mark}", f"{unsigned}.{body}.", f"{unsigned}.{body}.{mark}", f"{head}.{body}.", f"{head}.{body}", token + "x", "", "  ", "a.b.c", "é.é.é", None, 5, [token], b"x"):
        assert refused(accounts.who, wrong).code == "not signed in"
    other = block.Accounts(setting, OTHER_SECRET, clock=clock)
    assert refused(other.who, token).code == "not signed in"
    assert refused(accounts.who, other.sign_in(*ANA)["access_token"]).code == "not signed in"
    other.close()
    assert accounts.who(token)


def test_the_six_digits_are_the_standards_own(block):
    # RFC 6238, appendix B, SHA-1: the last six of the eight digits printed there
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert {t: code_at(secret, t) for t in (59, 1111111109, 1111111111, 1234567890, 2000000000)} == {59: "287082", 1111111109: "081804", 1111111111: "050471", 1234567890: "005924", 2000000000: "279037"}


def test_codes_are_asked_for_once_they_are_confirmed_and_work_once(accounts, refused, clock):
    assert refused(accounts.confirm_totp, ANA[0], "123456").code == "totp not started"
    begun = accounts.start_totp(ANA[0], issuer="Corner Shop")
    assert begun["uri"] == f"otpauth://totp/Corner%20Shop:ana@example.com?secret={begun['secret']}&issuer=Corner%20Shop"
    assert accounts.sign_in(*ANA), "an unfinished set-up locks nobody out"
    far = code_at(begun["secret"], clock.now + 600)
    for wrong in (far, "", None, 123456, "12345", "abcdef", "１２３４５６"):
        assert refused(accounts.confirm_totp, ANA[0], wrong).code == "bad totp code"
    assert accounts.confirm_totp(ANA[0], code_at(begun["secret"], clock.now)) == {"totp_enabled": True}
    assert refused(accounts.start_totp, ANA[0]).code == "not allowed", "codes that are on are not switched off by a new set-up"
    for _ in range(7):
        assert refused(accounts.sign_in, *ANA).code == "mfa required"  # a right password alone: told so, never let in, no wrong try
    assert refused(accounts.sign_in, *ANA, code=code_at(begun["secret"], clock.now)).code == "mfa required", "the code that turned them on is used up"
    clock.now += 30
    assert accounts.sign_in(*ANA, code=code_at(begun["secret"], clock.now))
    assert refused(accounts.sign_in, *ANA, code=code_at(begun["secret"], clock.now)).code == "mfa required", "a code works once"
    clock.now += 30
    assert refused(accounts.sign_in, ANA[0], "wrong one", code=code_at(begun["secret"], clock.now)).code == "invalid credentials"
    assert accounts.sign_in(*ANA, code=code_at(begun["secret"], clock.now + 30)), "a phone half a minute ahead"
    assert accounts.sign_in(*BEN), "nobody else is asked"
    clock.now += 60
    assert refused(accounts.stop_totp, ANA[0], ANA[1], "").code == "mfa required"
    assert accounts.stop_totp(ANA[0], ANA[1], code_at(begun["secret"], clock.now)) == {"totp_enabled": False}
    assert accounts.sign_in(*ANA)


def test_after_another_signing_secret_codes_are_set_up_again(accounts, refused, block, setting, clock):
    secrets_of = {}
    for email, password in (ANA, BEN):
        secrets_of[email] = accounts.start_totp(email)["secret"]
    accounts.confirm_totp(ANA[0], code_at(secrets_of[ANA[0]], clock.now))
    pair = accounts.sign_in(*BEN)
    clock.now += 60
    later = block.Accounts(setting, OTHER_SECRET, clock=clock)
    code = code_at(secrets_of[ANA[0]], clock.now)
    for _ in range(7):  # said only to who has the right password, never let in without, and no wrong try
        told = refused(later.sign_in, *ANA, code=code)
        assert told.code == "totp must be set up again" and "signing secret was changed" in str(told)
    assert refused(later.sign_in, *ANA).code == "mfa required" and refused(later.sign_in, ANA[0], "wrong one", code=code).code == "invalid credentials"
    assert refused(later.stop_totp, *ANA, code).code == refused(later.confirm_totp, BEN[0], code_at(secrets_of[BEN[0]], clock.now)).code == "totp must be set up again"
    assert refused(later.who, pair["access_token"]).code == "not signed in" and later.refresh(pair["refresh_token"])
    later.clear_totp(ANA[0])
    assert later.sign_in(*ANA)
    for email, password in (ANA, BEN):
        begun = later.start_totp(email)["secret"]
        later.confirm_totp(email, code_at(begun, clock.now))
        clock.now += 60
        assert later.sign_in(email, password, code=code_at(begun, clock.now))
    later.close()


def test_a_saved_authenticator_secret_is_of_use_in_its_own_row_only(accounts, refused, clock):
    begun = {email: accounts.start_totp(email)["secret"] for email, _ in (ANA, BEN)}
    for email in begun:
        accounts.confirm_totp(email, code_at(begun[email], clock.now))
    clock.now += 60
    with accounts.engine.begin() as c:  # by hand in the database: Ben's own in Ana's row
        c.execute(text("UPDATE auth_people SET totp_secret = (SELECT totp_secret FROM auth_people WHERE email = :b) WHERE email = :a"), {"a": ANA[0], "b": BEN[0]})
    assert refused(accounts.sign_in, *ANA, code=code_at(begun[BEN[0]], clock.now)).code == "totp must be set up again"
    assert accounts.sign_in(*BEN, code=code_at(begun[BEN[0]], clock.now))
    for damaged in ("", "short", "\u00e9" * 20, begun[ANA[0]]):
        with accounts.engine.begin() as c:
            c.execute(text("UPDATE auth_people SET totp_secret = :t WHERE email = :a"), {"a": ANA[0], "t": damaged})
        if damaged:
            assert refused(accounts.sign_in, *ANA, code=code_at(begun[ANA[0]], clock.now)).code == "totp must be set up again"

def test_guessing_the_code_must_wait_too_and_an_admin_can_clear_it(accounts, refused, clock):
    begun = accounts.start_totp(BEN[0])
    accounts.confirm_totp(BEN[0], code_at(begun["secret"], clock.now))
    far = code_at(begun["secret"], clock.now + 6_000)
    assert [refused(accounts.sign_in, *BEN, code=far).code for _ in range(5)] == ["mfa required"] * 5
    assert refused(accounts.sign_in, *BEN, code=code_at(begun["secret"], clock.now)).code == "too many tries"
    clock.now += 900
    accounts.clear_totp(BEN[0])
    assert accounts.sign_in(*BEN)


def test_an_email_can_be_asked_to_be_confirmed_first(block, tmp_path, refused):
    accounts = block.Accounts(tmp_path / "app.db", SECRET, confirm_first=True)
    for email, password in (ANA, BEN):
        accounts.register(email, password)
        assert refused(accounts.sign_in, email, password).code == "email not confirmed"
    link = accounts.start_confirm(ANA[0])["token"]
    assert refused(accounts.finish_reset, link, NEW).code == "invalid link"
    assert accounts.confirm_email(link)["confirmed"] is True and accounts.sign_in(*ANA)
    refused(accounts.confirm_email, link)
    assert accounts.start_confirm(ANA[0])["token"] is None
    accounts.finish_reset(accounts.start_reset(BEN[0])["token"], NEW)
    assert accounts.sign_in(BEN[0], NEW), "a reset link in the mailbox proves the email as well"
    accounts.close()


@pytest.mark.parametrize("email", [None, "", "  ", 5, "ana", "ana@", "@example.com", "a@b@c", "a b@example.com", "a\n@example.com", "a" * 250 + "@b.co", ["ana@example.com"]])
def test_a_wrong_email_is_refused(accounts, refused, email):
    for call in (lambda: accounts.register(email, NEW), lambda: accounts.sign_in(email, NEW), lambda: accounts.start_reset(email), lambda: accounts.start_confirm(email)):
        assert refused(call).code == "bad input"
    assert len(accounts.people()) == 2


@pytest.mark.parametrize("password", [None, "", " " * 12, 12345678, "short", "x" * 73, "κ" * 37, "with\x00nothing", "new\nline here", "third@example.com", ["a" * 9]])
def test_a_wrong_new_password_is_refused(accounts, refused, password):
    token = accounts.start_reset(ANA[0])["token"]
    assert refused(accounts.register, "third@example.com", password).code == "bad input"
    if password != "third@example.com":
        assert refused(accounts.finish_reset, token, password).code == "bad input"
    assert accounts.sign_in(*ANA)


def test_other_wrong_input(accounts, refused):
    token = accounts.sign_in(*ANA)["access_token"]
    assert refused(accounts.register, ANA[0].upper(), NEW).code == "email already registered"
    for call in (accounts.person, accounts.block, accounts.unblock, accounts.end_all_sessions, accounts.start_totp, accounts.clear_totp):
        assert [refused(call, user).code for user in (None, "", "  ", 5, "nobody", "nobody@example.com")] == ["bad input"] * 4 + ["unknown user"] * 2
    for wrong in (None, "", "  ", 5, "not-a-token", b"x"):
        assert refused(accounts.refresh, wrong).code == "invalid refresh token"
        assert refused(accounts.finish_reset, wrong, NEW).code == refused(accounts.confirm_email, wrong).code == "invalid link"
        refused(accounts.end_session, token, wrong)
    refused(accounts.sign_out)
    for named in ({"limit": 0}, {"limit": True}, {"limit": "5"}, {"offset": -1}):
        refused(accounts.people, **named)
    assert [p["email"] for p in accounts.people(limit=1, offset=1)] == [BEN[0]]


@pytest.mark.parametrize("asked,pages", [({}, [100, 30]), ({"limit": 50}, [50, 50, 30]), ({"limit": 65}, [65, 65]), ({"limit": 500}, [130])])
def test_a_page_of_people_says_how_many_there_are_and_where_the_next_one_starts(accounts, block, asked, pages):
    """Of 130 people 100 came back, with a count of 100 and not a word of the others."""
    with accounts.engine.begin() as c:
        for n in range(128):  # as register saves them, without 128 hashes
            c.execute(text("INSERT INTO auth_people SELECT :id, customer, :email, name, role, password_hash, made_at, confirmed, blocked, NULL, NULL, 0 "
                           "FROM auth_people WHERE email = :of"), {"id": f"id{n}", "email": f"p{n:03}@example.com", "of": ANA[0]})
    seen, offset, sizes = [], 0, []
    while offset is not None:
        answer = block.act(accounts, "people", {**asked, **({"offset": offset} if offset else {})})
        assert answer["total"] == 130 and answer["count"] == len(answer["people"])
        sizes.append(answer["count"])
        seen += [p["email"] for p in answer["people"]]
        offset = answer["next_offset"]
    assert sizes == pages and len(set(seen)) == 130
    assert len(accounts.people()) == 130  # the list itself is whole when no limit is asked
    past = block.act(accounts, "people", {"offset": 130})
    assert (past["people"], past["total"], past["next_offset"]) == ([], 130, None)


@pytest.mark.parametrize("one,other", [("jos\u00e9@example.com", "jose\u0301@example.com"), ("JOSE\u0301@Example.com", "jos\u00e9@example.com"),
                                       ("a@b\u00fccher.example", "a@bu\u0308cher.example"), ("\u1ea1@example.com", "a\u0323@example.com")])
def test_one_address_typed_in_two_forms_is_one_account(accounts, refused, one, other):
    accounts.register(one, NEW)
    assert refused(accounts.register, other, "yet another phrase").code == "email already registered"
    assert accounts.sign_in(other, NEW)["access_token"] and accounts.person(other)["id"] == accounts.person(one)["id"]
    assert accounts.start_reset(other)["token"]


def test_an_account_saved_in_the_other_form_is_still_found(accounts, refused):
    accounts.register("zoe\u0308@example.com", NEW)
    with accounts.engine.begin() as c:
        c.execute(text("UPDATE auth_people SET email = :old WHERE email = :new"), {"old": "zoe\u0308@example.com", "new": "zo\u00eb@example.com"})
    for form in ("zoe\u0308@example.com", "zo\u00eb@example.com"):
        assert accounts.sign_in(form, NEW)["access_token"]
        assert refused(accounts.register, form, NEW).code == "email already registered"


@pytest.fixture(params=["run", "class"])
def ask(request, block, accounts, setting, quick_store, monkeypatch):
    if request.param == "run":
        monkeypatch.setenv("DATABASE_URL", setting)
        monkeypatch.setenv("AUTH_SECRET", SECRET)
        monkeypatch.setattr(block, "Accounts", lambda: sys.modules["kaccounts"].Accounts(clock=accounts._clock))
        return lambda given=None, **beside: block.run(input=given, **beside)
    from app.blocks.user_auth import UserAuthBlock

    store = UserAuthBlock(None, {"jwt_secret": SECRET, "database_url": setting})
    store.accounts()._clock = accounts._clock
    return lambda given=None, **beside: asyncio.run(store.process(given, beside))


def test_what_the_program_says_beside_the_input_is_used_or_the_call_refused(ask, accounts):
    accounts.set_role(BEN[0], "admin")
    ana, ben = (accounts.sign_in(*who)["access_token"] for who in (ANA, BEN))
    assert ask({"access_token": ana}, action="check", role="admin")["error"] == "not allowed"
    assert ask({"access_token": ben}, action="check", role="admin")["email"] == BEN[0]
    assert ask({"access_token": ben}, action="check", role="user")["error"] == "not allowed"
    assert ask({"access_token": ana, "role": "user"}, action="check", role="user")["email"] == ANA[0], "said twice and the same"
    assert ask(None, action="check", access_token=ana)["email"] == ANA[0]
    assert ask({"offset": 1}, action="people", limit=1)["people"][0]["email"] == BEN[0]
    for given, beside in (
        ({"access_token": ana, "role": "user"}, {"action": "check", "role": "admin"}), ({"access_token": ana, "role": None}, {"action": "check", "role": "admin"}),
        ({"access_token": ana}, {"action": "check", "role": None}), ({"access_token": ana, "role": None}, {"action": "check"}), ({"access_token": ana}, {"action": "check", "customer": "north"}),
        ({"access_token": ana}, {"action": "check", "access_token": ben}), ({"user": ANA[0]}, {"action": "block", "user": BEN[0]}), ({"action": "people"}, {"action": "check", "access_token": ana}),
        ({"email": "eve@example.net", "password": NEW}, {"action": "register", "role": "admin"}), ({}, {"action": "people", "customer": "north"}), ({}, {"action": "people", "Limit": 1}), ("x", {"action": "people"}),
    ):
        answer = ask(given, **beside)
        assert answer["status"] == "error" and "id" not in answer and "people" not in answer, (given, beside)
    assert [(p["email"], p["blocked"]) for p in accounts.people()] == [(ANA[0], False), (BEN[0], False)]


def test_text_no_database_can_hold_is_refused_in_every_field(ask, accounts, block):
    pair = accounts.sign_in(*ANA)
    good = {"email": ANA[0], "password": ANA[1], "access_token": pair["access_token"], "refresh_token": "x", "token": "x", "user": ANA[0], "session": pair["session"],
            "old_password": ANA[1], "new_password": NEW, "role": "user", "code": "123456", "mfa_code": "123456", "name": "Ana", "device": "phone", "issuer": "Shop", "limit": 5, "offset": 0}
    for wrong in ("\ud800", "a\x00b", "x" * 100_000):
        assert ask({wrong: 1}, action="people")["status"] == "error"
        for action, (_, needed, more) in block.ACTIONS.items():
            for field in (*needed, *more):
                if (action, field) in (("login", "device"), ("login", "mfa_code")):
                    continue  # what cannot be shown is left out of the device; a code is looked at when codes are on
                answer = ask({**{k: good[k] for k in needed}, field: wrong}, action=action)
                assert answer["status"] == "error" and len(json.dumps(answer, ensure_ascii=False).encode("utf-8")) < 200_500, (action, field)
                accounts.finish_reset(accounts.start_reset(ANA[0])["token"], ANA[1])  # no wait from the wrong tries here
                good["access_token"] = accounts.sign_in(*ANA)["access_token"]
    for roles in (("user", "\ud800"), ("a\x00b",)):
        with pytest.raises(block.Refused):
            type(accounts)(engine=accounts.engine, secret=SECRET, roles=roles)
    with pytest.raises(block.Refused):
        type(accounts)(engine=accounts.engine, secret=SECRET + "\ud800")
    assert [p["email"] for p in accounts.people()] == [ANA[0], BEN[0]]

@pytest.mark.parametrize("secret", [None, "", "   ", 5, "too short", "a" * 40, SECRET[:31]])
def test_without_a_good_signing_secret_nothing_starts(block, refused, tmp_path, secret):
    assert "secret" in str(refused(block.Accounts, tmp_path / "app.db", secret))
    assert not (tmp_path / "app.db").exists()


def test_the_settings(block, refused, tmp_path, monkeypatch):
    assert "no database is set" in str(refused(block.Accounts, None, SECRET))
    for wrong in ("", "  ", 5, "accounts", "sqlite://", "sqlite:///:memory:", "mysql://a/b", "postgresql://user:pw-7@host"):
        assert "pw-7" not in str(refused(block.Accounts, wrong, SECRET))
    for named in ({"access_ttl_s": 0}, {"access_ttl_s": "900"}, {"refresh_ttl_s": True}, {"link_ttl_s": 10**9}, {"roles": ()}, {"roles": "admin"}, {"roles": [5]}, {"customer": None}, {"customer": "  "}, {"engine": "sqlite://"}):
        refused(block.Accounts, None if "engine" in named else tmp_path / "a.db", SECRET, **named)
    monkeypatch.setenv("AUTH_SECRET", SECRET)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'set.db').as_posix()}")
    accounts = block.Accounts()
    accounts.register(*ANA)
    accounts.close()
    assert (tmp_path / "set.db").is_file()
    with pytest.raises(block.AccountsError) as told:
        block.Accounts("postgres://user:pw-7@127.0.0.1:1/shop")
    assert "pw-7" not in str(told.value)
    assert sys.modules["kaccounts.secrets_and_codes"].bcrypt.gensalt(12).startswith(b"$2b$12$")
    assert "\nROUNDS = 12\n" in Path(sys.modules["kaccounts.secrets_and_codes"].__file__).read_text(encoding="utf-8")


def test_beside_the_database_block_in_one_file(vendor, block, tmp_path, clock):
    """One product, one database: its records by one block, its people by the other."""
    database = _load(vendor / "database", "database_block_beside").Database(tmp_path / "app.db")
    accounts = block.Accounts(engine=database.engine, secret=SECRET, clock=clock)
    faults = []
    database.create_table("orders", {"person": {"type": "text", "required": True}, "pieces": "integer"})

    def work(email, password, pieces):
        try:
            accounts.register(email, password)
            for _ in range(4):
                me = accounts.who(accounts.sign_in(email, password)["access_token"])
                database.only(person=me["id"]).insert("orders", {"pieces": pieces})
        except Exception as error:  # noqa: BLE001 - told by the test
            faults.append(error)

    threads = [threading.Thread(target=work, args=(*who, n)) for who, n in ((ANA, 1), (BEN, 5), (("cy@example.net", NEW), 7))]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert faults == []
    for (email, _), pieces in ((ANA, 1), (BEN, 5)):
        mine = database.only(person=accounts.person(email)["id"])
        assert [r["pieces"] for r in mine.read("orders")] == [pieces] * 4
    database.close()


def test_copied_alone_it_runs_and_people_and_sessions_are_there_after_a_restart(tmp_path):
    shutil.copytree(ROOT / "block_registry" / "user_auth", tmp_path / "user_auth", ignore=shutil.ignore_patterns("__pycache__"))
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"} | {"DATABASE_URL": str(tmp_path / "disk" / "app.db"), "AUTH_SECRET": SECRET}

    def process(**given):
        code = "import json, sys; from block import run; print(json.dumps(run(**json.loads(sys.stdin.read())))); assert 'app' not in sys.modules"
        ran = subprocess.run([sys.executable, "-c", code], input=json.dumps(given), cwd=tmp_path / "user_auth", env=env, capture_output=True, text=True, check=False)
        assert ran.returncode == 0, ran.stderr
        return json.loads(ran.stdout)

    assert process(action="register", input={"email": ANA[0], "password": ANA[1]})["email"] == ANA[0]
    pair = process(action="login", input={"email": ANA[0], "password": ANA[1]})
    assert process(action="check", access_token=pair["access_token"])["email"] == ANA[0]
    assert process(action="refresh", refresh_token=pair["refresh_token"])["session"] == pair["session"]
    assert process(action="refresh", refresh_token=pair["refresh_token"])["error"] == "invalid refresh token"
    assert process(action="check", access_token=pair["access_token"])["error"] == "not signed in"
    env.pop("AUTH_SECRET")
    assert "secret is required" in process(action="people")["error"]
    assert process()["status"] == "error"


@pytest.fixture()
def quick_store(monkeypatch):
    """The Store's own import of the same code is another module, so it gets the low cost too."""
    from block_registry.user_auth.kaccounts import secrets_and_codes

    monkeypatch.setattr(secrets_and_codes, "ROUNDS", 4)


async def test_the_stores_block_keeps_its_people(quick_store, tmp_path):
    from app.blocks.user_auth import UserAuthBlock

    config = {"jwt_secret": SECRET, "database_url": str(tmp_path / "store.db")}
    store = UserAuthBlock(None, config)
    assert (await store.process({"action": "register", "email": ANA[0], "password": ANA[1]}))["status"] == "ok"
    pair = await store.process({"email": ANA[0], "password": ANA[1]}, {"action": "login"})
    again = UserAuthBlock(None, config)
    assert (await again.process({"action": "check", "access_token": pair["access_token"]}))["email"] == ANA[0]
    assert (await again.process({"action": "logout", "refresh_token": pair["refresh_token"]})) == {"status": "ok", "ended": 1}
    assert (await store.process({"action": "refresh", "refresh_token": pair["refresh_token"]}))["error"] == "invalid refresh token"
    for _ in range(5):
        await store.process({"action": "login", "email": ANA[0], "password": "wrong one"})
    told = await store.execute({"action": "login", "email": ANA[0], "password": ANA[1]})
    assert told["status"] == "error" and told["result"]["error"] == "too many tries" and 0 < told["result"]["wait_s"] <= 30
    assert (await store.process({"action": "people"}))["count"] == 1


@pytest.mark.parametrize("given", [None, {}, 5, "   ", [], {"action": " "}, {"action": 5}, {"action": "login"}, {"action": "login", "email": "  ", "password": "  "}, {"action": "register", "email": 5, "password": 5},
                                   {"action": "block"}, {"action": "logout"}, {"action": "check", "access_token": 5}, {"action": "people", "limit": "all"}, {"action": "register", "email": ANA[0], "password": ANA[1], "is_admin": True}])
async def test_the_stores_block_never_says_success_on_nothing(quick_store, given, tmp_path):
    from app.blocks.user_auth import UserAuthBlock

    answer = await UserAuthBlock(None, {"jwt_secret": SECRET, "database_url": str(tmp_path / "store.db")}).execute(given)
    assert answer["status"] == "error" and answer["result"]["error"] and "object has no attribute" not in answer["result"]["error"]


async def test_the_stores_block_without_its_settings_says_which(tmp_path):
    from app.blocks.user_auth import UserAuthBlock

    asked = {"action": "login", "email": ANA[0], "password": ANA[1]}
    assert "secret is required" in (await UserAuthBlock().process(asked))["error"]
    assert "no database is set" in (await UserAuthBlock(None, {"jwt_secret": SECRET}).process(asked))["error"]


async def test_the_stores_block_takes_every_setting_or_refuses_it(quick_store, tmp_path):
    from app.blocks.user_auth import UserAuthBlock

    where = {"jwt_secret": SECRET, "database_url": str(tmp_path / "store.db")}
    north, south = (UserAuthBlock(None, {**where, "customer": c, "roles": ["nurse", "doctor"]}) for c in ("north", "south"))
    assert (await north.process({"action": "register", "email": ANA[0], "password": ANA[1]}))["role"] == "nurse"
    assert (await south.process({"action": "people"}))["count"] == 0 and (await north.process({"action": "people"}))["people"][0]["customer"] == "north"
    first = UserAuthBlock(None, {**where, "customer": "west", "confirm_first": True})
    await first.process({"action": "register", "email": ANA[0], "password": ANA[1]})
    assert (await first.process({"action": "login", "email": ANA[0], "password": ANA[1]}))["error"] == "email not confirmed"
    for more in ({"tenant": "north"}, {"secret": SECRET}):
        assert "config takes" in (await UserAuthBlock(None, {**where, **more}).process({"action": "people"}))["error"]
