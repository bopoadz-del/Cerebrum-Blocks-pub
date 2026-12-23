"""The same calls by name, with an object in and an object of plain JSON values out.

For the product's own server. An action that takes ``user``, and the codes' and links' that take ``email``, act for
whoever calls: never pass one on from the web without checking who asks, and send a link's token to the email only.
``register`` takes no role, for a sign-up page passes on what a stranger wrote: ``set_role`` gives another one.
"""

from __future__ import annotations

from typing import Any

from .accounts import Accounts
from .errors import BAD_INPUT, AccountsError, Refused

#: action -> the method, what it must be given, and what it may be given.
ACTIONS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "register": ("register", ("email", "password"), ("name",)),
    "login": ("sign_in", ("email", "password"), ("mfa_code", "device")),
    "refresh": ("refresh", ("refresh_token",), ()),
    "check": ("who", ("access_token",), ("role",)),
    "logout": ("sign_out", (), ("access_token", "refresh_token")),
    "sessions": ("sessions", ("access_token",), ()),
    "end_session": ("end_session", ("access_token", "session"), ()),
    "end_all_sessions": ("end_all_sessions", ("user",), ()),
    "change_password": ("change_password", ("access_token", "old_password", "new_password"), ()),
    "start_reset": ("start_reset", ("email",), ()),
    "finish_reset": ("finish_reset", ("token", "new_password"), ()),
    "start_confirm": ("start_confirm", ("email",), ()),
    "confirm_email": ("confirm_email", ("token",), ()),
    "setup_totp": ("start_totp", ("email",), ("issuer",)),
    "confirm_totp": ("confirm_totp", ("email", "code"), ()),
    "stop_totp": ("stop_totp", ("email", "password", "mfa_code"), ()),
    "clear_totp": ("clear_totp", ("user",), ()),
    "block": ("block", ("user",), ()),
    "unblock": ("unblock", ("user",), ()),
    "set_role": ("set_role", ("user", "role"), ()),
    "people": ("people", (), ("limit", "offset")),
}


def check(action: Any, data: Any) -> dict[str, Any]:
    """The action's own input, or a refusal; nothing is opened yet."""
    if not isinstance(action, str) or not action.strip():
        raise Refused(BAD_INPUT, f"say which action: one of {', '.join(ACTIONS)}")
    if action not in ACTIONS:
        raise Refused(BAD_INPUT, f"Unknown action {action[:60]!r}: use one of {', '.join(ACTIONS)}")
    data = {} if data is None else data
    if not isinstance(data, dict):
        raise Refused(BAD_INPUT, f"the input must be an object, not {type(data).__name__}")
    _, needed, more = ACTIONS[action]
    given = {k: v for k, v in data.items() if k != "action" and v is not None}
    missing = [k for k in needed if k not in given]
    unknown = [str(k) for k in given if k not in (*needed, *more)]
    if missing:
        raise Refused(BAD_INPUT, f"{action} needs {', '.join(missing)}")
    if unknown:
        raise Refused(BAD_INPUT, f"{action} does not take {', '.join(sorted(unknown))}")
    return given


def act(accounts: Accounts, action: Any, data: Any = None) -> dict[str, Any]:
    """Do one action. A refusal is raised; an answer always has ``status`` "ok"."""
    given = check(action, data)
    if "mfa_code" in given:
        given["code"] = given.pop("mfa_code")
    if action in ("setup_totp", "confirm_totp", "stop_totp"):
        given["user"] = given.pop("email")
    answer = getattr(accounts, ACTIONS[action][0])(**given)
    if isinstance(answer, list):
        answer = {action: answer, "count": len(answer)}
    return {"status": "ok", **answer}


def told(error: Refused | AccountsError) -> dict[str, Any]:
    """An error as an answer: ``error`` is the refusal's fixed words, or the reason itself for a wrong input."""
    if not isinstance(error, Refused):
        return {"status": "error", "error": str(error)}
    answer = {"status": "error", "error": str(error) if error.code == BAD_INPUT else error.code, "reason": str(error)}
    return answer if error.wait_s is None else {**answer, "wait_s": error.wait_s}
