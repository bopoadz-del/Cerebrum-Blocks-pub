"""A second way to the critical path, for the tests, from the definition and not from a backward pass.

The early dates: each activity in turn stands at the earliest half hour that breaks no rule. The floats: the activity is
slipped by one half hour more and more, the whole programme is worked out again each time, and it is looked up whether
the project then ends later or a date that must be kept is missed. The most it may slip is its total float; the most
before anything that follows it moves is its free float. Where a programme is late as it stands, the slip is backwards
and only what follows the activity is worked out: what else is late is not its doing. No late date of one activity is
ever worked out from that of another. It shares no code and no arithmetic with the block.

``network`` makes a random programme (calendars with short days, days off and night shifts, four link types, lags both
ways, date constraints, work under way), ``solve`` places it and ``as_xer`` writes it as Primavera would, dates and
floats included. Everything in a programme is in whole hours; the search goes by half hours, so that "up to the end of a
shift, not into the next" can be told from "into the next".
"""

from __future__ import annotations

from datetime import datetime, timedelta

from tests.blocks.primavera_files import clndr_data, table

T0 = datetime(2026, 1, 5)
BEFORE = 24 * 200  # hours before T0 that late dates may reach into
HOURS = BEFORE + 24 * 420
SHIFTS = {  # weekdays worked, and the hours of a day; the night shift ends at six the next morning
    "day": ([0, 1, 2, 3, 4], [(8, 12), (13, 17)]), "long": ([6, 0, 1, 2, 3], [(7, 17)]), "round": (list(range(7)), [(0, 24)]),
    "night": ([0, 1, 2, 3, 4], [(20, 30)]), "six": ([0, 1, 2, 3, 4, 5], [(9, 13), (14, 18)]),
}
CONSTRAINTS = ("CS_MSO", "CS_MSOA", "CS_MSOB", "CS_MEO", "CS_MEOA", "CS_MEOB", "CS_ALAP", "CS_MANDSTART", "CS_MANDFIN")
KINDS = {"task": "TT_Task", "start": "TT_Mile", "finish": "TT_FinMile"}


def at(hour: float) -> datetime:
    return T0 + timedelta(hours=hour - BEFORE)


def text(hour: float | None) -> str:
    return "" if hour is None else at(hour).strftime("%Y-%m-%d %H:%M")


class Broken(Exception):
    """A place beyond the days the search looks at."""


