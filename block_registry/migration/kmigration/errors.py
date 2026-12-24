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
    """A step failed. ``as_it_was`` says whether the database stands as it was before the first step: it is False only when
    a step ended the common transaction by itself and its copy could not be put back, and the text then says what to do.
    ``copy`` is the copy made before the first step, ``kept`` one of what was put aside when that copy was put back."""

    def __init__(self, reason: str, step: int, copy: str | None = None, kept: str | None = None, as_it_was: bool = True) -> None:
        super().__init__(reason)
        self.step, self.copy, self.kept, self.as_it_was = step, copy, kept, as_it_was
