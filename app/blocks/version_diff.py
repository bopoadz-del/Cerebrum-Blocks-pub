"""version_diff -- compare two clash-detection runs against the same model.

WHY THIS EXISTS
A single clash report is a snapshot. Coordination is iterative: a trade
reroutes a duct, the model is re-run, and the question that actually matters
is not "what clashes exist now" but "did that reroute *work*, and did it
break something else". This block answers that by matching findings between
two runs on the pair of elements involved, then bucketing every pair into
exactly one of four outcomes.

THE UNORDERED-PAIR KEY
geometry_engine judges an element pair, and a pair has no inherent order --
"duct D1 clashes with pipe P2" and "pipe P2 clashes with duct D1" describe
the same physical interpenetration. But nothing guarantees two independent
runs (different element iteration order, a re-exported IFC, a different
pass over the model) will record element_a/element_b the same way round
both times. If this block keyed findings on the ordered pair, a clash that
is reported as (D1, P2) in v1 and (P2, D1) in v2 -- same clash, same two
elements, never actually touched -- would be read as two different pairs:
one that vanished from v1 (a false "resolved") and one that appeared from
nowhere in v2 (a false "new"). Sorting the pair before using it as a key
collapses both spellings to one identity, so the match survives the swap.
See test_the_pair_key_is_unordered_not_a_coincidence for the mutation proof.

REGRESSED VS. NEW -- A DELIBERATE DISTINCTION
Both buckets describe "this pair is a problem in v2 that it wasn't in v1",
but they carry very different weight for a coordinator. "new" means this
pair was never checked and cleared before -- it simply was not part of the
v1 record (absent, or judged "unjudged" for lack of geometry). "regressed"
means v1 *proved* the pair clear -- measured, under a rule, no violation --
and v2 now disagrees. That is not a fresh finding; it is something that
used to work and now does not, which is a much stronger signal (a
re-route nudged something else, a rule tightened, geometry changed) and
deserves separate visibility rather than being buried in "new".
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

# Kinds that represent an actual, live problem. "unjudged" is excluded on
# purpose: it means the geometry could not be judged at all, which is
# neither a clash/clearance nor a proof of "clear" -- treating it as either
# would either hide a real problem or manufacture a false regression.
_ACTIVE_KINDS = ("clash", "clearance")
_CLEAR_KIND = "clear"
_KINDS = (*_ACTIVE_KINDS, _CLEAR_KIND, "unjudged")


def _pair_key(element_a: str, element_b: str) -> tuple[str, str]:
    """Sort the pair so (A, B) and (B, A) key identically.

    See the module docstring's UNORDERED-PAIR KEY section for why this is
    not cosmetic: it is the difference between correctly recognising a
    persisting clash and double-counting it as one resolved plus one new.
    """
    return tuple(sorted((element_a, element_b)))


def _clash_id(key: tuple[str, str]) -> str:
    """Stable identifier for a pair, derived from its sorted key.

    Exposed so a remediation proposal (score_proposals) can name the same
    pair a diff bucketed, without either side needing to agree on element
    ordering independently.
    """
    return "::".join(key)


def _entry(key: tuple[str, str], f1: Any | None, f2: Any | None) -> dict[str, Any]:
    return {
        "clash_id": _clash_id(key),
        "element_a": key[0],
        "element_b": key[1],
        "v1": f1.as_dict() if f1 is not None else None,
        "v2": f2.as_dict() if f2 is not None else None,
    }


def _read(findings: Any, run: str) -> list[Any]:
    """Findings as objects, or as the records they are when they come through a request."""
    if not isinstance(findings, (list, tuple)):
        raise ValueError(f"{run} must be a list of findings")
    out = []
    for n, item in enumerate(findings, 1):
        if isinstance(item, dict):
            record = dict(item)
            item = SimpleNamespace(**{"element_a": None, "element_b": None, "kind": None, **record}, as_dict=lambda record=record: record)
        if not getattr(item, "element_a", None) or not getattr(item, "element_b", None) or getattr(item, "kind", None) not in _KINDS:
            raise ValueError(f"finding {n} of {run} needs element_a, element_b and a kind out of {', '.join(_KINDS)}")
        out.append(item)
    return out


#: From the least to the worst that a run can say of a pair.
_WORSE = {_CLEAR_KIND: 0, "unjudged": 1, "clearance": 2, "clash": 3}


def _worst_of_each_pair(findings: list[Any], run: str, twice: list[dict[str, Any]]) -> dict[tuple[str, str], Any]:
    by_key: dict[tuple[str, str], list[Any]] = {}
    for finding in findings:
        by_key.setdefault(_pair_key(finding.element_a, finding.element_b), []).append(finding)
    for key, said in by_key.items():
        if len({f.kind for f in said}) > 1:
            twice.append({"clash_id": _clash_id(key), "run": run, "kinds": [f.kind for f in said]})
    return {key: max(said, key=lambda f: _WORSE[f.kind]) for key, said in by_key.items()}


def diff_versions(findings_v1: list[Any], findings_v2: list[Any]) -> dict[str, list[dict[str, Any]]]:
    """Bucket every element pair seen in either run into one outcome.

    * resolved   -- active (clash/clearance) in v1, and v2 has it as "clear"
                    or doesn't have it at all.
    * not_judged -- active in v1, and v2 could not judge it. Nobody knows
                    whether it is gone, so it is no success of a fix.
    * new        -- active in v2, and v1 was NOT a proof of "clear"
                    (v1 had no entry, or v1 was "unjudged" -- either way,
                    v1 never vouched for this pair).
    * regressed  -- v1 was "clear" (a measured, judged pass) and v2 is now
                    active. Kept separate from "new" -- see module docstring.
    * persisting -- active in both v1 and v2.

    Where one run judges a pair more than once, its worst finding counts, so
    that a clash is not covered by a "clear" beside it; a pair judged in
    different ways is named under ``judged_twice``.
    """
    twice: list[dict[str, Any]] = []
    v1_by_key = _worst_of_each_pair(_read(findings_v1, "findings_v1"), "findings_v1", twice)
    v2_by_key = _worst_of_each_pair(_read(findings_v2, "findings_v2"), "findings_v2", twice)

    result: dict[str, list[dict[str, Any]]] = {
        "new": [], "resolved": [], "regressed": [], "persisting": [], "not_judged": [],
    }

    for key in sorted(set(v1_by_key) | set(v2_by_key)):
        f1 = v1_by_key.get(key)
        f2 = v2_by_key.get(key)
        active1 = f1 is not None and f1.kind in _ACTIVE_KINDS
        active2 = f2 is not None and f2.kind in _ACTIVE_KINDS
        was_clear = f1 is not None and f1.kind == _CLEAR_KIND

        entry = _entry(key, f1, f2)

        if active1 and active2:
            result["persisting"].append(entry)
        elif active1 and f2 is not None and f2.kind != _CLEAR_KIND:
            result["not_judged"].append(entry)
        elif active1:
            result["resolved"].append(entry)
        elif active2 and not active1:
            if was_clear:
                result["regressed"].append(entry)
            else:
                result["new"].append(entry)
        # else: inactive in both (e.g. clear->clear, or absent->unjudged) --
        # not a live problem in either run, so it is not reported at all.

    if twice:
        result["judged_twice"] = twice
    return result


def _proposal_clash_id(proposal: Any) -> Any:
    if isinstance(proposal, dict):
        return proposal.get("clash_id")
    return getattr(proposal, "clash_id", None)


def score_proposals(proposals: list[Any], diff: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """How many proposed fixes actually landed in the "resolved" bucket.

    A proposal names the clash_id it targets (see _clash_id); "resolved"
    means diff_versions independently confirmed that exact pair moved out
    of active status between the two runs. ``rate`` is a plain fraction --
    guarded to 0.0 when nothing was proposed rather than raising, because
    "no proposals yet" is a normal, expected state for a fresh report, not
    an error condition a caller should have to catch.
    """
    if not isinstance(proposals, (list, tuple)) or not all(_proposal_clash_id(p) for p in proposals):
        raise ValueError("proposals must be a list, each naming the clash_id it is for")
    resolved_ids = {entry["clash_id"] for entry in diff["resolved"]}
    proposed = len(proposals)
    resolved = sum(1 for p in proposals if _proposal_clash_id(p) in resolved_ids)
    rate = (resolved / proposed) if proposed else 0.0
    return {"proposed": proposed, "resolved": resolved, "rate": rate}

from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock


# --------------------------------------------------------------------------
# Store block wrapper (generated by the mep_coordination port)
# --------------------------------------------------------------------------

_BLOCK_ID = "version_diff"


def _envelope(status, result=None, error=None, detail=None):
    return {
        "block_id": _BLOCK_ID,
        "status": status,
        "result": result,
        "error": error,
        "detail": detail,
    }


class VersionDiffBlock(UniversalBlock):
    """Diffs two finding sets (resolved / new / regressed / persisting) and scores proposals against the diff."""

    name = "version_diff"
    version = "1.0.0"
    description = "Diffs two finding sets (resolved / new / regressed / persisting) and scores proposals against the diff."
    layer = 3
    tags = ['mep', 'construction', 'coordination', 'versioning']
    requires = []

    default_config = {}

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": "{...}",
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "status", "type": "string", "label": "Status"},
                {"name": "result", "type": "json", "label": "Result"},
                {"name": "error", "type": "string", "label": "Error"},
                {"name": "detail", "type": "json", "label": "Detail"},
            ],
        },
    }

    _ACTIONS = {'diff': ('diff_versions', ['findings_v1', 'findings_v2']), 'score': ('score_proposals', ['proposals', 'diff'])}

    async def process(self, input_data, params=None):
        """Dispatch to the module function for the requested action."""
        payload = one_call(input_data, params)
        action = str(payload.get("action", "diff")).lower()
        spec = self._ACTIONS.get(action)
        if spec is None:
            return _envelope(
                "error",
                error="unknown action: {action}".format(action=action),
                detail={"known": sorted(self._ACTIONS)},
            )
        fn_name, arg_names = spec
        fn = globals()[fn_name]
        try:
            kwargs = {k: payload[k] for k in arg_names if k in payload}
            result = fn(**kwargs)
        except TypeError as exc:
            return _envelope(
                "error",
                error="missing or invalid arguments: {exc}".format(exc=exc),
                detail={"required": list(arg_names)},
            )
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope(
                "error", error=str(exc), detail={"type": type(exc).__name__}
            )
        return _envelope("ok", result)

    async def execute(self, input_data, params=None):
        """This block's own envelope, with the shared base around the call."""
        answer = (await super().execute(input_data, params))["result"]
        if isinstance(answer, dict) and "block_id" in answer:
            return answer
        why = answer if isinstance(answer, dict) else {}
        return _envelope("error", error=str(why.get("error") or "the call failed"), detail={"kind": why.get("error_kind")})
