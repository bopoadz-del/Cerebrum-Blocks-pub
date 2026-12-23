"""Primavera schedules as a part of a product: it reads a .xer or P6 XML export and answers from it.

The whole code is in ``kprimavera/`` beside this file. Nothing is stored and nothing is sent: a file goes in, figures
or an Excel file come out. Every answer is a dict with ``status``: ok, or refused with a ``reason``.

    schedule = Primavera()
    schedule.read(file_path="plan.xer")
    schedule.critical_path(file_path="plan.xer", near_critical_band_days=5)
    schedule.look_ahead(file_path="plan.xer", weeks=3)
    schedule.compare(baseline="plan.xer", update="march.xer")
    schedule.write_excel(file_path="plan.xer", kind="cost_loaded", output_path="plan.xlsx")

``manpower`` and ``build`` are the other two. In place of a file each takes ``activities``: a list of id, duration
(working days), predecessors, and people or cost. A working week, holidays or band that was needed and not given is
named under ``not_given``; none is assumed.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kprimavera import answer, ask


class Primavera:
    """One method for each action. It keeps nothing between calls, so one object serves every user of a product."""

    def read(self, **given: Any) -> dict[str, Any]:
        """The projects, calendars, activities and links of a file (``file_path`` or ``content``)."""
        return answer("read", given)

    def critical_path(self, **given: Any) -> dict[str, Any]:
        """The critical path, each activity's float and, with ``near_critical_band_days``, the near-critical ones."""
        return answer("critical_path", given)

    def look_ahead(self, **given: Any) -> dict[str, Any]:
        """The activities of the next ``weeks`` or ``days``, from the file's data date or ``as_of``."""
        return answer("look_ahead", given)

    def manpower(self, **given: Any) -> dict[str, Any]:
        """People on site by ``period`` (week or month); the peak is the busiest day."""
        return answer("manpower", given)

    def compare(self, **given: Any) -> dict[str, Any]:
        """What moved between ``baseline`` and ``update``."""
        return answer("compare", given)

    def build(self, **given: Any) -> dict[str, Any]:
        """A schedule from ``rows`` whose every figure says where it comes from."""
        return answer("build", given)

    def write_excel(self, **given: Any) -> dict[str, Any]:
        """An Excel file at ``output_path``: ``kind`` simple or cost_loaded."""
        return answer("write_excel", given)


def run(**kwargs: Any) -> dict[str, Any]:
    """One call without a product around it: ``action`` and the inputs of that action.

    What a request sent goes in ``input``; what stands beside it is the product's word and is used as well. Where the two
    differ the call is refused: ``run(input=body, action="critical_path", holidays=["2026-03-04"])``."""
    return ask(kwargs.pop("input", None), kwargs)
