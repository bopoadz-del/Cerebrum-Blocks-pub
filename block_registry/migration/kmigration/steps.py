"""The steps in a folder: ``0001_make_orders.sql`` holds statements, ``0002_fill_totals.py`` a function ``up(connection)``."""

from __future__ import annotations

import ast
import hashlib
import inspect
import re
import sqlite3
import types
from dataclasses import dataclass, replace
from pathlib import Path

from .errors import Refused

NAME = re.compile(r"[A-Za-z0-9]\w*", re.ASCII)
_FILE = re.compile(r"(\d{1,14})_([A-Za-z0-9]\w*)\.(sql|py)", re.ASCII | re.IGNORECASE)  # an ending in capitals is the same ending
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
    fault: str = ""  # why it cannot run as it stands; "" when it can

    def __str__(self) -> str:
        return f"{self.number} ({self.name})"

    def run(self, connection: sqlite3.Connection) -> None:
        if _kind(self.file) == ".sql":
            for statement in statements(self.text):
                connection.execute(statement)
            return
        module = types.ModuleType(f"step_{self.number}")
        module.__file__ = str(self.file)
        exec(compile(self.text, str(self.file), "exec"), module.__dict__)  # noqa: S102 - the product's own step, by design
        left = module.up(connection)
        if inspect.isgenerator(left) or inspect.isawaitable(left):
            raise Refused("up(connection) did not run: it has a yield or is async, and has to be a plain function")


def _kind(file: Path) -> str:
    return file.suffix.lower()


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
    """Every step of the folder, lowest number first. One that could not run, such as one that was started and not written
    yet, says so in its ``fault``: it stops what would run it, and not a question about the others."""
    if not folder.is_dir():
        raise Refused(f"there is no folder of steps at {folder}")
    steps: dict[int, Step] = {}
    for file in sorted(folder.iterdir()):
        if _kind(file) not in (".sql", ".py") or file.name == "__init__.py":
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
        steps[step.number] = replace(step, fault=_fault(step))
    if not steps:
        raise Refused(f"the folder {folder} holds no step")
    return [steps[n] for n in sorted(steps)]


def passed_over(folder: Path) -> list[str]:
    """Files that begin with a number as a step does and are none, by their ending: 0003_x.sql.bak, 0003_x.txt."""
    return sorted(f.name for f in folder.iterdir() if f.name[:1].isdigit() and _kind(f) not in (".sql", ".py") and f.is_file()) if folder.is_dir() else []


def _fault(step: Step) -> str:
    if _kind(step.file) == ".sql":
        try:
            return "" if statements(step.text) else f"{step.file.name}: it holds no statement"
        except Refused as exc:
            return f"{step.file.name}: {exc}"
    try:
        body = ast.parse(step.text).body
    except (SyntaxError, ValueError) as exc:
        return f"{step.file.name} is no Python: {exc}"
    if not any(isinstance(part, ast.FunctionDef) and part.name == "up" and len(part.args.args) == 1 for part in body):
        return f"{step.file.name} has no plain function up(connection)"
    return ""
