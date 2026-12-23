"""A second way to the critical path, for the tests: hour by hour, it looks for the earliest and the latest place that
breaks no rule and repeats until nothing moves. It shares no code and no arithmetic with the block.

``network`` makes a random programme (calendars with short days, days off and night shifts, four link types, lags both
ways, date constraints, work under way), ``solve`` places it and ``as_xer`` writes it as Primavera would, dates and
floats included.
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


def at(hour: int) -> datetime:
    return T0 + timedelta(hours=hour - BEFORE)


def text(hour: int | None) -> str:
    return "" if hour is None else at(hour).strftime("%Y-%m-%d %H:%M")


class Calendar:
    def __init__(self, rng):
        self.weekdays, self.shifts = SHIFTS[rng.choice(sorted(SHIFTS))]
        self.per_day = sum(b - a for a, b in self.shifts)
        self.other = {(T0 + timedelta(days=rng.randint(0, 60))).date(): rng.choice([[], [(9, 13)], self.shifts])
                      for _ in range(rng.randint(0, 5))}
        self.worked = bytearray(HOURS)
        for k in range(-1, HOURS // 24):
            day = (T0 + timedelta(days=k - BEFORE // 24)).date()
            for a, b in self.other.get(day, self.shifts if day.weekday() in self.weekdays else []):
                for h in range(max(k * 24 + a, 0), min(k * 24 + b, HOURS)):
                    self.worked[h] = 1

    def data(self) -> str:
        written = lambda shifts: [(f"{a:02d}:00", f"{b % 24:02d}:00") for a, b in shifts]
        return clndr_data({(d + 1) % 7 + 1: written(self.shifts) for d in self.weekdays},
                          {d.isoformat(): written(s) for d, s in self.other.items()})

    def walk(self, t: int, hours: int) -> int:
        """The moment so many working hours after (before) t."""
        while hours > 0:
            hours -= self.worked[t]
            t += 1
        while hours < 0:
            t -= 1
            hours += self.worked[t]
        return t

    def opens(self, t: int) -> int:
        while not self.worked[t]:
            t += 1
        return t

    def closes(self, t: int) -> int:
        while not self.worked[t - 1]:
            t -= 1
        return t

    def between(self, a: int, b: int) -> int:
        return sum(self.worked[a:b]) if b >= a else -sum(self.worked[b:a])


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
            a["begun"] = clock.opens(BEFORE + 24 * rng.randint(0, 8) + 7)
            a["done"] = max(a["begun"], min(now, clock.walk(a["begun"], lasts))) if lasts else a["begun"]
            a["left"] = 0
        elif chance < 0.65 and lasts:
            a["begun"], a["left"] = clock.opens(BEFORE + 24 * rng.randint(3, 12) + 7), rng.randint(1, lasts)
        items.append(a)
    options = {"override": under_way and rng.random() < 0.4, "from_actual": rng.random() < 0.4, "open_critical": rng.random() < 0.1,
               "must": BEFORE + 24 * rng.randint(40, 80) if rng.random() < 0.2 else None, "float": rng.choice(["FT_FF", "FT_FF", "FT_SF"])}
    return calendars, items, now, options


def solve(items, now, options):
    """{number: (early start, early finish, late start, late finish, total float, free float)} and the end of all."""
    n = range(len(items))
    links = [(b, i, kind, lag) for i in n for b, kind, lag in items[i]["links"]
             if not (options["override"] and items[i]["begun"] is not None and items[b]["done"] is None)]
    early, held = {i: (now, now) for i in n}, set()

    def rest(b, lag):  # what is left of a lag after an activity that has started
        return max(0, lag - max(0, items[b]["clock"].between(items[b]["begun"], now)))

    def reached(b, kind, lag):
        a, clock, by_finish = items[b], items[b]["clock"], kind in ("FS", "FF")
        if a["done"] is not None:
            t = clock.walk(a["done"] if by_finish else a["begun"], lag)
            return max(t, early[b][0]) if b in held else t
        if by_finish:
            return clock.walk(early[b][1], lag)
        if a["begun"] is not None and lag > 0:
            return clock.walk(now if options["from_actual"] else early[b][0], rest(b, lag))
        return clock.walk(early[b][0], lag)

    def starting(i, t):
        a, clock = items[i], items[i]["clock"]
        if a["left"]:
            t = clock.opens(t)
            return t, clock.walk(t, a["left"])
        t = t if a["kind"] != "start" and clock.worked[t - 1] else clock.opens(t)
        return t, t

    def ending(i, t):
        a, clock = items[i], items[i]["clock"]
        if a["left"]:
            t = clock.closes(t)
            return clock.walk(t, -a["left"]), t
        t = t if a["kind"] != "finish" and clock.worked[t] else clock.closes(t)
        return t, t

    def earliest(i):
        a, clock, (code, day) = items[i], items[i]["clock"], items[i]["held"]
        starts = [now] + [reached(b, k, lag) for b, j, k, lag in links if j == i and k in ("FS", "SS")]
        ends = [reached(b, k, lag) for b, j, k, lag in links if j == i and k in ("FF", "SF")]
        if a["done"] is not None:
            t = max(starts + ends)
            (held.add if t > now else held.discard)(i)
            return t, t
        if code == "CS_MANDFIN" or (code == "CS_MANDSTART" and a["begun"] is None):
            return (ending if code == "CS_MANDFIN" else starting)(i, day)
        if code in ("CS_MSO", "CS_MSOA") and a["begun"] is None:
            starts.append(day)
        if code in ("CS_MEO", "CS_MEOA"):
            ends.append(day)
        start, finish = starting(i, max(starts))
        met = lambda t: all(t >= x or not clock.between(t, x) for x in ends)
        while a["left"] and not met(finish):  # an hour later, until nothing is broken
            start, finish = starting(i, start + 1)
        latest = max(ends, default=0)
        if not a["left"] and latest > finish:
            finish = ending(i, latest)[1]
        if finish < latest:
            finish = clock.opens(latest)
        return (start, finish) if a["left"] else (finish, finish)

    while (again := {i: earliest(i) for i in n}) != early:
        early = again
    live = [i for i in n if items[i]["done"] is None]
    end = max([early[i][1] for i in live] or [a["done"] for a in items])

    def room(i, dates, otherwise):  # the latest finish that everything after it allows
        out, a = [], items[i]
        for b, j, kind, lag in links:
            if b != i:
                continue
            t = dates[j][0 if kind in ("FS", "SS") else 1]
            if kind in ("FS", "FF"):
                out.append(a["clock"].walk(t, -lag))
                continue
            if a["begun"] is not None and lag > 0:
                if options["from_actual"]:
                    continue
                lag = rest(i, lag)
            out.append(starting(i, a["clock"].walk(t, -lag))[1])
        return min(out) if out else otherwise

    for _ in range(len(items) + 1):
        for i in live:
            if items[i]["held"][0] == "CS_ALAP" and items[i]["begun"] is None:
                early[i] = max(early[i], ending(i, room(i, early, end)), key=lambda place: place[1])
    last, far = options["must"] if options["must"] is not None else end, HOURS - 24 * 30
    late = {i: (far, far) for i in n}

    def latest(i):
        a, (code, day) = items[i], items[i]["held"]
        t = room(i, late, early[i][1] if options["open_critical"] and a["done"] is None else last)
        if a["done"] is not None:
            return t, t
        if code == "CS_MANDFIN" or (code == "CS_MANDSTART" and a["begun"] is None):
            return (ending if code == "CS_MANDFIN" else starting)(i, day)
        if code in ("CS_MEO", "CS_MEOB"):
            t = min(t, day)
        if code in ("CS_MSO", "CS_MSOB") and a["begun"] is None:
            t = min(t, starting(i, day)[1])
        return ending(i, t)

    while (again := {i: latest(i) for i in n}) != late:
        late = again
    side = 1 if options["float"] == "FT_FF" else 0
    return {i: (*early[i], *late[i], items[i]["clock"].between(early[i][side], late[i][side]),
                max(0, items[i]["clock"].between(early[i][1], room(i, early, end)))) for i in live}, end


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
