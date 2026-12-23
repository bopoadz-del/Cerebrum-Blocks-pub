"""Why something was not done, in plain words."""

from __future__ import annotations


class MigrationError(Exception):
    """The file could not be read or copied. Nothing was changed."""

    status = "error"


class Refused(MigrationError):
    """What was asked cannot be done as it was asked."""

    status = "refused"


class NotSetUp(MigrationError):
    status = "unavailable"


class StepFailed(MigrationError):
    """A step failed. The database stands as it was before the first step. ``copy`` is the copy that was made of it."""

    def __init__(self, reason: str, step: int, copy: str | None) -> None:
        super().__init__(reason)
        self.step, self.copy = step, copy
