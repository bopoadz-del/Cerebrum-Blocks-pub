"""The universal harness as a part of another product: an assistant on a company's own files, formulas and kernels.

The whole harness is in ``kharness/`` beside this file. A product keeps its own sign-in, screens and records, and hands
the assistant who is asking. One ``Assistant`` serves one customer from one folder of its own, so nothing of another
customer is ever in reach. Every figure in an answer is checked by code against the cell, page or formula it came from,
and one that fails is taken out.

It starts empty and holds no key. The product's operator sets one provider's key in the environment (ANTHROPIC_API_KEY,
OPENAI_API_KEY, GEMINI_API_KEY or DEEPSEEK_API_KEY). Without one, everything but ``ask`` works and ``ask`` says that no
model is connected.

    assistant = Assistant(data_dir / "assistant" / str(customer_id), customer_name)
    assistant.person("7", "Ana", groups=["finance"])
    assistant.add_file("7", "rates.csv", data, share_with=["finance"])
    assistant.ask("7", "What is the rate for item 12?", conversation="chat-1")
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kharness.company import SCOPE, start_company
from kharness.config import ConfigError
from kharness.harness import Harness, load_config
from kharness.onecall import NotOneCall, one_call
from kharness.people import PeopleError
from kharness.state import StateError
from kharness.types import NotAllowedError, PolicyError, ProviderError

OK, UNAVAILABLE, REFUSED = "ok", "unavailable", "refused"
#: The assistant's own first admin: it adds the product's people and publishes formulas. Nobody signs in as it.
KEEPER = "assistant-keeper"
#: One start of a new customer's folder at a time.
_STARTING = threading.Lock()


def _refused(reason: object) -> dict[str, Any]:
    return {"status": REFUSED, "reason": str(reason)}


class Assistant:
    """One customer's assistant. Every answer is a dict with ``status``: ok, unavailable or refused with a reason."""

    def __init__(self, folder: str | Path, company: str, scope: str = SCOPE) -> None:
        self.folder = Path(folder)
        self._lock = threading.Lock()
        config = self.folder / "harness.json"
        with _STARTING:
            if not config.is_file():
                try:
                    # the keeper's token is made, hashed into the config and dropped: no one holds it
                    start_company(self.folder, company, scope, admin=KEEPER)
                except ConfigError:
                    # another process may be at the same start: its folder is there before its config
                    until = time.monotonic() + (5 if (self.folder / "data").is_dir() else 0)
                    while not config.is_file():
                        if time.monotonic() >= until:
                            raise
                        time.sleep(0.05)
        self.harness: Harness = load_config(config)

    # ---------- who is asking ----------
    def person(self, user: str, name: str = "", groups: list[str] | None = None, admin: bool = False) -> dict[str, Any]:
        """Tell the assistant about a person of the product, or that their name, groups or role changed."""
        if groups is not None and not (isinstance(groups, (list, tuple, set)) and all(isinstance(g, str) and g.strip() for g in groups)):
            return _refused(f"groups is a list of group names, not {str(groups)[:60]!r}")
        if user == KEEPER:
            return _refused("that id is the assistant's own")
        wanted, name = sorted(set(groups or [])), name or user
        try:
            with self._lock:
                try:
                    self._tell(user, name, wanted, admin)
                except PeopleError:  # another call told of the same person first, and that is known here now
                    self._tell(user, name, wanted, admin)
        except (ValueError, KeyError, PeopleError, StateError) as exc:
            return _refused(exc)
        return {"status": OK}

    def _tell(self, user: str, name: str, groups: list[str], admin: bool) -> None:
        people, keeper, known = self.harness.people, self._user(KEEPER), self.harness.settings.users.get(user)
        if known is None and any(p["id"] == user for p in people.view()):
            people.change(keeper, user, name=name, groups=groups, admin=admin, disabled=False)
        elif known is None:
            people.add(keeper, user, name, groups, admin)
        elif (known.name, known.groups, known.admin) != (name, set(groups), admin):
            people.change(keeper, user, name=name, groups=groups, admin=admin)

    def remove_person(self, user: str) -> dict[str, Any]:
        """A person who left the product: they are asked for no more and answered no more."""
        if user == KEEPER or user not in self.harness.settings.users:
            return _refused("no such person")
        self.harness.people.change(self._user(KEEPER), user, disabled=True)
        return {"status": OK}

    def _user(self, user: str) -> Any:
        return self.harness.settings.users.get(user)

    # ---------- what it knows ----------
    def add_file(
        self, user: str, name: str, data: bytes, share_with: list[str] | None = None, data_class: str = "internal"
    ) -> dict[str, Any]:
        """Keep a person's file. They may read it, and so may the groups it is shared with."""
        who = self._user(user)
        if who is None:
            return _refused("no such person")
        try:
            entry, why = self.harness.upload(who, name, data, list(share_with or []), data_class)
        except (ValueError, PermissionError, NotAllowedError) as exc:
            return _refused(exc)
        return _refused(why) if entry is None else {"status": OK, "file_id": entry.file_id, "path": entry.path}

    def files(self, user: str) -> list[str]:
        """The files this person may read, by path."""
        who = self._user(user)
        if who is None:
            return []
        catalogue = self.harness.catalogue
        return sorted(catalogue.entries[i].path for i in catalogue.permitted(who.id, who.groups, who.admin))

    def load_knowledge(self, files: list[tuple[str, bytes]], publish: bool = False) -> dict[str, Any]:
        """Check JSON files of formulas and kernels, and publish them: all of them, or none when one is wrong."""
        out = self.harness.load_knowledge(self._user(KEEPER), files, publish)
        return {"status": REFUSED if out.get("errors") else OK, **out}

    # ---------- the question ----------
    def connected(self) -> tuple[bool, str]:
        """Whether a model can be called now, and which, or why not."""
        return self.harness.ready()

    def ask(self, user: str, question: str, conversation: str = "default") -> dict[str, Any]:
        """Answer a person's next question of a chat from what they may read."""
        who = self._user(user)
        if who is None:
            return _refused("no such person")
        if not isinstance(question, str) or not question.strip():
            return _refused("the question is empty")
        connected, why = self.connected()
        if not connected:
            return {"status": UNAVAILABLE, "reason": f"no AI model is connected: {why}"}
        try:
            return {"status": OK, **asdict(self.harness.ask(who, question, conversation))}
        except (ValueError, PolicyError) as exc:
            return _refused(exc)
        except ProviderError as exc:
            return {"status": UNAVAILABLE, "reason": f"no model answered: {exc.message}"}


def run(**kwargs: Any) -> dict[str, Any]:
    """One call without a product around it: ``folder``, ``company``, ``user`` and ``question``. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    try:
        given = one_call(kwargs.pop("input", None), kwargs, ("folder", "company", "user", "question", "groups"), places={"folder": ""})
    except NotOneCall as exc:
        return _refused(exc)
    missing = [k for k in ("folder", "company", "user", "question") if not isinstance(given.get(k), str) or not given[k].strip()]
    if missing:
        return _refused(f"needs {', '.join(missing)}")
    try:
        assistant = Assistant(given["folder"], given["company"])
    except (ConfigError, StateError) as exc:
        return _refused(exc)
    known = assistant.person(given["user"], groups=given.get("groups"))
    return known if known["status"] != OK else assistant.ask(given["user"], given["question"])