class Calendar:
    def __init__(self, rng):
        self.weekdays, self.shifts = SHIFTS[rng.choice(sorted(SHIFTS))]
        self.per_day = sum(b - a for a, b in self.shifts)
        self.other = {(T0 + timedelta(days=rng.randint(0, 60))).date(): rng.choice([[], [(9, 13)], self.shifts])
                      for _ in range(rng.randint(0, 5))}
        self.lay()

    def lay(self):
        worked = bytearray(2 * HOURS)  # half hours
        for k in range(-1, HOURS // 24):
            day = (T0 + timedelta(days=k - BEFORE // 24)).date()
            for a, b in self.other.get(day, self.shifts if day.weekday() in self.weekdays else []):
                for h in range(max(2 * (k * 24 + a), 0), min(2 * (k * 24 + b), 2 * HOURS)):
                    worked[h] = 1
        self.halves = [h for h, on in enumerate(worked) if on]  # each half hour that is worked
        self.before = [0]  # how many of them lie before a moment
        for on in worked:
            self.before.append(self.before[-1] + on)

    def data(self) -> str:
        written = lambda shifts: [(f"{a:02d}:00", f"{b % 24:02d}:00") for a, b in shifts]
        return clndr_data({(d + 1) % 7 + 1: written(self.shifts) for d in self.weekdays},
                          {d.isoformat(): written(s) for d, s in self.other.items()})

    def _half(self, n: int) -> int:
        if not 0 <= n < len(self.halves):
            raise Broken
        return self.halves[n]

    def walk(self, t: int, n: int) -> int:
        """The moment so many working half hours after (before) t."""
        return t if not n else self._half(self.before[t] + n - 1) + 1 if n > 0 else self._half(self.before[t] + n)

    def opens(self, t: int) -> int:
        return self._half(self.before[t])

    def closes(self, t: int) -> int:
        return self._half(self.before[t] - 1) + 1

    def between(self, a: int, b: int) -> int:
        return self.before[b] - self.before[a]


def network(rng, under_way: bool):
    calendars, items = [Calendar(rng) for _ in range(rng.randint(1, 3))], []
    now = BEFORE + (24 * rng.randint(14, 20) + 7 if under_way else 24 * rng.randint(0, 4) + rng.choice([0, 7, 8]))
    for i in range(rng.randint(3, 9)):
        clock, kind = rng.choice(calendars), rng.choices(sorted(KINDS), [1, 1, 8])[0]
        lasts = rng.randint(1, 60) if kind == "task" else 0
        a = {"clock": clock, "kind": kind, "lasts": lasts, "left": lasts, "begun": None, "done": None, "held": (None, None), "links": [
            (b, rng.choices(["FS", "SS", "FF", "SF"], [5, 3, 3, 1])[0], rng.choice([0, 0, 0, rng.randint(1, 30), -rng.randint(1, 12)]))
            for b in range(i) if rng.random() < 0.35]}
        if rng.random() < 0.2:
            code = rng.choice(CONSTRAINTS)
            a["held"] = (code, BEFORE + 24 * rng.randint(3, 45) + (8 if code in ("CS_MSO", "CS_MSOA", "CS_MSOB", "CS_MANDSTART") else 17))
        chance = rng.random() if under_way else 1
        if chance < 0.35:
            a["begun"] = clock.opens(2 * (BEFORE + 24 * rng.randint(0, 8) + 7)) // 2
            a["done"] = max(a["begun"], min(now, clock.walk(2 * a["begun"], 2 * lasts) // 2)) if lasts else a["begun"]
            a["left"] = 0
        elif chance < 0.65 and lasts:
            a["begun"], a["left"] = clock.opens(2 * (BEFORE + 24 * rng.randint(3, 12) + 7)) // 2, rng.randint(1, lasts)
        items.append(a)
    options = {"override": under_way and rng.random() < 0.4, "from_actual": rng.random() < 0.4, "open_critical": rng.random() < 0.1,
               "must": BEFORE + 24 * rng.randint(40, 80) if rng.random() < 0.2 else None, "float": rng.choice(["FT_FF", "FT_FF", "FT_SF"])}
    return calendars, items, now, options


class Programme:
    """A programme in half hours. ``place`` works it out, with one activity slipped when that is asked."""

    def __init__(self, items, now, options):
        twice = lambda hour: None if hour is None else 2 * hour
        self.items = [{**a, "left": 2 * a["left"], "begun": twice(a["begun"]), "done": twice(a["done"]), "code": a["held"][0],
                       "day": twice(a["held"][1]), "links": [(b, kind, 2 * lag) for b, kind, lag in a["links"] if not (
                           options["override"] and a["begun"] is not None and items[b]["done"] is None)]} for a in items]
        self.now, self.options, self.must = 2 * now, options, twice(options["must"])
        self.live = [i for i, a in enumerate(self.items) if a["done"] is None]
        self.followed = {b for a in self.items for b, _kind, _lag in a["links"]}
        self.base = {}
        self.base, asked = self.place()
        self.end = max([self.base[i][1] for i in self.live] or [a["done"] for a in self.items])
        self.last = self.end if self.must is None else self.must
        self.late_as_it_stands = self.broken(self.base, asked)
        for i in reversed(self.live):
            a = self.items[i]
            if a["code"] == "CS_ALAP" and a["begun"] is None:
                far = self.furthest(i, self.moves)
                if far > 0:
                    self.base[i] = self.slipped(i, far, self.moves)

    # ---------- one activity ----------
    def fixed(self, a):
        return a["code"] == "CS_MANDFIN" or (a["code"] == "CS_MANDSTART" and a["begun"] is None)

    def starting(self, a, t):
        clock = a["clock"]
        if a["left"]:
            t = clock.opens(t)
            return t, clock.walk(t, a["left"])
        t = t if a["kind"] != "start" and t == clock.closes(t) else clock.opens(t)
        return t, t

    def ending(self, i, t, asked=True):
        """The place whose finish is at t, or where work goes on when t falls in a break. ``asked``: by a link."""
        a, clock = self.items[i], self.items[i]["clock"]
        finish = t if t in (clock.closes(t), clock.opens(t)) else clock.opens(t)
        if not a["left"]:
            return finish, finish
        # Primavera ends work with its shift: work that did so and is now asked to end in the break after goes on past it
        if asked and finish != clock.closes(t) and self.base and self.base[i][1] == clock.closes(self.base[i][1]):
            finish += finish == clock.opens(t) and t != self.base[i][1] and clock.closes(t) != t
        return clock.opens(clock.walk(clock.closes(finish), -a["left"])), finish

    def asked_by(self, b, kind, lag, place, held, alone):
        """The moment a link asks for; None when the earlier activity has no say in it."""
        a, clock, by_finish = self.items[b], self.items[b]["clock"], kind in ("FS", "FF")
        if a["done"] is not None:
            t = clock.walk(a["done"] if by_finish else a["begun"], lag)
            if alone:
                return place[b][0] if b in held else None
            return max(t, place[b][0]) if b in held else t
        if by_finish:
            return clock.walk(place[b][1], lag)
        if a["begun"] is not None and lag > 0:
            lag = max(0, lag - max(0, clock.between(a["begun"], self.now)))  # what is left of it
            if self.options["from_actual"]:
                return None if alone else clock.walk(self.now, lag)
        return clock.walk(place[b][0], lag)

    # ---------- the whole programme ----------
    def place(self, slip=None, at=None, alone=False, near=None):
        """{number: (start, finish)}, and the moments asked of each. ``slip`` stands ``at`` a given place; ``alone``: only
        what follows it is placed, by nothing but what comes from it, or from those ``near`` it."""
        place, asked, held = {}, {}, set()
        for i, a in enumerate(self.items):
            if i == slip:
                place[i] = at
                continue
            if alone and (i < slip or not any(b in place for b, _k, _l in a["links"])):
                continue
            asks = [(kind in ("FS", "SS"), t) for b, kind, lag in a["links"] if b in place and (near is None or b in near)
                    and (t := self.asked_by(b, kind, lag, place, held, alone)) is not None]
            starts, ends = ([t for by_start, t in asks if by_start is side] for side in (True, False))
            asked[i] = (list(starts), list(ends))
            if a["done"] is not None:
                t = max([*starts, *ends, self.now])
                if t > self.now:
                    held.add(i)
                if t > self.now or not alone:
                    place[i] = (t, t)
                continue
            if self.fixed(a):
                if not alone:
                    place[i] = self.stands_on(i)
                continue
            if not alone:
                starts.append(self.now)
                if a["code"] in ("CS_MSO", "CS_MSOA") and a["begun"] is None:
                    starts.append(a["day"])
                if a["code"] in ("CS_MEO", "CS_MEOA"):
                    ends.append(a["day"])
            if not starts and not ends:
                continue
            place[i] = self.starting(a, max(starts)) if starts else self.ending(i, max(ends))
            if ends and starts and place[i][1] < max(ends):
                place[i] = self.ending(i, max(ends))
        return place, asked

    def stands_on(self, i):
        a, clock = self.items[i], self.items[i]["clock"]
        if a["code"] == "CS_MANDSTART":
            return self.starting(a, a["day"])
        t = a["day"] if a["kind"] != "finish" and not a["left"] and a["day"] == clock.opens(a["day"]) else clock.closes(a["day"])
        return (clock.walk(t, -a["left"]), t) if a["left"] else (t, t)

    # ---------- what may not happen ----------
    def broken(self, place, asked):
        """If the project ends too late, or a date that must be kept is not."""
        for i, a in enumerate(self.items):
            if a["done"] is not None:
                continue
            if self.fixed(a):
                start, finish = self.stands_on(i)
                starts, ends = asked.get(i, ((), ()))
                if any(self.starting(a, t)[0] > start for t in starts) or any(self.ending(i, t)[1] > finish for t in ends):
                    return True
                continue
            if i not in place:
                continue
            (start, finish), code, day = place[i], a["code"], a["day"]
            if finish > self.last or (self.options["open_critical"] and i not in self.followed and finish > self.base[i][1]):
                return True
            if code == "CS_MEOB" and finish > day or code == "CS_MEO" and finish > max(day, self.ending(i, day, False)[1]):
                return True
            if a["begun"] is None and (code == "CS_MSOB" and start > day or code == "CS_MSO" and start > max(day, self.starting(a, day)[0])):
                return True
        return False

    def too_late(self, i, at):
        """If the project suffers when ``i`` stands there."""
        return self.broken(*self.place(i, at, self.late_as_it_stands))

    def moves(self, i, at):
        """If anything that follows ``i`` moves when it stands there, or the project ends later."""
        place = self.place(i, at)[0]
        if at[1] > self.end:
            return True
        near, through = {i}, True
        while through:  # what follows it through work that is finished follows it too
            through = {j for j, a in enumerate(self.items) if a["done"] is not None and j not in near
                       and any(b in near for b, _k, _l in a["links"])}
            near |= through
        for j, a in enumerate(self.items):
            if a["done"] is None and any(b in near for b, _k, _l in a["links"]):
                if self.fixed(a):
                    (start, finish), asked = self.base[j], self.place(i, at, alone=True, near=near)[1]
                    starts, ends = asked.get(j, ((), ()))
                    if any(self.starting(a, t)[0] > start for t in starts) or any(self.ending(j, t)[1] > finish for t in ends):
                        return True
                elif place[j][0] > self.base[j][0] or place[j][1] > self.base[j][1]:
                    return True
        return False

    # ---------- the slip ----------
    def slipped(self, i, n, wrong=None):
        """Its place n working half hours later (earlier). A milestone in a break stands where its kind does."""
        a, clock = self.items[i], self.items[i]["clock"]
        start, finish = self.base[i]
        if not n:
            return start, finish
        start, finish = clock.opens(clock.walk(start, n)), clock.closes(clock.walk(clock.closes(finish), n))
        if a["left"]:
            return start, finish
        return (start, start) if a["kind"] != "finish" and not (wrong and wrong(i, (start, start))) else (finish, finish)

    def furthest(self, i, wrong):
        """The most half hours it may slip, less than none when it is late as it stands."""
        def fails(n):
            try:
                return wrong(i, self.slipped(i, n))
            except Broken:
                return n > 0
        low, high = 0, 1
        while fails(low):
            low, high = 2 * low - 1, low
        while not fails(high):
            low, high = high, 2 * high
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (low, middle) if fails(middle) else (middle, high)
        return low


def solve(items, now, options):
    """{number: (early start, early finish, late start, late finish, total float, free float)} and the end of all, in
    hours. A float that ends just before a shift opens is the whole hours up to there."""
    p = Programme(items, now, options)
    out = {}
    for i in p.live:
        a, clock, (start, finish) = p.items[i], p.items[i]["clock"], p.base[i]
        free = max(0, -(-p.furthest(i, p.moves) // 2))
        if p.fixed(a):
            out[i] = (start / 2, finish / 2, start / 2, finish / 2, 0, free)
            continue
        total = -(-p.furthest(i, p.too_late) // 2)
        late = p.slipped(i, 2 * total, p.too_late)
        if not total and p.too_late(i, late):  # its early date is past the limit by a break and no work
            late = (clock.opens(start), clock.closes(finish)) if a["left"] else (clock.closes(finish),) * 2
        elif not total and a["left"]:
            late = clock.opens(start), clock.closes(finish)
        out[i] = (start / 2, finish / 2, late[0] / 2, late[1] / 2, total, free)
    return out, p.end / 2


def as_xer(calendars, items, now, options, placed, end) -> str:
    yes = lambda key: "Y" if options[key] else "N"
    rows = []
    for i, a in enumerate(items):
        p, (code, day) = placed.get(i), a["held"]
        rows.append([
            i + 1, 1, calendars.index(a["clock"]) + 1, f"T{i}", KINDS[a["kind"]],
            "TK_Complete" if a["done"] is not None else "TK_Active" if a["begun"] is not None else "TK_NotStart", a["lasts"], a["left"],
            p[4] if p else "", text(a["begun"]), text(a["done"]), text(p[0]) if p else "", text(p[1]) if p else "", code or "",
            text(day) if code != "CS_ALAP" else ""])
    return "\n".join([
        *table("PROJECT", ["proj_id", "proj_short_name", "clndr_id", "last_recalc_date", "plan_end_date", "scd_end_date"],
               [[1, "P", 1, text(now), text(options["must"]), text(end)]]),
        *table("CALENDAR", ["clndr_id", "clndr_name", "day_hr_cnt", "clndr_data"],
               [[k, f"C{k}", c.per_day, c.data()] for k, c in enumerate(calendars, start=1)]),
        *table("SCHEDOPTIONS", ["proj_id", "sched_retained_logic", "sched_progress_override", "sched_lag_early_start_flag",
                                "sched_open_critical_flag", "sched_float_type", "sched_calendar_on_relationship_lag"],
               [[1, "N" if options["override"] else "Y", yes("override"), "N" if options["from_actual"] else "Y", yes("open_critical"),
                 options["float"], "rcal_Predecessor"]]),
        *table("TASK", ["task_id", "proj_id", "clndr_id", "task_code", "task_type", "status_code", "target_drtn_hr_cnt", "remain_drtn_hr_cnt",
                        "total_float_hr_cnt", "act_start_date", "act_end_date", "early_start_date", "early_end_date", "cstr_type", "cstr_date"], rows),
        *table("TASKPRED", ["task_id", "pred_task_id", "pred_type", "lag_hr_cnt"],
               [[i + 1, b + 1, f"PR_{kind}", lag] for i, a in enumerate(items) for b, kind, lag in a["links"]]), "%E"])
