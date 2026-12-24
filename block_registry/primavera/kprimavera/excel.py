"""Writing a schedule to Excel: a simple sheet with bars, and a cost-loaded workbook whose totals are live formulas."""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_DOWN, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import (
    Activity,
    CPMOutput,
    Refused,
    ResourceHistogram,
    WorkCalendar,
    days_through,
    exact,
    first_day,
    plain,
)
from .network import period_bounds
from .week import needs_working_week

_HEAD_FONT, _HEAD_FILL = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="122B49")
_CRITICAL, _NORMAL = PatternFill("solid", fgColor="EF4444"), PatternFill("solid", fgColor="60A5FA")
_TITLE, _BOLD, _GIVEN = Font(bold=True, size=14), Font(bold=True), Font(color="0000FF")
#: The most columns a sheet of Excel holds.
_COLUMNS = 16384
#: What a cell cannot hold.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _put(sheet, row: int, column: int, value: Any, font: Font | None = None, form: str = "") -> None:
    """A value as itself. Text stays text: an activity named "=1+1" is a name, not a formula."""
    cell = sheet.cell(row=row, column=column)
    if isinstance(value, str):
        cell.value = _CONTROL.sub(" ", value)[:32767]
        cell.data_type = "s"
    else:
        cell.value = float(value) if isinstance(value, (Fraction, Decimal)) else value
    if font is not None:
        cell.font = font
    if form:
        cell.number_format = form


def _formula(sheet, row: int, column: int, text: str, font: Font | None = None, form: str = "") -> None:
    cell = sheet.cell(row=row, column=column, value=text)
    if font is not None:
        cell.font = font
    if form:
        cell.number_format = form


def _header(sheet, row: int, titles: list[str]) -> None:
    for column, title in enumerate(titles, start=1):
        _put(sheet, row, column, title, _HEAD_FONT)
        sheet.cell(row=row, column=column).fill = _HEAD_FILL
        sheet.cell(row=row, column=column).alignment = Alignment(horizontal="center")


def save(book: Workbook, path: Any, overwrite: Any = None) -> str:
    """Save under a path that ends in .xlsx, in a folder that exists. A file that stands there stays, unless the program
    says ``overwrite``."""
    if overwrite is not None and not isinstance(overwrite, bool):
        raise Refused(f"overwrite is true or false, not {overwrite!r}")
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise Refused(f"output_path is {path!r}; give the path of the .xlsx file to write")
    where = Path(path)
    if where.suffix.lower() != ".xlsx":
        raise Refused(f"output_path {str(path)!r} does not end in .xlsx")
    if not where.parent.is_dir():
        raise Refused(f"there is no folder {str(where.parent)!r}")
    try:
        if not overwrite:
            where.open("xb").close()  # takes the name, and fails when another has it
        book.save(where)
    except FileExistsError:
        raise Refused(f"there is a file at {str(path)!r} already, and it was left as it is: give another path, or overwrite=True beside the input") from None
    except OSError as exc:
        raise Refused(f"{str(path)!r} cannot be written: {exc.strerror or exc}") from None
    return str(where)


