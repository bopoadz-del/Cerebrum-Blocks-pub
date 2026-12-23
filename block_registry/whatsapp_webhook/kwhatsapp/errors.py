"""Why something was not done, in plain words."""

from __future__ import annotations


class WhatsAppError(Exception):
    """``status`` is the word an answer carries. ``sent`` is False when certainly nothing went out, None when nobody can tell."""

    status = "error"
    sent: bool | None = False


class Refused(WhatsAppError):
    """What was asked cannot be done as it was asked."""

    status = "refused"


class NotAuthentic(Refused):
    """The delivery or the set-up check is not signed by the service: answer it with 401 or 403."""


class NotSetUp(WhatsAppError):
    """A setting is missing."""

    status = "unavailable"

    def __init__(self, missing: list[str]) -> None:
        super().__init__(f"WhatsApp is not set up: {', '.join(missing)} not given")
        self.missing = missing


class NotSent(WhatsAppError):
    """The service could not be reached, or did not take it. Nothing was sent."""


class OutcomeUnknown(WhatsAppError):
    """The request was on its way and no answer says how it ended. Sending again may send it twice."""

    status = "unknown"
    sent = None
