"""Who may do what, for each customer of a product.

A person is a member of a customer with one role; a role is a set of permissions; a resource belongs to one customer, and
a person is put on it with a role for that resource.

* On the customer as a whole, the member's role decides.
* On a resource, the role given on that resource decides. A member who is not on it does not see it. ``owner``, and a role
  that holds ``resources.all``, reach every resource with their own permissions.
* ``owner`` holds every permission the customer has. Whoever makes a resource is its owner, and only its.
* Nobody hands out, changes or takes away more than they hold themselves, and only an owner touches an owner.
* What a person may not see is answered as if it did not exist.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from . import store as t
from .store import ID_LENGTH, NAME_LENGTH, Refused

OWNER, MEMBER = "owner", "member"
MANAGE_MEMBERS, MANAGE_ROLES = "members.manage", "roles.manage"
CREATE_RESOURCES, ALL_RESOURCES, MANAGE_RESOURCE = "resources.create", "resources.all", "resources.manage"
#: The permissions every customer has from the start; a product adds its own.
OWN_PERMISSIONS = (MANAGE_MEMBERS, MANAGE_ROLES, CREATE_RESOURCES, ALL_RESOURCES, MANAGE_RESOURCE)
#: These speak of the customer as a whole: a role on one resource never gives them.
ON_THE_CUSTOMER_ONLY = frozenset({MANAGE_MEMBERS, MANAGE_ROLES, CREATE_RESOURCES, ALL_RESOURCES})

NO_CUSTOMER = "no such customer"
NO_RESOURCE = "no such resource"
OWNER_IS_FIXED = "the role 'owner' is fixed: it holds everything"
#: For ``check``: the question is about the customer as a whole. ``None`` is not that; it is a resource id that is missing.
WHOLE_CUSTOMER: Any = object()


@dataclass(frozen=True)
class Decision:
    """Yes or no, and why. ``if access.check(...):`` works."""

    allowed: bool
    reason: str

    def __bool__(self) -> bool:
        return self.allowed


@dataclass(frozen=True)
class _Person:
    id: str
    role: str
    holds: frozenset[str]


def _text(value: Any, what: str, length: int = ID_LENGTH) -> str:
    if not isinstance(value, str):
        raise Refused(f"{what} is missing" if value is None else f"{what} must be text, not {type(value).__name__}")
    value = value.strip()
    if not value:
        raise Refused(f"{what} is empty")
    if len(value) > length:
        raise Refused(f"{what} is longer than {length} characters")
    if not value.isprintable():
        raise Refused(f"{what} holds a character that cannot be shown")
    return value


def _title(value: Any, what: str, default: str) -> str:
    return default if value is None else _text(value, what, 255)


def _names(values: Any, what: str) -> list[str]:
    if isinstance(values, (str, bytes, dict)) or not isinstance(values, Iterable):
        raise Refused(f"{what} must be a list of names")
    names = sorted({_text(value, f"a name in {what}", NAME_LENGTH) for value in values})
    if not names:
        raise Refused(f"{what} is an empty list")
    return names


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _needs(asker: _Person, permission: str) -> None:
    if permission not in asker.holds:
        raise Refused(f"{asker.id} does not hold {permission!r}", 403)


def _within(wanted: Iterable[str], holds: Iterable[str]) -> None:
    beyond = sorted(set(wanted) - set(holds))
    if beyond:
        raise Refused(f"nobody hands out, changes or takes away more than they hold: {', '.join(beyond)}", 403)


def _known(wanted: Iterable[str], known: Iterable[str]) -> None:
    unknown = sorted(set(wanted) - set(known))
    if unknown:
        raise Refused(f"not a permission of this customer: {', '.join(unknown)}")


class _Rows:
    """One customer's rows, inside one transaction. No query here can reach another customer's."""

    def __init__(self, db: Any, customer: Any) -> None:
        self.db, self.customer = db, _text(customer, "the customer")

    # ---------- rows ----------
    def _at(self, table: Any, **values: str) -> list[Any]:
        return [table.c.customer == self.customer, *(table.c[column] == value for column, value in values.items())]

    def add(self, table: Any, **values: Any) -> None:
        self.db.execute(insert(table).values(customer=self.customer, **values))

    def change(self, table: Any, at: dict[str, str], **values: Any) -> None:
        self.db.execute(update(table).where(*self._at(table, **at)).values(**values))

    def drop(self, table: Any, **values: str) -> None:
        self.db.execute(delete(table).where(*self._at(table, **values)))

    def count(self, table: Any, **values: str) -> int:
        return self.db.scalar(select(func.count()).select_from(table).where(*self._at(table, **values)))

    def column(self, column: Any, **values: str) -> list[str]:
        return list(self.db.scalars(select(column).where(*self._at(column.table, **values)).order_by(column)))

    def listed(self, *columns: Any) -> list[dict[str, str]]:
        wanted = select(*columns).where(*self._at(columns[0].table)).order_by(columns[0])
        return [dict(row._mapping) for row in self.db.execute(wanted)]

    # ---------- who holds what ----------
    def permissions(self) -> frozenset[str]:
        return frozenset(self.column(t.permissions.c.permission))

    def name_permissions(self, names: Iterable[str]) -> None:
        for name in sorted(names):
            self.add(t.permissions, permission=name)

    def held(self, role: str) -> frozenset[str]:
        return self.permissions() if role == OWNER else frozenset(self.column(t.role_permissions.c.permission, role=role))

    def fill(self, role: str, names: Iterable[str]) -> None:
        for name in sorted(names):
            self.add(t.role_permissions, role=role, permission=name)

    def is_a_role(self, role: str) -> None:
        if not self.count(t.roles, role=role):
            raise Refused(f"this customer has no role {role!r}", 404)

    def member(self, person: str) -> _Person | None:
        role = next(iter(self.column(t.members.c.role, person=person)), None)
        return None if role is None else _Person(person, role, self.held(role))

    def asker(self, person: Any) -> _Person:
        found = self.member(_text(person, "the person who asks"))
        if found is None:
            # the same words whether there is no such customer or the person is not in it
            raise Refused(NO_CUSTOMER, 404)
        return found

    def somebody(self, person: str) -> _Person:
        found = self.member(person)
        if found is None:
            raise Refused("that person is not a member", 404)
        return found

    def role_on(self, resource: str, person: str) -> str | None:
        return next(iter(self.column(t.resource_members.c.role, resource=resource, person=person)), None)

    def on(self, asker: _Person, resource: str) -> frozenset[str]:
        """What a person holds on a resource; one they may not see is refused as unknown."""
        role, all_of_them = self.role_on(resource, asker.id), ALL_RESOURCES in asker.holds
        if role is None and not (all_of_them and self.count(t.resources, resource=resource)):
            raise Refused(NO_RESOURCE, 404)
        holds = self.held(role) if role else frozenset()
        return (holds | asker.holds if all_of_them else holds) - ON_THE_CUSTOMER_ONLY

    def manages(self, asker: _Person, resource: str) -> frozenset[str]:
        holds = self.on(asker, resource)
        _needs(_Person(asker.id, asker.role, holds), MANAGE_RESOURCE)
        return holds

    def may_hand(self, asker: _Person, role: str) -> None:
        """Whether this person may give this role to a member, or take it from one."""
        self.is_a_role(role)
        if role == OWNER and asker.role != OWNER:
            raise Refused("only an owner makes, changes or removes an owner", 403)
        _within(self.held(role), asker.holds)

    def not_the_last_owner(self, person: _Person) -> None:
        if person.role == OWNER and self.count(t.members, role=OWNER) == 1:
            raise Refused("that is the last owner; make another owner first", 409)


class Access:
    """Customers, members, roles, permissions and resources, kept in the database it is given.

    ``asked_by`` is the signed-in person, from the product's own sign-in and never from what a request says of itself.
    """

    def __init__(self, database: Any) -> None:
        self.engine = t.open_engine(database)

    @contextmanager
    def _read(self, customer: Any, asked_by: Any) -> Iterator[tuple[_Rows, _Person]]:
        with self.engine.connect() as db:
            here = _Rows(db, customer)
            yield here, here.asker(asked_by)

    @contextmanager
    def _change(self, customer: Any, asked_by: Any) -> Iterator[tuple[_Rows, _Person]]:
        """One change, all of it or nothing. It first writes to the customer's own row, so two changes to one customer
        follow each other: each checks its rights against what the other left."""
        with self.engine.begin() as db:
            here = _Rows(db, customer)
            here.change(t.customers, {}, changes=t.customers.c.changes + 1)
            yield here, here.asker(asked_by)

    # ---------- a customer ----------
    def create_customer(
        self, customer: str, owner: str, name: str | None = None, *,
        permissions: Iterable[str] | None = None, roles: dict[str, Iterable[str]] | None = None,
    ) -> dict[str, Any]:
        """Make a customer; the person who asks for it is its first owner. ``permissions`` are the product's own, and
        ``roles`` the roles it starts with, each with a list of permissions."""
        customer, owner = _text(customer, "the customer"), _text(owner, "the owner")
        name = _title(name, "the customer's name", customer)
        known = set(OWN_PERMISSIONS) | set(() if permissions is None else _names(permissions, "permissions"))
        if roles is not None and not isinstance(roles, dict):
            raise Refused("roles must be an object: each role's name with its list of permissions")
        given: dict[str, list[str]] = {}
        for each, holds in (roles or {}).items():
            role = _text(each, "a role's name", NAME_LENGTH)
            if role == OWNER:
                raise Refused(OWNER_IS_FIXED)
            if role in given:
                raise Refused(f"the role {role!r} is named twice")
            given[role] = _names(holds, f"the permissions of {role!r}")
            _known(given[role], known)
        try:
            with self.engine.begin() as db:
                here = _Rows(db, customer)
                here.add(t.customers, name=name, changes=0, created_at=_now())
                here.name_permissions(known)
                for role in sorted({OWNER, MEMBER, *given}):
                    here.add(t.roles, role=role)
                    here.fill(role, given.get(role, ()))
                here.add(t.members, person=owner, role=OWNER, created_at=_now())
        except IntegrityError as exc:
            raise Refused("that customer id cannot be used; choose another", 409) from exc
        return {"customer": customer, "name": name, "owner": owner}

    def customers_of(self, person: str) -> list[dict[str, str]]:
        """The customers this person is a member of, and the role in each."""
        customers, members = t.customers.c, t.members.c
        wanted = (
            select(customers.customer, customers.name, members.role)
            .join(t.members, members.customer == customers.customer)
            .where(members.person == _text(person, "the person")).order_by(customers.customer)
        )
        with self.engine.connect() as db:
            return [dict(row._mapping) for row in db.execute(wanted)]

    # ---------- permissions and roles ----------
    def add_permissions(self, customer: str, permissions: Iterable[str], *, asked_by: str) -> list[str]:
        """Name permissions the product checks. Those already named stay as they are; the new ones are returned."""
        names = _names(permissions, "permissions")
        with self._change(customer, asked_by) as (here, asker):
            _needs(asker, MANAGE_ROLES)
            new = sorted(set(names) - here.permissions())
            here.name_permissions(new)
            return new

    def set_role(self, customer: str, role: str, permissions: Iterable[str], *, asked_by: str) -> dict[str, Any]:
        """Make a role, or give one other permissions. It then holds exactly these, for everybody who has it."""
        role, wanted = _text(role, "the role", NAME_LENGTH), _names(permissions, "permissions")
        if role == OWNER:
            raise Refused(OWNER_IS_FIXED)
        with self._change(customer, asked_by) as (here, asker):
            _needs(asker, MANAGE_ROLES)
            _known(wanted, here.permissions())
            _within({*wanted, *here.held(role)}, asker.holds)
            if not here.count(t.roles, role=role):
                here.add(t.roles, role=role)
            here.drop(t.role_permissions, role=role)
            here.fill(role, wanted)
        return {"role": role, "permissions": wanted}

    def remove_role(self, customer: str, role: str, *, asked_by: str) -> None:
        """Take away a role nobody has."""
        role = _text(role, "the role", NAME_LENGTH)
        if role in (OWNER, MEMBER):
            raise Refused(f"the role {role!r} is always there")
        with self._change(customer, asked_by) as (here, asker):
            _needs(asker, MANAGE_ROLES)
            here.is_a_role(role)
            _within(here.held(role), asker.holds)
            for table, where in ((t.members, "in the customer"), (t.resource_members, "on a resource")):
                if here.count(table, role=role):
                    raise Refused(f"somebody still has the role {role!r} {where}", 409)
            here.drop(t.role_permissions, role=role)
            here.drop(t.roles, role=role)

    def roles(self, customer: str, *, asked_by: str) -> dict[str, list[str]]:
        """Every role of the customer with its permissions, for a member."""
        with self._read(customer, asked_by) as (here, _):
            return {role: sorted(here.held(role)) for role in here.column(t.roles.c.role)}

    # ---------- members ----------
    def add_member(self, customer: str, person: str, role: str = MEMBER, *, asked_by: str) -> dict[str, str]:
        """Take a person into the customer, with a role."""
        person, role = _text(person, "the person"), _text(role, "the role", NAME_LENGTH)
        with self._change(customer, asked_by) as (here, asker):
            _needs(asker, MANAGE_MEMBERS)
            here.may_hand(asker, role)
            if here.member(person):
                raise Refused("that person is already a member; change the role instead", 409)
            here.add(t.members, person=person, role=role, created_at=_now())
        return {"person": person, "role": role}

    def change_member(self, customer: str, person: str, role: str, *, asked_by: str) -> dict[str, str]:
        """Give a member another role."""
        person, role = _text(person, "the person"), _text(role, "the role", NAME_LENGTH)
        with self._change(customer, asked_by) as (here, asker):
            _needs(asker, MANAGE_MEMBERS)
            now = here.somebody(person)
            here.may_hand(asker, now.role)
            here.may_hand(asker, role)
            if role != OWNER:
                here.not_the_last_owner(now)
            here.change(t.members, {"person": person}, role=role)
        return {"person": person, "role": role}

    def remove_member(self, customer: str, person: str, *, asked_by: str) -> None:
        """Take a person out of the customer and off all its resources. Everybody may leave by themselves."""
        person = _text(person, "the person")
        with self._change(customer, asked_by) as (here, asker):
            if person != asker.id:
                _needs(asker, MANAGE_MEMBERS)
                here.may_hand(asker, here.somebody(person).role)
            here.not_the_last_owner(here.somebody(person))
            here.drop(t.resource_members, person=person)
            here.drop(t.members, person=person)

    def members(self, customer: str, *, asked_by: str) -> list[dict[str, str]]:
        """Everybody in the customer, for one who manages members."""
        with self._read(customer, asked_by) as (here, asker):
            _needs(asker, MANAGE_MEMBERS)
            return here.listed(t.members.c.person, t.members.c.role)

    # ---------- resources ----------
    def create_resource(self, customer: str, resource: str, name: str | None = None, *, asked_by: str) -> dict[str, str]:
        """Keep a project, a file or anything else under this customer. Whoever asks is its owner."""
        resource = _text(resource, "the resource")
        name = _title(name, "the resource's name", resource)
        with self._change(customer, asked_by) as (here, asker):
            _needs(asker, CREATE_RESOURCES)
            if here.count(t.resources, resource=resource):
                raise Refused("that resource id cannot be used; choose another", 409)
            here.add(t.resources, resource=resource, name=name, created_by=asker.id, created_at=_now())
            here.add(t.resource_members, resource=resource, person=asker.id, role=OWNER)
        return {"resource": resource, "name": name, "owner": asker.id}

    def remove_resource(self, customer: str, resource: str, *, asked_by: str) -> None:
        """Forget a resource and who was on it."""
        resource = _text(resource, "the resource")
        with self._change(customer, asked_by) as (here, asker):
            here.manages(asker, resource)
            here.drop(t.resource_members, resource=resource)
            here.drop(t.resources, resource=resource)

    def put_on(self, customer: str, resource: str, person: str, role: str, *, asked_by: str) -> dict[str, str]:
        """Put a member on a resource with a role for it, or give another role to one who is on it."""
        resource, person = _text(resource, "the resource"), _text(person, "the person")
        role = _text(role, "the role", NAME_LENGTH)
        with self._change(customer, asked_by) as (here, asker):
            holds = here.manages(asker, resource)
            here.somebody(person)
            here.is_a_role(role)
            now = here.role_on(resource, person)
            for each in filter(None, (role, now)):
                _within(here.held(each) - ON_THE_CUSTOMER_ONLY, holds)
            if now is None:
                here.add(t.resource_members, resource=resource, person=person, role=role)
            else:
                here.change(t.resource_members, {"resource": resource, "person": person}, role=role)
        return {"resource": resource, "person": person, "role": role}

    def take_off(self, customer: str, resource: str, person: str, *, asked_by: str) -> None:
        """Take a person off a resource. Everybody may leave one by themselves."""
        resource, person = _text(resource, "the resource"), _text(person, "the person")
        with self._change(customer, asked_by) as (here, asker):
            holds = (here.on if person == asker.id else here.manages)(asker, resource)
            now = here.role_on(resource, person)
            if now is None:
                raise Refused("that person is not on this resource", 404)
            if person != asker.id:
                _within(here.held(now) - ON_THE_CUSTOMER_ONLY, holds)
            here.drop(t.resource_members, resource=resource, person=person)

    def resources_of(self, customer: str, person: str) -> list[dict[str, str]]:
        """The customer's resources this person may see."""
        with self._read(customer, person) as (here, asker):
            found = here.listed(t.resources.c.resource, t.resources.c.name)
            if ALL_RESOURCES in asker.holds:
                return found
            theirs = set(here.column(t.resource_members.c.resource, person=asker.id))
            return [each for each in found if each["resource"] in theirs]

    # ---------- the question ----------
    def check(self, customer: str, person: str, permission: str, resource: Any = WHOLE_CUSTOMER) -> Decision:
        """May this person do this, here? Anything unknown, missing or unreadable is a no with the reason."""
        try:
            permission = _text(permission, "the permission", NAME_LENGTH)
            if resource is not WHOLE_CUSTOMER:
                resource = _text(resource, "the resource")
            with self._read(customer, person) as (here, asker):
                holds, where = asker.holds, "in this customer"
                if resource is not WHOLE_CUSTOMER:
                    holds, where = here.on(asker, resource), "on this resource"
                if permission in holds:
                    return Decision(True, f"{asker.id} holds {permission!r} {where}")
                if permission not in here.permissions():
                    return Decision(False, f"{permission!r} is not a permission of this customer")
                return Decision(False, f"{asker.id} does not hold {permission!r} {where}")
        except Refused as exc:
            return Decision(False, str(exc))
        except SQLAlchemyError as exc:
            return Decision(False, f"the database could not be read ({type(exc).__name__}), so the answer is no")
