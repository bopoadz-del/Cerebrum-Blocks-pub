"""The tables, and the engine that reaches them. Every key starts with the customer, so an id of one customer never
meets the same id of another."""

from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.pool import NullPool

#: The longest id of a customer, person or resource, and the longest name of a role or permission.
ID_LENGTH, NAME_LENGTH = 190, 100


class Refused(ValueError):
    """What was asked is not done. ``str()`` is the reason; ``code`` is the HTTP code that says the same."""

    def __init__(self, reason: str, code: int = 400) -> None:
        super().__init__(reason)
        self.code = code


def _text(length: int) -> Any:
    # MySQL compares text without regard to case unless told; "Acme" and "acme" are two customers. It also keeps only
    # Latin letters where the database was made so, unless the column says otherwise
    exact = mysql.VARCHAR(length, collation="utf8mb4_bin")
    return String(length).with_variant(exact, "mysql", "mariadb")


metadata = MetaData()
customers = Table(
    "access_customers", metadata,
    Column("customer", _text(ID_LENGTH), primary_key=True),
    Column("name", _text(255), nullable=False),
    Column("changes", Integer, nullable=False),
    Column("created_at", _text(40), nullable=False),
)
permissions = Table(
    "access_permissions", metadata,
    Column("customer", _text(ID_LENGTH), primary_key=True),
    Column("permission", _text(NAME_LENGTH), primary_key=True),
    ForeignKeyConstraint(["customer"], ["access_customers.customer"]),
)
roles = Table(
    "access_roles", metadata,
    Column("customer", _text(ID_LENGTH), primary_key=True),
    Column("role", _text(NAME_LENGTH), primary_key=True),
    ForeignKeyConstraint(["customer"], ["access_customers.customer"]),
)
role_permissions = Table(
    "access_role_permissions", metadata,
    Column("customer", _text(ID_LENGTH), primary_key=True),
    Column("role", _text(NAME_LENGTH), primary_key=True),
    Column("permission", _text(NAME_LENGTH), primary_key=True),
    ForeignKeyConstraint(["customer", "role"], ["access_roles.customer", "access_roles.role"]),
    ForeignKeyConstraint(["customer", "permission"], ["access_permissions.customer", "access_permissions.permission"]),
)
members = Table(
    "access_members", metadata,
    Column("customer", _text(ID_LENGTH), primary_key=True),
    Column("person", _text(ID_LENGTH), primary_key=True, index=True),
    Column("role", _text(NAME_LENGTH), nullable=False),
    Column("created_at", _text(40), nullable=False),
    ForeignKeyConstraint(["customer", "role"], ["access_roles.customer", "access_roles.role"]),
)
resources = Table(
    "access_resources", metadata,
    Column("customer", _text(ID_LENGTH), primary_key=True),
    Column("resource", _text(ID_LENGTH), primary_key=True),
    Column("name", _text(255), nullable=False),
    Column("created_by", _text(ID_LENGTH), nullable=False),
    Column("created_at", _text(40), nullable=False),
    ForeignKeyConstraint(["customer"], ["access_customers.customer"]),
)
resource_members = Table(
    "access_resource_members", metadata,
    Column("customer", _text(ID_LENGTH), primary_key=True),
    Column("resource", _text(ID_LENGTH), primary_key=True),
    Column("person", _text(ID_LENGTH), primary_key=True),
    Column("role", _text(NAME_LENGTH), nullable=False),
    ForeignKeyConstraint(["customer", "resource"], ["access_resources.customer", "access_resources.resource"]),
    ForeignKeyConstraint(["customer", "person"], ["access_members.customer", "access_members.person"]),
    ForeignKeyConstraint(["customer", "role"], ["access_roles.customer", "access_roles.role"]),
)


def open_engine(database: Any) -> Engine:
    """The product's own engine as it is, or a new one for a database URL. The tables are made when they are not there."""
    engine = database if isinstance(database, Engine) else _from_url(database)
    if engine.dialect.is_async:
        raise Refused("this needs an ordinary database driver, not an async one")
    try:
        metadata.create_all(engine)
    except SQLAlchemyError:
        metadata.create_all(engine)  # another process was making the same tables; now they are there
    return engine


def _from_url(database: Any) -> Engine:
    if hasattr(database, "sync_engine"):
        raise Refused("this needs an ordinary SQLAlchemy engine, not an async one")
    if not isinstance(database, str) or not database.strip():
        raise Refused("needs a database URL, or an SQLAlchemy engine")
    try:
        url = make_url(database.strip())
        if url.drivername in ("postgres", "postgresql"):
            # which driver SQLAlchemy takes for this differs from one version to the next, so it is said here
            old = find_spec("psycopg") is None and find_spec("psycopg2") is not None
            url = url.set(drivername="postgresql+psycopg2" if old else "postgresql+psycopg")
        if url.get_backend_name() != "sqlite":
            return create_engine(url)
        place = url.database or ""
        if place in ("", ":memory:") or place.startswith("file::memory:") or url.query.get("mode") == "memory":
            raise Refused("a database in memory keeps nothing after a restart; name a file or a server")
        if not place.startswith("file:"):
            Path(place).parent.mkdir(parents=True, exist_ok=True)
        return create_engine(url, poolclass=NullPool, connect_args={"timeout": 30})
    except ArgumentError as exc:
        # the text given is not shown: it may hold a password
        raise Refused("that is not a database URL SQLAlchemy knows") from exc
    except ImportError as exc:
        raise Refused(f"the driver for that database is not installed: {exc.name or exc}") from exc
    except OSError as exc:
        raise Refused(f"the folder for the database cannot be made: {exc.strerror}") from exc
