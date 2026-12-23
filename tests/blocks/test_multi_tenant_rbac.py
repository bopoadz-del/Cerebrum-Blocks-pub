"""multi_tenant_rbac as a product uses it: a copy of its folder, two customers, a restart, and people who try too much."""

from __future__ import annotations

import asyncio
import importlib.util
import shutil
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "block_registry" / "multi_tenant_rbac"


@pytest.fixture(scope="module")
def block(tmp_path_factory):
    """The block away from the Store. Its code must be the copy's own."""
    here = tmp_path_factory.mktemp("product") / "vendor" / "multi_tenant_rbac"
    shutil.copytree(FOLDER, here, ignore=shutil.ignore_patterns("__pycache__"))
    spec = importlib.util.spec_from_file_location("multi_tenant_rbac_copy", here / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    core = sys.modules["tenant_access_core"]
    assert Path(core.__file__).is_relative_to(here)
    assert not [f for f in here.rglob("*.py") if "import app" in f.read_text("utf-8") or "from app" in f.read_text("utf-8")]
    return module


@pytest.fixture
def url(tmp_path):
    return f"sqlite:///{(tmp_path / 'data' / 'access.db').as_posix()}"


@pytest.fixture
def access(block, url):
    """Two unlike customers: a yard with clerks and approvers, and a school with one teacher. Both have a 'north'."""
    made = block.Access(url)
    made.create_customer("yard", "ana", "The yard", permissions=["invoice.read", "invoice.approve"],
                         roles={"clerk": ["invoice.read", "resources.create"],
                                "lead": ["invoice.read", "members.manage", "roles.manage"]})
    made.add_member("yard", "bo", "clerk", asked_by="ana")
    made.add_member("yard", "lea", "lead", asked_by="ana")
    made.create_customer("school", "tom", permissions=["mark.write"])
    made.create_resource("yard", "north", asked_by="ana")
    made.create_resource("school", "north", "North class", asked_by="tom")
    return made


def refused(block, code, call, *args, **kwargs):
    with pytest.raises(block.Refused) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code, caught.value
    return str(caught.value)


# ---------- the two holes of the block before this one ----------
@pytest.mark.parametrize("customer,outsider", [("yard", "tom"), ("school", "bo")])
def test_nobody_adds_himself_to_a_customer(block, access, customer, outsider):
    assert refused(block, 404, access.add_member, customer, outsider, "owner", asked_by=outsider) == "no such customer"
    assert customer not in [c["customer"] for c in access.customers_of(outsider)]


@pytest.mark.parametrize("person,customer,other", [("tom", "school", "yard"), ("ana", "yard", "school")])
def test_the_same_resource_id_is_another_resource_in_each_customer(block, access, person, customer, other):
    assert [r["resource"] for r in access.resources_of(customer, person)] == ["north"]
    refused(block, 404, access.remove_resource, other, "north", asked_by=person)
    access.remove_resource(customer, "north", asked_by=person)
    owner = {"yard": "ana", "school": "tom"}[other]
    assert [r["resource"] for r in access.resources_of(other, owner)] == ["north"]


# ---------- one customer never learns of another ----------
@pytest.mark.parametrize("person,other", [("ana", "school"), ("tom", "yard"), ("nobody", "yard")])
def test_a_foreign_customer_and_one_that_is_not_there_answer_alike(block, access, person, other):
    calls = [
        lambda c: access.add_member(c, "eve", asked_by=person), lambda c: access.change_member(c, "bo", "member", asked_by=person),
        lambda c: access.remove_member(c, "bo", asked_by=person), lambda c: access.members(c, asked_by=person),
        lambda c: access.roles(c, asked_by=person), lambda c: access.set_role(c, "clerk", ["x"], asked_by=person),
        lambda c: access.remove_role(c, "clerk", asked_by=person), lambda c: access.add_permissions(c, ["x"], asked_by=person),
        lambda c: access.create_resource(c, "south", asked_by=person), lambda c: access.remove_resource(c, "north", asked_by=person),
        lambda c: access.put_on(c, "north", "bo", "member", asked_by=person), lambda c: access.resources_of(c, person),
        lambda c: access.take_off(c, "north", "ana", asked_by=person),
    ]
    for call in calls:
        assert refused(block, 404, call, other) == refused(block, 404, call, "not-there") == "no such customer"
    there, gone = (access.check(c, person, "invoice.read") for c in (other, "not-there"))
    assert not there and there == gone


def test_a_resource_a_member_is_not_on_looks_as_if_it_were_not_there(block, access):
    assert access.resources_of("yard", "bo") == []
    for call in (access.remove_resource, lambda *a, **k: access.put_on(*a, "bo", "clerk", **k)):
        assert refused(block, 404, call, "yard", "north", asked_by="bo") == refused(block, 404, call, "yard", "no", asked_by="bo")
    assert access.check("yard", "bo", "invoice.read", "north") == access.check("yard", "bo", "invoice.read", "no")


# ---------- yes and no ----------
@pytest.mark.parametrize("customer,person,permission,allowed", [
    ("yard", "ana", "invoice.approve", True), ("yard", "bo", "invoice.read", True), ("yard", "bo", "invoice.approve", False),
    ("school", "tom", "mark.write", True), ("school", "tom", "invoice.read", False), ("yard", "ana", "mark.write", False),
    ("yard", "ana", "superpower", False), ("yard", "stranger", "invoice.read", False), ("YARD", "ana", "invoice.read", False),
])
def test_check(access, customer, person, permission, allowed):
    said = access.check(customer, person, permission)
    assert bool(said) is said.allowed is allowed and said.reason


def test_the_role_on_a_resource_decides_there_and_only_there(block, access):
    access.create_resource("yard", "south", asked_by="bo")  # a clerk may; it makes bo the owner of south alone
    assert access.check("yard", "bo", "invoice.approve", "south") and not access.check("yard", "bo", "invoice.approve")
    for permission in ("members.manage", "roles.manage", "resources.create", "resources.all"):
        assert not access.check("yard", "bo", permission, "south"), permission
    access.put_on("yard", "south", "lea", "clerk", asked_by="bo")
    assert access.check("yard", "lea", "invoice.read", "south") and not access.check("yard", "lea", "invoice.approve", "south")
    refused(block, 403, access.put_on, "yard", "south", "lea", "owner", asked_by="lea")
    access.take_off("yard", "south", "lea", asked_by="lea")
    assert not access.check("yard", "lea", "invoice.read", "south")
    assert access.check("yard", "ana", "invoice.approve", "south"), "an owner of the customer reaches every resource"


@pytest.mark.parametrize("bad", [None, "", "   ", 7, ["north"], "x" * 191, "a\nb"])
def test_check_says_no_to_a_bad_value_in_any_place(access, bad):
    good = ["yard", "ana", "invoice.read", "north"]
    assert access.check(*good)
    for place in range(4):
        said = access.check(*good[:place], bad, *good[place + 1:])
        assert not said and said.reason, place


# ---------- nobody gives or takes more than he holds ----------
def test_a_lead_cannot_climb(block, access):
    lea = {"asked_by": "lea"}
    refused(block, 403, access.change_member, "yard", "lea", "owner", **lea)
    refused(block, 403, access.add_member, "yard", "eve", "owner", **lea)
    assert "invoice.approve" in refused(block, 403, access.set_role, "yard", "lead", ["invoice.read", "invoice.approve"], **lea)
    assert "resources.create" in refused(block, 403, access.set_role, "yard", "clerk", ["invoice.read"], **lea)
    assert "resources.create" in refused(block, 403, access.remove_member, "yard", "bo", **lea)
    refused(block, 403, access.remove_member, "yard", "ana", **lea)
    access.set_role("yard", "reader", ["invoice.read"], **lea)
    access.add_member("yard", "eve", "reader", **lea)
    assert access.check("yard", "eve", "invoice.read") and not access.check("yard", "eve", "members.manage")
    # a permission named now is the owner's to give, not the lead's
    assert access.add_permissions("yard", ["invoice.read", "invoice.void"], **lea) == ["invoice.void"]
    refused(block, 403, access.set_role, "yard", "reader", ["invoice.void"], **lea)
    assert access.check("yard", "ana", "invoice.void") and not access.check("yard", "lea", "invoice.void")


def test_a_clerk_changes_nothing(block, access):
    for call in (lambda: access.add_member("yard", "eve", asked_by="bo"), lambda: access.set_role("yard", "clerk", ["invoice.approve"], asked_by="bo"),
                 lambda: access.members("yard", asked_by="bo"), lambda: access.change_member("yard", "bo", "lead", asked_by="bo")):
        refused(block, 403, call)
    assert access.members("yard", asked_by="ana") == [
        {"person": "ana", "role": "owner"}, {"person": "bo", "role": "clerk"}, {"person": "lea", "role": "lead"}]


@pytest.mark.parametrize("customer,owner,other", [("yard", "ana", "bo"), ("school", "tom", "ina")])
def test_the_last_owner_stays_until_there_is_another(block, access, customer, owner, other):
    if customer == "school":
        access.add_member(customer, other, asked_by=owner)
    for call in (lambda: access.remove_member(customer, owner, asked_by=owner), lambda: access.change_member(customer, owner, "member", asked_by=owner)):
        assert "last owner" in refused(block, 409, call)
    access.change_member(customer, other, "owner", asked_by=owner)
    access.remove_member(customer, owner, asked_by=other)
    assert not access.check(customer, owner, "resources.create") and access.check(customer, other, "resources.create")
    assert "last owner" in refused(block, 409, access.remove_member, customer, other, asked_by=other)


def test_a_person_who_left_and_came_back_is_on_nothing(access):
    access.put_on("yard", "north", "bo", "clerk", asked_by="ana")
    assert access.check("yard", "bo", "invoice.read", "north")
    access.remove_member("yard", "bo", asked_by="bo")
    access.add_member("yard", "bo", "clerk", asked_by="ana")
    assert not access.check("yard", "bo", "invoice.read", "north")


def test_a_role_somebody_has_stays(block, access):
    refused(block, 409, access.remove_role, "yard", "clerk", asked_by="ana")
    access.change_member("yard", "bo", "member", asked_by="ana")
    access.put_on("yard", "north", "bo", "clerk", asked_by="ana")
    refused(block, 409, access.remove_role, "yard", "clerk", asked_by="ana")
    access.take_off("yard", "north", "bo", asked_by="ana")
    access.remove_role("yard", "clerk", asked_by="ana")
    assert sorted(access.roles("yard", asked_by="bo")) == ["lead", "member", "owner"]
    refused(block, 404, access.add_member, "yard", "eve", "clerk", asked_by="ana")


def test_two_owners_who_remove_each_other_at_once_leave_one(block, url, access):
    for round_ in range(8):
        customer = f"pair-{round_}"
        access.create_customer(customer, "a")
        access.add_member(customer, "b", "owner", asked_by="a")
        start, out = threading.Barrier(2), []

        def go(me, them, customer=customer, start=start, out=out):
            mine = block.Access(url)
            start.wait()
            try:
                mine.remove_member(customer, them, asked_by=me)
                out.append("removed")
            except block.Refused as exc:
                out.append(exc.code)

        both = [threading.Thread(target=go, args=pair) for pair in (("a", "b"), ("b", "a"))]
        [each.start() for each in both], [each.join() for each in both]
        assert sorted(out, key=str) == [404, "removed"]


# ---------- it is saved ----------
def test_it_is_all_there_after_a_restart_and_in_the_products_own_engine(block, url, access):
    from sqlalchemy import create_engine

    engine = create_engine(url)
    for again in (block.Access(url), block.Access(engine)):
        assert again.check("yard", "bo", "invoice.read") and not again.check("yard", "tom", "invoice.read")
        assert again.resources_of("school", "tom") == [{"resource": "north", "name": "North class"}]
        refused(block, 409, again.create_customer, "yard", "tom")
    engine.dispose()


def test_a_database_that_is_gone_is_a_no(block, tmp_path, url, access):
    path = Path(url.removeprefix("sqlite:///"))
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE access_members")
    db.close()
    said = access.check("yard", "ana", "invoice.read")
    assert not said and "could not be read" in said.reason


@pytest.mark.parametrize("bad", [None, "", "  ", 5, "nonsense", "sqlite://", "sqlite:///:memory:", "nosuchdb://host/x"])
def test_a_place_that_cannot_keep_anything_is_refused(block, bad):
    with pytest.raises(block.Refused):
        block.Access(bad)


# ---------- bad input ----------
@pytest.mark.parametrize("bad", [None, "", "   ", 7, [], "x" * 191])
def test_a_change_refuses_a_bad_id_and_changes_nothing(block, access, bad):
    before = access.members("yard", asked_by="ana"), access.roles("yard", asked_by="ana")
    for call in (
        lambda: access.create_customer(bad, "ana"), lambda: access.create_customer("new", bad), lambda: access.add_member("yard", bad, asked_by="ana"),
        lambda: access.add_member("yard", "eve", bad, asked_by="ana"), lambda: access.add_member("yard", "eve", asked_by=bad),
        lambda: access.create_resource("yard", bad, asked_by="ana"), lambda: access.set_role("yard", bad, ["invoice.read"], asked_by="ana"),
        lambda: access.set_role("yard", "clerk", bad, asked_by="ana"), lambda: access.set_role("yard", "clerk", [bad], asked_by="ana"),
        lambda: access.add_permissions("yard", bad, asked_by="ana"), lambda: access.put_on("yard", "north", "bo", bad, asked_by="ana"),
    ):
        refused(block, 400, call)
    assert before == (access.members("yard", asked_by="ana"), access.roles("yard", asked_by="ana"))
    refused(block, 400, access.set_role, "yard", "clerk", ["no.such"], asked_by="ana")
    refused(block, 400, access.set_role, "yard", "owner", ["invoice.read"], asked_by="ana")
    refused(block, 400, access.create_customer, "new", "ana", roles={"x": []})
    assert [c["customer"] for c in access.customers_of("ana")] == ["yard"]


def test_run_and_the_stores_class_give_the_same_answers(block, tmp_path):
    from app.blocks.multi_tenant_rbac import MultiTenantRbacBlock

    urls = [f"sqlite:///{(tmp_path / n).as_posix()}" for n in ("one.db", "two.db")]
    steps = [
        {"action": "create_tenant", "tenant_id": "c1", "owner_id": "7", "permissions": ["note.read"], "roles": {"reader": ["note.read"]}},
        {"action": "add_member", "tenant_id": "c1", "user_id": "8", "role": "owner", "asked_by": "8"},
        {"action": "add_member", "tenant_id": "c1", "user_id": "8", "role": "reader", "asked_by": "7"},
        {"action": "create_project", "tenant_id": "c1", "project_id": "p", "owner_id": "7"},
        {"action": "put_on_project", "tenant_id": "c1", "project_id": "p", "user_id": "8", "role": "reader", "asked_by": "7"},
        {"action": "check", "tenant_id": "c1", "user_id": "8", "permission": "note.read", "resource_id": "p"},
        {"action": "check", "tenant_id": "c1", "user_id": "8", "permission": "note.read", "resource_id": None},
        {"action": "check", "permissions": ["note.read"], "needed": ["note.read"], "mode": "one"},
        {"action": "list_projects", "tenant_id": "c1", "user_id": "8"}, {"action": "list_members", "tenant_id": "c1", "asked_by": "7"},
        {"action": "take_off_project", "tenant_id": "c1", "project_id": "p", "user_id": "8", "asked_by": "7"},
        {"action": "change_member", "tenant_id": "c1", "user_id": "8", "role": "member", "asked_by": "7"},
        {"action": "remove_role", "tenant_id": "c1", "role": "reader", "asked_by": "7"},
        {"action": "add_permissions", "tenant_id": "c1", "permissions": ["note.write"], "asked_by": "7"},
        {"action": "set_role", "tenant_id": "c1", "role": "writer", "permissions": ["note.write"], "asked_by": "7"},
        {"action": "list_roles", "tenant_id": "c1", "asked_by": "8"}, {"action": "remove_project", "tenant_id": "c1", "project_id": "p", "asked_by": "7"},
        {"action": "remove_member", "tenant_id": "c1", "user_id": "8", "asked_by": "7"}, {"action": "list_tenants", "user_id": "7"},
    ]
    assert {s["action"] for s in steps} == set(block.ACTIONS)
    ran = [block.run(database_url=urls[0], **s) for s in steps]
    store = MultiTenantRbacBlock(None, {"database": urls[1]})
    assert ran == [asyncio.run(store.process(s)) for s in steps]
    assert [r.get("code") for r in ran] == [None, 404, None, None, None, None, 403, 403, *[None] * 11]
    assert ran[5]["allowed"] is True and ran[8]["projects"] == ["p"] and ran[15]["roles"]["writer"] == ["note.write"]
    assert ran[18]["tenants"] == ["c1"]


@pytest.mark.parametrize("given", [{}, None, 12345, "   ", [], {"action": "no_such"}, {"action": ["check"]}, *(
    {"action": a} for a in ("create_tenant", "add_member", "create_project", "check", "list_tenants", "list_projects", "set_role"))])
def test_nothing_in_is_an_error_out(block, tmp_path, given):
    from app.blocks.multi_tenant_rbac import MultiTenantRbacBlock

    url = f"sqlite:///{(tmp_path / 'x.db').as_posix()}"
    out = asyncio.run(MultiTenantRbacBlock(None, {"database": url}).process(given))
    again = block.run(input=given, database_url=url)
    assert out["status"] == again["status"] == "error" and out["error"] and again["error"]
