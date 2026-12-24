"""One call and its two places: what the program says beside the input, and the input, which may be what a request sent.

Who asks and for which customer are the program's words and never the request's. So a field that both places say must
say the same in both. When the program says one of the two beside the input, the input cannot add the other by itself.
A call that says neither beside the input is the program's own, whole. A field the action does not have is refused: it
is a misspelt one, or a filter that would be left out without a word.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from .store import Refused

CUSTOMER = "tenant_id"
#: Where a call without a product around it works. A request never chooses it for a program that said who or where.
PLACE = ("database_url", "folder", "secret")
#: A server that calls every block in one way says the customer and the person on every call, also where an action has
#: no such field, and marks the call with this name. What the action has no place for is then left out.
SERVER = "_namespace"


class Act(NamedTuple):
    """What an action does, the fields it takes, and which of them say who asks: the first one, and its other names."""

    do: Callable[..., dict[str, Any]]
    takes: tuple[str, ...]
    who: tuple[str, ...] = ()


def _same(one: Any, other: Any) -> bool:
    return bool(one == other) and isinstance(one, bool) is isinstance(other, bool)


def _refuse(field: str) -> None:
    raise Refused(f"{field} is said beside the input and differently in it; what the program says is not the input's to change")


def the_action(action: Any, beside: dict[str, Any], inside: dict[str, Any], default: Any = None) -> Any:
    """The action, taken out of both places."""
    said = [each for each in (action, beside.pop("action", None), inside.pop("action", None)) if each is not None]
    if any(not _same(each, said[0]) for each in said):
        _refuse("action")
    return said[0] if said else default


def _person(place: dict[str, Any], who: tuple[str, ...]) -> tuple[bool, Any]:
    """Whether a place says who asks, and whom, under any of the field's names."""
    named = [place.pop(name) for name in who if name in place]
    known = [each for each in named if each is not None]
    if any(not _same(each, known[0]) for each in known):
        raise Refused(f"{' and '.join(who)} say different things, and both say who it is")
    return bool(named), known[0] if known else None


def the_fields(name: str, act: Act, beside: dict[str, Any], inside: dict[str, Any], place: tuple[str, ...] = (),
               rights_checked: bool = False) -> dict[str, Any]:
    """Every field once, from both places, or ``Refused``. ``rights_checked``: the block looks up what the person may do
    for that customer, so the input may name the customer when the program names the person."""
    beside, inside = dict(beside), dict(inside)
    if SERVER in beside:
        for field in {SERVER, CUSTOMER, "user_id"} - {*act.who, *({CUSTOMER} & set(act.takes))}:
            beside.pop(field, None), inside.pop(field, None)
    unknown = sorted({str(field) for field in (*beside, *inside) if field not in act.takes and field not in place})
    if unknown:
        raise Refused(f"{name} has no field {', '.join(map(repr, unknown))}; it takes: {', '.join(act.takes)}")

    (named, person), (claimed, claim) = _person(beside, act.who), _person(inside, act.who)
    if named and claim is not None and not _same(person, claim):
        _refuse(" or ".join(act.who))
    for field in beside.keys() & inside.keys():
        if inside[field] is not None and not _same(beside[field], inside[field]):
            _refuse(field)

    alone = {field for field, value in inside.items() if value is not None and field not in beside}
    if CUSTOMER in beside and claim is not None and not named:
        raise Refused(f"{act.who[0]} (who it is) stands only in the input; say it beside the input, as tenant_id is said")
    if named and CUSTOMER in alone and not rights_checked:
        raise Refused(f"{CUSTOMER} (the customer) stands only in the input; say it beside the input, as {act.who[0]} is said")
    chosen = sorted(alone & set(place))
    if chosen:  # a database and a folder are places, and none of them is a request's to name
        raise Refused(f"{', '.join(chosen)} stands only in the input; where this works is for the program to say, beside the input")

    fields = {**inside, **beside}
    if named or claimed:
        fields[act.who[0]] = person if named else claim
    return fields
