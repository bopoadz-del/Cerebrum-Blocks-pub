"""For a block that answers in its own envelope: {block_id, status, result, error, detail}.

Such a block used to put ``process`` in the place of ``execute`` and so passed by the shared base: nothing it kept was in a
file, and what the product said beside the input was not seen. Here the call goes through the base and the answer comes back
in the block's own envelope.
"""

from __future__ import annotations

from typing import Any, Dict

from app.core.universal_base import UniversalBlock


async def own_answer(block: UniversalBlock, input_data: Any, params: Any = None) -> Dict[str, Any]:
    given, wrong = block.input_object(input_data)
    if wrong:
        return {"block_id": block.name, "status": "error", "result": None, "error": wrong, "detail": None}
    said = (await UniversalBlock.execute(block, given, params))["result"]
    if not isinstance(said, dict) or "block_id" not in said:  # the base refused the call, or the block broke in it
        why = said if isinstance(said, dict) else {"error": f"{block.name} gave no answer"}
        return {"block_id": block.name, "status": "error", "result": None, "error": why.get("error"), "detail": {"error_kind": why.get("error_kind")}}
    if "kept" in said and isinstance(said.get("result"), dict):  # run() hands on the result alone
        said = {**said, "result": {**said["result"], "kept": said["kept"]}}
        del said["kept"]
    return said