# ---------- simple ----------
def write_schedule_excel(output: CPMOutput, path: str, histogram: ResourceHistogram | None = None,
                         calendar: WorkCalendar | None = None, warning: str = "", overwrite: Any = None) -> str:
    """A 'Schedule' sheet (the activities and a bar for each over the working days) and, with a histogram, a
    'Manpower' sheet. The finish shown is the last day worked."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Schedule"
    total = days_through(max((r.early_finish_day for r in output.results), default=0))
    grid = 9 + total <= _COLUMNS
    _header(sheet, 1, ["ID", "Name", "Duration", "Early Start", "Early Finish", "Total Float", "Critical", ""]
            + ([f"D{d}" for d in range(total)] if grid else []))
    for i, r in enumerate(output.results, start=2):
        for column, value in enumerate((r.id, r.name, plain(r.duration), r.early_start, r.last_worked_day,
                                        plain(r.total_float), "YES" if r.is_critical else ""), start=1):
            _put(sheet, i, column, value, form="yyyy-mm-dd" if isinstance(value, date) else "")
        if grid:
            for day in range(first_day(r.early_start_day), days_through(r.early_finish_day)):
                sheet.cell(row=i, column=9 + day).fill = _CRITICAL if r.is_critical else _NORMAL
    said = [warning] if warning else []
    said += [] if grid else [f"No bars: {total} working days are more columns than a sheet holds."]
    if not any(r.early_start for r in output.results):
        said.append("No dates: they need a project start and " + needs_working_week("dates").split(" need ", 1)[1])
    for n, line in enumerate(said):
        _put(sheet, len(output.results) + 3 + n, 1, line)
    if histogram is not None:
        people = book.create_sheet("Manpower")
        _header(people, 1, ["Period", "People on the busiest day", "Man-days"])
        for row, p in enumerate(histogram.periods, start=2):
            for column, value in enumerate((p.label, p.peak_persons, p.man_days), start=1):
                _put(people, row, column, value)
    return save(book, path, overwrite)


# ---------- cost loaded ----------
def _share(amount: Decimal, spans: dict[int, Any], step: Decimal) -> dict[int, Decimal]:
    """An amount shared by the days in each period, to the smallest coin; the last share takes what rounding leaves,
    so the shares always add up to the amount."""
    total, given, done, out = sum(spans.values()), Decimal(0), Fraction(0), {}
    for k, span in spans.items():
        done += Fraction(span)
        exactly = Fraction(amount) * done / Fraction(total)
        upto = amount if done == total else (Decimal(exactly.numerator) / Decimal(exactly.denominator)).quantize(step, ROUND_DOWN)
        out[k] = upto - given
        given = upto
    return out


def _over_periods(start: Any, end: Any, bounds: list[tuple[int, int]]) -> dict[int, Any]:
    """The working days of an activity in each period; a milestone falls whole in the period of its day."""
    if end == start:
        start = min(first_day(start), bounds[-1][1] - 1)
        end = start + 1
    length = bounds[0][1] - bounds[0][0]  # every period but the last is as long as the first
    return {k: min(end, bounds[k][1]) - max(start, bounds[k][0])
            for k in range(first_day(start) // length, days_through(Fraction(end) / length))}


def cost_loaded(activities: list[Activity], output: CPMOutput, costs: dict[str, Decimal | None], people: dict[str, Any],
                currency: str = "", calendar: WorkCalendar | None = None,
                start: date | None = None, title: str = "", hours_per_day: Any = None, warning: str = "",
                site: tuple[dict[int, Any], dict[int, Any]] | None = None) -> tuple[Workbook, dict[str, Any]]:
    """The workbook, and its totals. ``people`` is the headcount of each activity; ``costs`` its amount in ``currency``.
    ``warning`` stands under the title of the first sheet and of the summary. ``site``: the people and the man-days of each
    working day, when they are known day by day; else a headcount is the same on every day of its activity.

    Sheets: L2 Schedule, Cost Loading (cost and man-days by period with the S-curve), Manpower Histogram, Milestones,
    Summary. A period is one of the project's own weeks, or one working day when no week is declared.
    """
    priced = {i: c for i, c in costs.items() if c is not None}
    if priced and not currency:
        raise Refused("the costs have no currency: give currency, such as the three letters of its code")
    if not priced and not any(people.values()):
        raise Refused("a cost-loaded workbook needs a cost, or people, on at least one activity")
    total_days = days_through(max((r.early_finish_day for r in output.results), default=0))
    if total_days == 0:
        raise Refused("every activity lasts zero days: there is nothing to spread over time")
    bounds = period_bounds("week", total_days, calendar) if calendar else [(d, d + 1) for d in range(total_days)]
    unit = "Week" if calendar else "Working day"
    dates = calendar.working_dates(start, total_days) if calendar and start else []
    by_id, dated = {r.id: r for r in output.results}, bool(dates)
    money = "#,##0." + "0" * max(2, *(-c.as_tuple().exponent for c in priced.values())) if priced else "#,##0.00"
    book = Workbook()

    # the schedule
    s = book.active
    s.title = "L2 Schedule"
    _put(s, 1, 1, f"L2 SCHEDULE {title}".strip(), _TITLE)
    if warning:
        _put(s, 2, 1, warning, _BOLD)
    head = ["ID", "WBS", "Activity", "Dur", "Preds", "ES", "EF", "LS", "LF", "Float", "Critical"]
    head += (["Start", "Finish"] if dated else []) + ([f"Cost ({currency})"] if priced else [])
    _header(s, 3, head)
    for row, a in enumerate(activities, start=4):
        r = by_id[a.id]
        values = [a.id, a.wbs_code, a.name, plain(a.duration), _links(a), *(plain(x) for x in (
            r.early_start_day, r.early_finish_day, r.late_start_day, r.late_finish_day, r.total_float)),
            "YES" if r.is_critical else ""]
        values += [r.early_start, r.last_worked_day] if dated else []
        for column, value in enumerate(values, start=1):
            _put(s, row, column, value, form="yyyy-mm-dd" if isinstance(value, date) else "")
        if priced and costs.get(a.id) is not None:
            _put(s, row, len(head), costs[a.id], _GIVEN, money)
    last, cost_column = 3 + len(activities), get_column_letter(len(head))
    if priced:
        _put(s, last + 1, 3, "TOTAL", _BOLD)
        _formula(s, last + 1, len(head), f"=SUM({cost_column}4:{cost_column}{last})", _BOLD, money)
    _put(s, last + 3, 3, "Project duration (working days)", _BOLD)
    _put(s, last + 3, 4, plain(output.project_duration), _BOLD)

    # cost and man-days over time
    step = Decimal(1).scaleb(-max(2, *(-c.as_tuple().exponent for c in priced.values()))) if priced else Decimal("0.01")
    spans = {a.id: _over_periods(by_id[a.id].early_start_day, by_id[a.id].early_finish_day, bounds) for a in activities}
    period_cost = [Decimal(0)] * len(bounds)
    for i, amount in priced.items():
        for k, part in _share(amount, spans[i], step).items():
            period_cost[k] += part
    man_days = [Fraction(0)] * len(bounds)
    if site is not None:
        on_site = [exact(site[0].get(day, 0)) for day in range(total_days)]
        for day, worked in site[1].items():
            man_days[next(k for k, (_a, b) in enumerate(bounds) if day < b or b == total_days)] += worked
    else:
        on_site = _on_site(activities, by_id, people, total_days)
        for a in activities:
            if people.get(a.id) and a.duration:
                for k, span in spans[a.id].items():
                    man_days[k] += exact(people[a.id]) * span
    c = book.create_sheet("Cost Loading")
    _put(c, 1, 1, "S-CURVE: man-days" + (f" and cost ({currency})" if priced else "") + " over time", _TITLE)
    if not calendar:
        _put(c, 2, 1, needs_working_week("Weekly periods"))
    columns = [unit, "Working days", "From", "Man-days", "Cumulative man-days"]
    columns += [f"Cost ({currency})", f"Cumulative cost ({currency})", "% of cost"] if priced else []
    _header(c, 3, columns)
    first, end = 4, 3 + len(bounds)
    for k, (a, b) in enumerate(bounds):
        row = first + k
        _put(c, row, 1, k + 1)
        _put(c, row, 2, f"{a + 1}-{b}" if b - a > 1 else str(b))
        _put(c, row, 3, dates[a] if dated else "", form="yyyy-mm-dd" if dated else "")
        _put(c, row, 4, man_days[k], _GIVEN, "#,##0.00")
        _formula(c, row, 5, f"=D{row}" if row == first else f"=E{row - 1}+D{row}", form="#,##0.00")
        if priced:
            _put(c, row, 6, period_cost[k], _GIVEN, money)
            _formula(c, row, 7, f"=F{row}" if row == first else f"=G{row - 1}+F{row}", form=money)
            _formula(c, row, 8, f"=IF($G${end}=0,0,G{row}/$G${end})", form="0.0%")
    _put(c, end + 1, 2, "TOTAL", _BOLD)
    _formula(c, end + 1, 4, f"=SUM(D{first}:D{end})", _BOLD, "#,##0.00")
    if priced:
        _formula(c, end + 1, 6, f"=SUM(F{first}:F{end})", _BOLD, money)
        _put(c, end + 2, 2, "Difference from the schedule's total", _BOLD)
        _formula(c, end + 2, 6, f"=ROUND(F{end + 1}-'L2 Schedule'!{cost_column}{last + 1},6)", _BOLD, money)
    curve = LineChart()
    curve.title = f"S-curve (cumulative {'cost' if priced else 'man-days'})"
    curve.x_axis.title, curve.y_axis.title = unit, currency if priced else "Man-days"
    curve.add_data(Reference(c, min_col=7 if priced else 5, min_row=3, max_row=end), titles_from_data=True)
    curve.set_categories(Reference(c, min_col=1, min_row=first, max_row=end))
    c.add_chart(curve, "J3")

    # people
    m = book.create_sheet("Manpower Histogram")
    _put(m, 1, 1, "MANPOWER HISTOGRAM", _TITLE)
    _header(m, 3, ["ID", "Activity", "Dur", "People", "Man-days"] + (["Man-hours"] if hours_per_day else []))
    for row, a in enumerate(activities, start=4):
        for column, value in enumerate((a.id, a.name, plain(a.duration)), start=1):
            _put(m, row, column, value)
        if people.get(a.id) is not None:
            _put(m, row, 4, exact(people[a.id]), _GIVEN, "0.##")
            _formula(m, row, 5, f"=C{row}*D{row}", form="#,##0.00")
            if hours_per_day:
                _formula(m, row, 6, f"=E{row}*{float(exact(hours_per_day))!r}", form="#,##0.00")
    _put(m, last + 1, 2, "TOTAL", _BOLD)
    for column in ("E", "F") if hours_per_day else ("E",):
        _formula(m, last + 1, 5 if column == "E" else 6, f"=SUM({column}4:{column}{last})", _BOLD, "#,##0.00")
    top = last + 5
    _put(m, top - 2, 1, f"People on the busiest day of each {unit.lower()}", _BOLD)
    _header(m, top - 1, [unit, "Working days", "People"])
    for k, (a, b) in enumerate(bounds):
        _put(m, top + k, 1, k + 1)
        _put(m, top + k, 2, f"{a + 1}-{b}" if b - a > 1 else str(b))
        _put(m, top + k, 3, max(on_site[a:b]), _GIVEN, "0.##")
    bottom = top + len(bounds) - 1
    _put(m, bottom + 2, 1, "Peak", _BOLD)
    _formula(m, bottom + 2, 3, f"=MAX(C{top}:C{bottom})", _BOLD, "0.##")
    bars = BarChart()
    bars.type, bars.title = "col", f"People on the busiest day of each {unit.lower()}"
    bars.add_data(Reference(m, min_col=3, min_row=top - 1, max_row=bottom), titles_from_data=True)
    bars.set_categories(Reference(m, min_col=1, min_row=top, max_row=bottom))
    m.add_chart(bars, "H3")

    # milestones: the ones in the schedule, the end of each WBS group, the end of all
    k = book.create_sheet("Milestones")
    _put(k, 1, 1, "MILESTONES", _TITLE)
    _header(k, 3, ["Milestone", "WBS", "After working day"] + (["Date"] if dated else []) + ["Critical"])
    marks = [(a.name or a.id, a.wbs_code, by_id[a.id]) for a in activities if a.duration == 0]
    groups: dict[str, Any] = {}
    for a in activities:
        if a.wbs_code and (a.wbs_code not in groups or by_id[a.id].early_finish_day > groups[a.wbs_code].early_finish_day):
            groups[a.wbs_code] = by_id[a.id]
    marks += [(f"{group} complete", group, r) for group, r in groups.items()]
    marks.sort(key=lambda mark: mark[2].early_finish_day)
    marks.append(("PROJECT COMPLETE", "", max(output.results, key=lambda r: r.early_finish_day)))
    for row, (name, group, r) in enumerate(marks, start=4):
        values = [name, group, plain(r.early_finish_day), *([r.last_worked_day] if dated else []), "YES" if r.is_critical else ""]
        for column, value in enumerate(values, start=1):
            _put(k, row, column, value, form="yyyy-mm-dd" if isinstance(value, date) else "")

    # summary
    u = book.create_sheet("Summary")
    _put(u, 1, 1, f"SCHEDULE SUMMARY {title}".strip(), _TITLE)
    if warning:
        _put(u, 2, 1, warning, _BOLD)
    lines = [("Project duration (working days)", f"='L2 Schedule'!D{last + 3}", ""),
             ("Total man-days", f"='Manpower Histogram'!E{last + 1}", "#,##0.00"),
             ("People on the busiest day", f"='Manpower Histogram'!C{bottom + 2}", "0.##"),
             ("Critical activities", f"=COUNTIF('L2 Schedule'!K4:K{last},\"YES\")", "")]
    if priced:
        lines.append((f"Total cost ({currency})", f"='L2 Schedule'!{cost_column}{last + 1}", money))
    for row, (label, formula, form) in enumerate(lines, start=3):
        _put(u, row, 2, label)
        _formula(u, row, 3, formula, form=form)
    totals = {
        "project_duration": plain(output.project_duration), "periods": len(bounds), "period": unit.lower(),
        "total_man_days": plain(sum(man_days, Fraction(0))), "people_on_busiest_day": plain(max(on_site)),
        "total_cost": str(sum(priced.values(), Decimal(0))) if priced else None, "currency": currency if priced else None,
        "cost_by_period": [str(p) for p in period_cost] if priced else None,
    }
    return book, totals


def _on_site(activities: list[Activity], by_id: dict[str, Any], people: dict[str, Any], total: int) -> list[Any]:
    """People on site on each working day."""
    days = [Fraction(0)] * total
    for a in activities:
        heads, r = people.get(a.id), by_id[a.id]
        if heads and a.duration:
            for day in range(first_day(r.early_start_day), days_through(r.early_finish_day)):
                days[day] += exact(heads)
    return days


def _links(a: Activity) -> str:
    """The links of an activity as a planner writes them: A, B SS+2."""
    out = []
    for link in a.predecessors:
        text = link.predecessor_id + (f" {link.type.value}" if link.type.value != "FS" else "")
        out.append(text + (f"{'+' if link.lag > 0 else ''}{plain(link.lag)}" if link.lag else ""))
    return ", ".join(out)
