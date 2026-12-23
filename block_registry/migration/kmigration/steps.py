"""The steps in a folder: ``0001_make_orders.sql`` holds statements, ``0002_fill_totals.py`` a function ``up(connection)``."""

from __future__ import annotations

import ast
import hashlib
import inspect
import re
import sqlite3
import types
from dataclasses import dataclass
from pathlib import Path

from .errors import Refused

NAME = re.compile(r"[A-Za-z0-9]\w*", re.ASCII)
_FILE = re.compile(r"(\d{1,14})_([A-Za-z0-9]\w*)\.(sql|py)", re.ASCII)
_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
TEMPLATES = {
    "sql": "-- Step {number}, {name}: write its statements here, each ended with ;\n",
    "py": '"""Step {number}, {name}."""\n\n\ndef up(connection):\n    """Change the database with connection.execute(...). Do not commit: all steps stand or fall together."""\n'
          '    raise NotImplementedError("step {number} ({name}) is not written yet")\n',
}


@dataclass(frozen=True)
class Step:
    number: int
    name: str
    file: Path
    text: str
    checksum: str

    def __str__(self) -> str:
        return f"{self.number} ({self.name})"

    def run(self, connection: sqlite3.Connection) -> None:
        if self.file.suffix == ".sql":
            for statement in statements(self.text):
                connection.execute(statement)
            return
        module = types.ModuleType(f"step_{self.number}")
        module.__file__ = str(self.file)
        exec(compile(self.text, str(self.file), "exec"), module.__dict__)  # noqa: S102 - the product's own step, by design
        left = module.up(connection)
        if inspect.isgenerator(left) or inspect.isawaitable(left):
            raise Refused("up(connection) did not run: it has a yield or is async, and has to be a plain function")


def statements(text: str) -> list[str]:
    """The statements of a text, in order. SQLite itself says where one ends, so a ; in a text or a trigger is no end."""
    found, start = [], 0
    for end in (m.end() for m in re.finditer(";", text)):
        if sqlite3.complete_statement(text[start:end]):
            found.append(text[start:end])
            start = end
    rest = text[start:]
    if _COMMENT.sub("", rest).strip():
        if not sqlite3.complete_statement(rest + "\n;"):
            raise Refused("the text ends in the middle of a statement")
        found.append(rest)
    return [s for s in found if _COMMENT.sub("", s).strip(" \t\r\n;")]


def read(folder: Path) -> list[Step]:
    """Every step of the folder, lowest number first. One that could not run is refused here, before anything is touched."""
    if not folder.is_dir():
        raise Refused(f"there is no folder of steps at {folder}")
    steps: dict[int, Step] = {}
    for file in sorted(folder.iterdir()):
        if file.suffix not in (".sql", ".py") or file.name == "__init__.py":
            continue
        named = _FILE.fullmatch(file.name)
        if not named:
            raise Refused(f"{file.name} is not named like 0001_what_it_does.sql")
        try:
            text = file.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
        except UnicodeDecodeError:
            raise Refused(f"{file.name} is no UTF-8 text") from None
        step = Step(int(named[1]), named[2], file, text, hashlib.sha256(text.encode()).hexdigest())
        if step.number in steps:
            raise Refused(f"{file.name} and {steps[step.number].file.name} have the same number")
        _check(step)
        steps[step.number] = step
    if not steps:
        raise Refused(f"the folder {folder} holds no step")
    return [steps[n] for n in sorted(steps)]


def _check(step: Step) -> None:
    if step.file.suffix == ".sql":
        try:
            if not statements(step.text):
                raise Refused("it holds no statement")
        except Refused as exc:
            raise Refused(f"{step.file.name}: {exc}") from None
        return
    try:
        body = ast.parse(step.text).body
    except (SyntaxError, ValueError) as exc:
        raise Refused(f"{step.file.name} is no Python: {exc}") from None
    if not any(isinstance(part, ast.FunctionDef) and part.name == "up" and len(part.args.args) == 1 for part in body):
        raise Refused(f"{step.file.name} has no plain function up(connection)")
