"""The forward and the backward pass, the way Primavera makes them. There is no other pass in this block.

A network is ``Work`` items, each on its own clock, tied by ``Tie`` links. Under way, finished work stands on its actual
dates, started work has only its remaining duration left, and nothing that is left starts before the data date.

Total float is what an activity can slip before the project ends later than it does (than its must-finish date, where the
file has one) or a date it must keep is broken. So the backward pass undoes the forward one, link by link: a late date is
the last one from which the forward pass still keeps every limit.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from .models import Refused

START, FINISH = "start", "finish"
#: What each constraint holds: (which end of the activity, not before the date, not after it).
HOLDS = {
    "start on": (START, True, True), "start on or after": (START, True, False), "start on or before": (START, False, True),
    "finish on": (FINISH, True, True), "finish on or after": (FINISH, True, False), "finish on or before": (FINISH, False, True),
}
FORCED = {"mandatory start": START, "mandatory finish": FINISH}
LATE = "as late as possible"
#: Every moment is a whole minute, so half a minute less says "before it, not at it".
HALF = Fraction(1, 2)


class CircularDependencyError(Refused):
    """The activities wait for each other in a loop."""


class UnknownActivityError(Refused):
    """A link or a change names an activity the network does not hold."""


@dataclass
class Tie:
    """A link from an earlier activity. ``clock`` counts the lag."""

    before: str
    kind: str = "FS"
    lag: Any = 0
    clock: Any = None


@dataclass
class Work:
    id: str
    clock: Any
    planned: Any
    left: Any = None  # what remains; the whole duration when it has not started
    kind: str = "task"
    ties: list[Tie] = field(default_factory=list)
    started: Any = None
    finished: Any = None
    holds: list[tuple[str, Any]] = field(default_factory=list)  # (constraint, date)
    not_before: Any = None  # from outside the network: links to other projects, a resume date
    not_after: Any = None


@dataclass
class Placed:
    """Where an activity stands. For started work the early and late dates are those of what remains of it."""

    early_start: Any
    early_finish: Any
    late_start: Any = None
    late_finish: Any = None
    total_float: Any = None  # in the activity's own working time; None when it is finished
    free_float: Any = None
    drivers: list[str] = field(default_factory=list)


@dataclass
class Passed:
    order: list[str]
    placed: dict[str, Placed]
    finish: Any
    #: Finished work that stands after work not finished: links that hold what follows it.
    out_of_order: list[str]


def topological_order(before: dict[str, list[str]]) -> list[str]:
    """Ids with every predecessor before its successor; ties by id, so the order is always the same."""
    after: dict[str, list[str]] = {i: [] for i in before}
    for i, earlier in before.items():
        for b in earlier:
            if b not in after:
                raise UnknownActivityError(f"Activity '{i}' references unknown predecessor '{b}'")
            after[b].append(i)
    waiting = {i: len(earlier) for i, earlier in before.items()}
    ready = [i for i, n in waiting.items() if n == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        done = heapq.heappop(ready)
        order.append(done)
        for i in after[done]:
            waiting[i] -= 1
            if waiting[i] == 0:
                heapq.heappush(ready, i)
    if len(order) != len(before):
        loop = sorted(set(waiting) - set(order))
        shown = ", ".join(loop[:20]) + (f" and {len(loop) - 20} more" if len(loop) > 20 else "")
        raise CircularDependencyError(f"Circular dependency among: {shown}")
    return order


def run(items: list[Work], data_date: Any, *, must_finish: Any = None, override: bool = False,
        lag_from_actual_start: bool = False, open_ends_critical: bool = False, float_kind: str = FINISH) -> Passed:
    """Both passes. ``override``: started work goes on without waiting for unfinished predecessors (progress override);
    otherwise what remains of it waits for them (retained logic). ``must_finish``: late dates count back from it.
    ``float_kind``: finish, start or smallest."""
    by_id = {w.id: w for w in items}
    order = topological_order({w.id: [t.before for t in w.ties] for w in items})
    ties: dict[str, list[Tie]] = {}
    after: dict[str, list[tuple[Work, Tie]]] = {w.id: [] for w in items}
    for w in items:
        begun = w.started is not None or w.finished is not None
        ties[w.id] = [t for t in w.ties if not (override and begun and by_id[t.before].finished is None)]
        for t in ties[w.id]:
            after[t.before].append((w, t))

    placed: dict[str, Placed] = {}
    held: set[str] = set()
    for i in order:
        w = by_id[i]
        starts, finishes = [data_date], []
        for t in ties[i]:
            at = _reaches(by_id[t.before], placed[t.before], t, data_date, lag_from_actual_start, t.before in held)
            (starts if t.kind in ("FS", "SS") else finishes).append(at)
        if w.not_before is not None:
            starts.append(w.not_before)
        if w.finished is not None:  # its early dates only pass on what it waits for
            at = max([*starts, *finishes])
            placed[i] = Placed(at, at)
            if at > data_date:
                held.add(i)
            continue
        begun = w.started is not None
        for name, at in w.holds:
            end, no_sooner, _ = HOLDS.get(name, (None, False, False))
            if no_sooner and not (begun and end == START):
                (starts if end == START else finishes).append(at)
        placed[i] = _place(w, starts, finishes)
        forced = _forced(w, begun)
        if forced:
            placed[i] = Placed(*_span(w, *forced))

    live = [i for i in order if by_id[i].finished is None]
    finish = max([placed[i].early_finish for i in live] or [w.finished for w in items])
    until = lambda i, limits: _until(by_id[i], after[i], placed, limits, data_date, lag_from_actual_start)
    stands: dict[str, tuple[Any, Any]] = {}
    for i in reversed(order):  # as late as possible: up to what follows, or the end of all, latest first
        w = by_id[i]
        if any(name == LATE for name, _ in w.holds) and w.finished is None and w.started is None:
            begin, end = until(i, stands)
            end = finish if end is None else min(end, finish)
            later = _latest_place(w, placed[i], w.clock.whole(_most(w, begin, end)), begin, end)
            if later[1] > placed[i].early_finish:
                placed[i] = Placed(*later, free_float=0)
        stands[i] = until(i, stands) if w.finished is not None else (placed[i].early_start, placed[i].early_finish)
    for i in order:
        if by_id[i].finished is None and _forced(by_id[i], by_id[i].started is not None) is None:
            placed[i].drivers = _drivers(by_id[i], placed[i], [
                (t.kind, t.before, _reaches(by_id[t.before], placed[t.before], t, data_date, lag_from_actual_start, t.before in held))
                for t in ties[i]])

    last = finish if must_finish is None else must_finish
    limits: dict[str, tuple[Any, Any]] = {}
    for i in reversed(order):
        w, p, clock = by_id[i], placed[i], by_id[i].clock
        begin, end = limits[i] = until(i, limits)
        if w.finished is not None:
            continue
        begun = w.started is not None
        forced = _forced(w, begun)
        if forced:
            limits[i] = p.late_start, p.late_finish = _span(w, *forced)
        else:
            ends = [at for at in (end, w.not_after, last, p.early_finish if open_ends_critical and not after[i] else None) if at is not None]
            begins = [] if begin is None else [begin]
            for name, at in w.holds:
                side, no_sooner, no_later = HOLDS.get(name, (None, False, False))
                if no_later and not (begun and side == START):
                    # "on" a date is where that date puts it; "on or before" is the date itself
                    (begins if side == START else ends).append(at if not no_sooner else _on(w, side, at))
            begin, end = limits[i] = min(begins, default=None), min(ends)
            p.late_start, p.late_finish = _latest_place(w, p, clock.up(_most(w, begin, end)), begin, end)
        by_start = clock.work(p.late_start) - clock.work(p.early_start)
        by_finish = clock.work(p.late_finish) - clock.work(p.early_finish)
        p.total_float = {FINISH: by_finish, START: by_start}.get(float_kind, min(by_start, by_finish))
        if p.free_float is not None:
            continue
        begin, end = until(i, stands)
        p.free_float = max(0, clock.up(_most(w, begin, finish if end is None else min(end, finish))) - clock.work(p.early_finish))
    return Passed(order, placed, finish, sorted(held))


def _forced(w: Work, begun: bool) -> tuple[str, Any] | None:
    for name, at in w.holds:
        if name in FORCED and not (begun and FORCED[name] == START):
            return FORCED[name], at
    return None


def _span(w: Work, end: str, at: Any) -> tuple[Any, Any]:
    """Start and finish of what is left of an activity that starts, or finishes, at a moment."""
    clock = w.clock
    if not w.left:  # a moment outside working time goes to the next shift when it starts something, else to the last
        done = clock.work(at)
        opens, closes = clock.begin(done), clock.end(done)
        if end == START:
            at = opens if w.kind == "start_milestone" or closes != at else at
        else:
            at = closes if w.kind == "finish_milestone" or opens != at else at
        return at, at
    if end == START:
        done = clock.work(at)
        return clock.begin(done), clock.end(done + w.left)
    done = clock.work(at)
    return clock.begin(done - w.left), clock.end(done)


def _place(w: Work, starts: list, finishes: list) -> Placed:
    """The earliest place that every start and every finish that was asked for allows."""
    begin, end = _span(w, START, max(starts))
    if finishes and max(finishes) > end:
        finish = max(finishes)
        begin, end = _span(w, FINISH, finish)
        if end < finish:  # it falls outside this activity's working time: it is met when work goes on
            end = w.clock.begin(w.clock.work(finish))
            begin = begin if w.left else end
    return Placed(begin, end)


def _drivers(w: Work, p: Placed, reached: list[tuple[str, str, Any]]) -> list[str]:
    """The earlier activities whose links the dates stand against: one working minute less and the link is broken."""
    out = []
    for kind, before, at in reached:
        mine = p.early_start if kind in ("FS", "SS") else p.early_finish
        if at == mine or (w.left and w.clock.work(at) == w.clock.work(mine)):
            out.append(before)
    return out


def _reaches(before: Work, p: Placed, t: Tie, data_date: Any, from_actual: bool, held: bool) -> Any:
    """The moment a link lets the later activity start, or finish."""
    from_finish = t.kind in ("FS", "FF")
    if before.finished is not None:
        at = _later(t.clock, before.finished if from_finish or before.started is None else before.started, t.lag)
        return max(at, p.early_finish) if held else at
    if from_finish:
        return _later(t.clock, p.early_finish, t.lag)
    if before.started is not None and t.lag > 0:
        rest = max(0, t.lag - max(0, t.clock.work(data_date) - t.clock.work(before.started)))
        return _later(t.clock, data_date if from_actual else p.early_start, rest)
    return _later(t.clock, p.early_start, t.lag)


# ---------- backwards: what each step of the forward pass still allows ----------
def _until(w: Work, after: list, placed: dict[str, Placed], limits: dict[str, tuple[Any, Any]], data_date: Any,
           from_actual: bool) -> tuple[Any, Any]:
    """The latest start and the latest finish of ``w`` that keep everything after it within ``limits``; None: no limit."""
    starts, finishes = [], []
    for later, t in after:
        limit = _asked(later, placed[later.id], t.kind in ("FS", "SS"), *limits[later.id])
        if limit is None:
            continue
        if later.finished is not None:  # it hands on what it waits for only when that is after the data date
            limit = max(limit, data_date)
        if w.finished is not None:
            finishes.append(limit)
            continue
        lag, by_start = t.lag, t.kind in ("SS", "SF")
        if by_start and w.started is not None and lag > 0:
            if from_actual:
                continue
            lag = max(0, lag - max(0, t.clock.work(data_date) - t.clock.work(w.started)))
        if lag:
            limit = t.clock.begin((t.clock.work(limit) if lag > 0 else _before(t.clock, limit)) - lag)
        (starts if by_start else finishes).append(limit)
    return min(starts, default=None), min(finishes, default=None)


def _asked(w: Work, p: Placed, start: bool, begin: Any, end: Any) -> Any:
    """The latest moment a link may ask of ``w``, as its start or as its finish, so that ``w`` starts by ``begin`` and
    ends by ``end``."""
    if w.finished is not None:
        return end
    clock = w.clock
    if not w.left:
        end = end if begin is None else min(begin, end)
        if start and w.kind == "start_milestone":
            return clock.begin(_before(clock, end))
        return _kept(clock, end)
    most = _most(w, begin, end)
    if start:
        return clock.begin(most - w.left)
    # Primavera ends work with a shift, never in the break after it; only what already stands after the break may stay there
    after_it = p.early_finish != clock.end(clock.work(p.early_finish)) and clock.begin(most) <= end
    return clock.begin(most) if after_it else clock.end(most)


def _most(w: Work, begin: Any, end: Any) -> Any:
    """The work that lies before the finish of ``w`` when it starts by ``begin`` and ends by ``end``, whichever is first."""
    most = w.clock.work(end)
    if begin is None:
        return most
    return min(most, _before(w.clock, begin) + w.left if w.left else w.clock.work(begin))


def _before(clock: Any, at: Any) -> Any:
    """The most work after which going on is not later than a moment: in a break, going on is after the break."""
    done = clock.work(at)
    return done if clock.begin(done) <= at else done - HALF


def _kept(clock: Any, at: Any) -> Any:
    """The latest moment that stands, on this clock, not later than ``at``: what falls in a break stands after it."""
    done = clock.work(at)
    return at if clock.begin(done) <= at else clock.end(done)


def _on(w: Work, side: str, at: Any) -> Any:
    """Where a date that is asked for puts the start, or the finish."""
    if side == START:
        return max(at, _span(w, START, at)[0])
    done = w.clock.work(at)
    return at if w.clock.end(done) == at else w.clock.begin(done)


def _latest_place(w: Work, p: Placed, most: Any, begin: Any, end: Any) -> tuple[Any, Any]:
    """Start and finish of ``w`` with so much work before its finish, within the latest start and finish. A milestone that
    cannot slip stands on its early date; one that can, on the side of a break its kind stands on in Primavera."""
    opens, closes = w.clock.begin(most - w.left), w.clock.end(most)
    if w.left:
        return opens, closes
    end = end if begin is None else min(begin, end)
    if w.clock.work(p.early_finish) == most and p.early_finish <= end:
        return p.early_finish, p.early_finish
    at = opens if w.kind != "finish_milestone" and opens <= end else closes
    return at, at


def _later(clock: Any, at: Any, lag: Any) -> Any:
    """A moment, and the working time of a lag after it (before it, when the lag is negative)."""
    return at if not lag else clock.end(clock.work(at) + lag) if lag > 0 else clock.begin(clock.work(at) + lag)


def longest_path(passed: Passed) -> set[str]:
    """The activities that end last, and every activity whose link drives one of them, back to the start."""
    found: set[str] = set()
    waiting = [i for i, p in passed.placed.items() if p.early_finish == passed.finish and p.total_float is not None]
    while waiting:
        i = waiting.pop()
        if i not in found:
            found.add(i)
            waiting += passed.placed[i].drivers
    return found
