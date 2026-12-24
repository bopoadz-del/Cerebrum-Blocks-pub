"""ProgramEngineBlock — the Store entrypoint for the program kernel mirror.

The engine itself is the mirror of the Factory's program kernel in this package
(schema, modes, calendar, rubric, prompts, export); ``Track.at``, which finds a
week in terms of any length, is to be taken over there. This class
is the Store-side wrapper: it exposes the engine as a typed block.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Any, Dict

import yaml

from app.core.product_says import in_folder, product_source
from app.core.typed_block import ContentType, Schema, TypedBlock

from . import (
    TrackError,
    current_week,
    defense_prompt,
    graduated,
    jury_prompt,
    load_track,
    markdown,
    restore,
    session_prompt,
    sessions,
    weighted_average,
)
from .calendar import Session
from .export import State
from .schema import Track


class ProgramEngineBlock(TypedBlock):
    name = "program_engine"
    version = "1.0.0"
    description = (
        "Runs any structured program: tracks, terms of any length, weeks, sessions, rubric "
        "grading, calendar, faculty prompts"
    )
    layer = 3
    tags = ["domain", "program", "kernel", "calendar", "rubric", "prompts"]
    requires = []

    input_schema = Schema(
        content_type=ContentType.JSON,
        required_fields=["operation"],
    )
    output_schema = Schema(content_type=ContentType.JSON)

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = {**params, **(input_data if isinstance(input_data, dict) else {})}
        op = data.get("operation")
        try:
            if op == "load_track":
                return {"status": "success", "result": self._load(data, params).model_dump(mode="json")}
            if op == "session_prompt":
                track = Track.model_validate(data["track"])
                said = dict(data["session"])
                if isinstance(said.get("date"), str):
                    said["date"] = date.fromisoformat(said["date"])
                return {
                    "status": "success",
                    "result": session_prompt(track, data["week"], Session(**said)),
                }
            if op == "defense_prompt":
                track = Track.model_validate(data["track"])
                return {
                    "status": "success",
                    "result": defense_prompt(track, data["week"]),
                }
            if op == "jury_prompt":
                track = Track.model_validate(data["track"])
                return {"status": "success", "result": jury_prompt(track)}
            if op == "calendar":
                track = Track.model_validate(data["track"])
                start = date.fromisoformat(data["start"])
                out: Dict[str, Any] = {"sessions": [{**asdict(s), "date": s.date.isoformat()} for s in sessions(start, track.length_weeks)]}
                if data.get("today") is not None:  # 0 before the program begins, one past the last week after it
                    out["current_week"] = current_week(start, date.fromisoformat(data["today"]), track.length_weeks)
                return {"status": "success", "result": out}
            if op == "average":
                return {"status": "success", "result": self._average(Track.model_validate(data["track"]), data)}
            if op == "markdown":
                track = Track.model_validate(data["track"])
                state = State.model_validate(data["state"])
                return {"status": "success", "result": markdown(track, state)}
            if op == "restore":
                return {"status": "success", "result": restore(data["text"]).model_dump()}
        except KeyError as exc:
            return {"status": "error", "error": f"{op} needs {exc.args[0]!r}"}
        except Exception as exc:  # noqa: BLE001 — the envelope carries the reason
            return {"status": "error", "error": str(exc)}
        return {"status": "error", "error": f"unknown operation: {op!r}; there are load_track, session_prompt, defense_prompt, jury_prompt, calendar, average, markdown, restore"}

    @staticmethod
    def _average(track: Track, data: Dict) -> Dict:
        """The program's average by the track's weights, and whether it is passed. What is not graded yet is left out and named."""
        memos, defenses, capstone = data["memo_totals"], data.get("defense_results") or [], data.get("capstone_status")
        if not isinstance(memos, list) or any(m is not None and (isinstance(m, bool) or not isinstance(m, (int, float)) or not 0 <= m <= 100) for m in memos):
            raise ValueError("memo_totals is a list of grades from 0 to 100, null where a memo is not graded")
        if not isinstance(defenses, list) or any(d not in ("PASS", "FAIL") for d in defenses):
            raise ValueError("defense_results is a list of PASS and FAIL")
        if capstone not in (None, "ACCEPT", "REVISE"):
            raise ValueError("capstone_status is ACCEPT, REVISE or null")
        average = weighted_average(memos, defenses, capstone, track.weights)
        waiting = [name for name, there in (("memos", any(m is not None for m in memos)), ("defenses", defenses), ("capstone", capstone)) if not there]
        return {"average": average, "graduated": graduated(average, defenses, capstone, track.rubric), "not_graded_yet": waiting}

    def _load(self, data: Dict, params: Dict) -> Track:
        """A track file: the one the product names, or one the request names inside the product's folder. What a file holds is
        never quoted in an error: it says where the fault is."""
        mine = product_source(data, params, ("path",))
        path = mine["path"] if mine else in_folder(data["path"], params, self.config)
        try:
            return load_track(path)
        except TrackError as exc:
            if not isinstance(exc.__cause__, yaml.YAMLError):
                raise
            mark = getattr(exc.__cause__, "problem_mark", None)
            where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
            raise TrackError(f"the file is not valid YAML{where}") from None
        except UnicodeDecodeError:
            raise TrackError("the file is not text in UTF-8") from None
