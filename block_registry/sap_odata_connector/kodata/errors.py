"""Why nothing was read, in plain words."""

from __future__ import annotations


class ODataError(Exception):
    status = "error"


class Refused(ODataError):
    """What was asked cannot be read as it was asked."""

    status = "refused"


class NotSetUp(ODataError):
    """A setting is missing."""

    status = "unavailable"

    def __init__(self, missing: list[str]) -> None:
        super().__init__(f"the connection to SAP is not configured: {', '.join(missing)} not given")
        self.missing = missing


class ServiceError(ODataError):
    """The service did not answer, or not with what was asked. ``code`` is its HTTP status when it gave one."""

    def __init__(self, reason: str, code: int | None = None) -> None:
        super().__init__(reason)
        self.code = code
