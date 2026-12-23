"""The ways a call ends without an answer."""

from __future__ import annotations


class Refused(ValueError):
    """The person, or what was asked for, is refused. ``code`` is one of a few fixed words, ``str()`` the reason.

    ``wait_s`` is set when the person may try again only after that many seconds.
    """

    def __init__(self, code: str, reason: str, wait_s: int | None = None) -> None:
        super().__init__(reason)
        self.code, self.wait_s = code, wait_s


class AccountsError(RuntimeError):
    """The database itself did not do it. Nobody was let in."""


class TryAgain(AccountsError):
    """Another change was in the way. Nothing of this call was saved: make it again."""


BAD_INPUT = "bad input"
WRONG = "invalid credentials"
CODE_NEEDED = "mfa required"
CODE_LOST = "totp must be set up again"
BAD_CODE = "bad totp code"
NOT_STARTED = "totp not started"
BAD_REFRESH = "invalid refresh token"
BAD_LINK = "invalid link"
NOT_SIGNED_IN = "not signed in"
NOT_ALLOWED = "not allowed"
BLOCKED = "account blocked"
WAIT = "too many tries"
TAKEN = "email already registered"
UNKNOWN = "unknown user"
UNKNOWN_SESSION = "unknown session"
NOT_CONFIRMED = "email not confirmed"
