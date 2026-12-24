"""The product's own sign-in: people saved in its database, hashed passwords, sessions, one-time tokens and codes.

The whole code is in ``kaccounts/`` beside this file. It needs a database (a SQLite file or PostgreSQL address, else
``DATABASE_URL``, or the product's own SQLAlchemy ``engine``) and a signing secret of 32 random characters or more
(``AUTH_SECRET``): there is no default, and without one it does not start.

    accounts = Accounts("data/app.db", secret)
    accounts.register("ana@example.com", password, name="Ana")
    pair = accounts.sign_in("ana@example.com", password)      # access_token, refresh_token
    ana = accounts.who(pair["access_token"])                  # on every call; role="admin" for an admin's page
    pair = accounts.refresh(pair["refresh_token"])            # when the access token has run out; works once
    accounts.sign_out(pair["access_token"])

Also ``change_password``, ``start_reset`` and ``finish_reset``, ``sessions``, ``end_all_sessions``, ``block``,
``set_role``, ``start_totp`` and ``confirm_totp``. Whoever is not let in raises ``Refused``: ``.code`` and ``.wait_s``
for the program, its text for the person. ``AccountsError`` says that the database did not do it; ``TryAgain``, one of
these, that another change was in the way: nothing was saved, and the call is made again. The product sends its own
emails and shows its own pages.

The secrets of the authenticator apps are saved encrypted, with a key made from ``AUTH_SECRET``. When that is changed,
every access token ends and those secrets can no longer be read: ``clear_totp`` for each such person, who sets it up anew.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kaccounts import ACTIONS, Accounts, AccountsError, Refused, TryAgain, act
from kaccounts.actions import answer

__all__ = ["ACTIONS", "Accounts", "AccountsError", "Refused", "TryAgain", "act", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One action, with ``DATABASE_URL`` and ``AUTH_SECRET`` set: ``run(action="check", input={"access_token": token})``.

    What a request sent goes in ``input``. What the program says goes beside it and cannot be changed by the request:
    ``run(action="check", input=body, role="admin")``. Where the two differ the call is refused.
    """
    opened: list[Accounts] = []

    def accounts() -> Accounts:
        opened.append(Accounts())
        return opened[0]

    given = kwargs.pop("input", None)
    try:
        return answer(accounts, given, kwargs)
    finally:
        for one in opened:
            one.close()
