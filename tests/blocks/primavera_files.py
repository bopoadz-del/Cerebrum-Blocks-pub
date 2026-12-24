"""Small schedule files the primavera tests write for themselves, in the public forms of Primavera's exports."""

from __future__ import annotations

from datetime import date

SERIAL = date(1899, 12, 30)


def day_number(day: str) -> int:
    return (date.fromisoformat(day) - SERIAL).days


def clndr_data(week: dict[int, list[tuple[str, str]]], exceptions: dict[str, list[tuple[str, str]]] | None = None) -> str:
    """A calendar as P6 writes it. ``week`` is keyed Sunday=1 .. Saturday=7; line ends are the 0x7F pairs of a real file."""
    shifts = lambda day: "".join(f"\x7f\x7f      (0||{n}(s|{s}|f|{f})())" for n, (s, f) in enumerate(day))
    days = "".join(f"\x7f\x7f    (0||{d}()({shifts(week.get(d, []))}))" for d in range(1, 8))
    off = "".join(f"\x7f\x7f    (0||{n}(d|{day_number(d)})({shifts(s)}))" for n, (d, s) in enumerate((exceptions or {}).items()))
    return (f"(0||CalendarData()(\x7f\x7f  (0||DaysOfWeek()({days}))\x7f\x7f  (0||VIEW(ShowTotal|N)())"
            f"\x7f\x7f  (0||Exceptions()({off}))))")


def table(name: str, fields: list[str], rows: list[list]) -> list[str]:
    return [f"%T\t{name}", "\t".join(["%F", *fields]), *("\t".join(["%R", *map(str, r)]) for r in rows)]


TEN = [("07:00", "12:00"), ("13:00", "18:00")]
EIGHT = [("08:00", "12:00"), ("13:00", "17:00")]
TASK = ["task_id", "proj_id", "wbs_id", "clndr_id", "task_code", "task_name", "task_type", "status_code",
        "target_drtn_hr_cnt", "remain_drtn_hr_cnt", "total_float_hr_cnt", "act_start_date", "act_end_date",
        "early_start_date", "early_end_date"]
LINK = ["task_pred_id", "task_id", "pred_task_id", "pred_type", "lag_hr_cnt"]


def yard_xer(dig_hours: int = 50, extra: list[str] | None = None, tasks: list[list] | None = None,
             data_date: str = "2026-03-01 07:00") -> str:
    """Five activities on a Sunday to Thursday week of ten-hour days, Tuesday 10 March off and Friday 13 March worked.

    By hand, in days of ten hours: set out 0-2, dig 2-7, blinding a day after it 8-8.5, survey from a day after dig
    starts 3-6. 8.5 days, 2.5 days of float on the survey. The dates and floats it holds are those.
    """
    def task(i, code, name, kind, hours, start, finish, slack=0):
        start, finish = start if " " in start else f"{start} 07:00", finish if " " in finish else f"{finish} 18:00"
        return [i, 7, 70, 1, code, name, kind, "TK_NotStart", hours, hours, slack, "", "", start, finish]

    rows = tasks if tasks is not None else [
        task(1, "A1000", "Set out", "TT_Task", 20, "2026-03-01", "2026-03-02"),
        task(2, "A1010", "Dig", "TT_Task", dig_hours, "2026-03-03", "2026-03-09"),
        task(3, "A1020", "Blinding", "TT_Task", 5, "2026-03-12", "2026-03-12 12:00"),
        task(4, "A1030", "Survey", "TT_Rsrc", 30, "2026-03-04", "2026-03-08", 25),
        task(5, "M9000", "Ready", "TT_FinMile", 0, "2026-03-12 12:00", "2026-03-12 12:00"),
        task(6, "L0001", "Supervision", "TT_LOE", 85, "2026-03-01", "2026-03-12"),
    ]
    lines = ["ERMHDR\t20.12\t2026-03-08\tProject\tplanner\tPlanner\tdb\tProject Management\tSAR"]
    lines += table("PROJECT", ["proj_id", "proj_short_name", "clndr_id", "last_recalc_date", "plan_start_date"],
                   [[7, "YARD", 1, data_date, "2026-03-01 07:00"]])
    lines += table("CALENDAR", ["clndr_id", "clndr_name", "day_hr_cnt", "clndr_data"], [
        [1, "Site", 10, clndr_data({d: TEN for d in (1, 2, 3, 4, 5)}, {"2026-03-10": [], "2026-03-13": TEN})]])
    lines += table("PROJWBS", ["wbs_id", "proj_id", "wbs_short_name", "wbs_name"], [[70, 7, "GRD", "Ground"]])
    lines += table("RSRC", ["rsrc_id", "rsrc_name", "rsrc_type"], [
        [1, "Labourer", "RT_Labor"], [2, "Surveyor", "RT_Labor"], [3, "Stone", "RT_Mat"]])
    lines += table("TASK", TASK, rows)
    lines += table("TASKPRED", LINK, [
        [1, 2, 1, "PR_FS", 0], [2, 3, 2, "PR_FS", 10], [3, 4, 2, "PR_SS", 10], [4, 5, 3, "PR_FS", 0], [5, 5, 4, "PR_FS", 0],
        [6, 6, 1, "PR_SS", 0]])
    lines += table("TASKRSRC", ["task_id", "rsrc_id", "target_qty", "target_cost"], [
        [2, 1, 250, "1000.01"], [4, 2, 90, "300"], [3, 3, 999, "55.5"]])
    return "\r\n".join([*lines, *(extra or []), "%E", ""])


