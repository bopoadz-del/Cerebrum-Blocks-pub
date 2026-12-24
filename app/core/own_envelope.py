"""For blocks whose ``execute`` answers in their own words: ``{"block_id", "status": "ok" | "refused" | "error", "result", ...}``.

They used to call ``process`` directly and so went past the shared base: nothing of what they said was kept, and a request
could change what the program had said. Now they go through it and only the outer shape is taken off again.
"""

from __future__ import annotations

from typing import Any, Dict


def own_envelope(answer: Dict[str, Any], block_id: str) -> Dict[str, Any]:
    """The block's own answer out of the shared base's one. A refusal of the base itself is put in the same words."""
    said = answer.get("result")
    if not isinstance(said, dict) or "block_id" not in said:
        said = said if isinstance(said, dict) else {}
        return {"block_id": block_id, "status": "error", "result": None, "error": said.get("error") or "the call failed",
                "detail": {"kind": said.get("error_kind")}}
    note = said.get("kept")
    if note and isinstance(said.get("result"), dict):
        said = {**said, "result": {**said["result"], "kept": note}}
    return said