def two_projects_xer() -> str:
    """Two projects in one export, with the same activity codes: one takes 5 days of 8 hours, the other 3."""
    row = lambda i, p, code, hours: [i, p, "", 1, code, f"Work {code}", "TT_Task", "TK_NotStart", hours, hours, 0, "", "",
                                     "2026-05-04 08:00", "2026-05-08 17:00"]
    return "\n".join([
        "ERMHDR\t19.12\t2026-05-01\tProject\tp\tP\tdb\tProject Management\tEUR",
        *table("PROJECT", ["proj_id", "proj_short_name", "clndr_id", "last_recalc_date", "plan_start_date"],
               [[1, "NORTH", 1, "2026-05-04 08:00", "2026-05-04 08:00"], [2, "SOUTH", 1, "2026-05-04 08:00", "2026-05-11 08:00"]]),
        *table("CALENDAR", ["clndr_id", "clndr_name", "day_hr_cnt"], [[1, "Office", 8]]),
        *table("TASK", TASK, [row(1, 1, "A", 24), row(2, 1, "B", 16), row(3, 2, "A", 16), row(4, 2, "B", 8)]),
        *table("TASKPRED", LINK, [[1, 2, 1, "PR_FS", 0], [2, 4, 3, "PR_FS", 0], [3, 3, 2, "PR_FS", 0]]), "%E"])


def depot_xml(namespace: str = "http://xmlns.oracle.com/Primavera/P6/V20.12/API/BusinessObjects", lag: int = 8) -> bytes:
    """Four activities on a Monday to Friday week of eight-hour days, Thursday 4 June off.

    By hand: B1 0-5, B2 a day after it 6-8, B3 two days after B1 starts 2-5, B4 finishing a day after B3 5-6. 8 days,
    2 days of float on B3 and B4.
    """
    work = lambda *times: "".join(f"<WorkTime><Start>{s}</Start><Finish>{f}</Finish></WorkTime>" for s, f in times)
    names = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
    week = "".join(
        f"<StandardWorkHours><DayOfWeek>{n}</DayOfWeek>"
        + (work(("08:00:00", "11:59:00"), ("13:00:00", "16:59:00")) if n not in ("Sunday", "Saturday") else '<WorkTime xsi:nil="true"/>')
        + "</StandardWorkHours>" for n in names)
    activity = lambda i, code, hours, start, finish: (
        f"<Activity><CalendarObjectId>9</CalendarObjectId><FinishDate>{finish}T17:00:00</FinishDate><Id>{code}</Id>"
        f"<Name>Work {code}</Name><ObjectId>{i}</ObjectId><PlannedDuration>{hours}</PlannedDuration>"
        f'<StartDate>{start}T08:00:00</StartDate><ActualStartDate xsi:nil="true"/><Status>Not Started</Status>'
        f"<Type>Task Dependent</Type></Activity>")
    link = lambda before, after, kind, hours: (
        f"<Relationship><Lag>{hours}</Lag><PredecessorActivityObjectId>{before}</PredecessorActivityObjectId>"
        f"<SuccessorActivityObjectId>{after}</SuccessorActivityObjectId><Type>{kind}</Type></Relationship>")
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><APIBusinessObjects xmlns="{namespace}" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<Calendar><HoursPerDay>8</HoursPerDay><Name>Office</Name><ObjectId>9</ObjectId><StandardWorkWeek>{week}</StandardWorkWeek>"
        '<HolidayOrExceptions><HolidayOrException><Date>2026-06-04T00:00:00</Date><WorkTime xsi:nil="true"/></HolidayOrException>'
        "</HolidayOrExceptions></Calendar>"
        "<Resource><Id>FIT</Id><Name>Fitter</Name><ObjectId>5</ObjectId><ResourceType>Labor</ResourceType></Resource>"
        "<Project><ActivityDefaultCalendarObjectId>9</ActivityDefaultCalendarObjectId><DataDate>2026-06-01T08:00:00</DataDate>"
        "<Id>DEPOT</Id><Name>Depot</Name><ObjectId>3</ObjectId><PlannedStartDate>2026-06-01T08:00:00</PlannedStartDate>"
        + activity(11, "B1", 40, "2026-06-01", "2026-06-08") + activity(12, "B2", 16, "2026-06-10", "2026-06-11")
        + activity(13, "B3", 24, "2026-06-03", "2026-06-08") + activity(14, "B4", 8, "2026-06-09", "2026-06-09")
        + link(11, 12, "Finish to Start", lag) + link(11, 13, "Start to Start", 16) + link(13, 14, "Finish to Finish", 8)
        + "<ResourceAssignment><ActivityObjectId>11</ActivityObjectId><PlannedUnits>80</PlannedUnits>"
          "<ResourceObjectId>5</ResourceObjectId></ResourceAssignment>"
        + "</Project></APIBusinessObjects>").encode("utf-8")
