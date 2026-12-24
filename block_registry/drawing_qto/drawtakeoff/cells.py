"""The words of a sheet in their places: runs of text joined to cells, the ruled lines round them, and which lines go on
from the line above.

A run is a dict with ``text``, its box ``x0 y0 x1 y1``, its ``size`` and its ``way``: "level", "up", "down", "over" (upside
down) or "slant". Words that run up the page are read in a frame of their own, turned so that they are level, so that a line
that runs up a sheet is never joined to one that runs across it.
"""

from __future__ import annotations

import bisect
import itertools
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

WAYS = ("level", "up", "down", "over", "slant")
#: Runs on one line are one text when they stand no further apart than this many points, or than one letter's height.
GAP = 8.0
#: A ruled line shorter than this, in points, bounds no cell.
LEAST_RULE = 8.0

#: "1. ALL LEVELS", "a) CLEAN", "- BLINDING". A letter and a point could be a name, "K. OSTLUND".
_NUMBERED = re.compile(r"(?:\(?\d{1,2}[.)](?!\d)|\(?[A-Z]\)|\d{1,2}\s*-\s|[\u2022\u25cf*]|-\s)\s*\S.*", re.IGNORECASE | re.DOTALL)
_NUMBER_ALONE = re.compile(r"\(?\d{1,2}[.)]|\(?[A-Z]\)|\d{1,2}\s*-|[\u2022\u25cf]", re.IGNORECASE)
_HEADING = re.compile(r"(?:[^\W\d_][\w&/\-]*\s+){0,4}NOTES?\s*[:.\-\s]*", re.IGNORECASE)


def turned(box: Sequence[float], way: str) -> tuple[float, float, float, float]:
    """A box of the sheet in the frame where text of that way is level."""
    x0, y0, x1, y1 = box
    return {"up": (-y1, x0, -y0, x1), "down": (y0, -x1, y1, -x0), "over": (-x1, -y1, -x0, -y0)}.get(way, (x0, y0, x1, y1))


class Rules:
    """The straight level and upright lines of a sheet, and the ruled box round a place."""

    def __init__(self, lines: Iterable[tuple[Sequence[float], Sequence[float]]] = ()) -> None:
        across, down = [], []
        for (xa, ya), (xb, yb) in lines:
            if abs(ya - yb) <= 0.5 and abs(xa - xb) >= LEAST_RULE:
                across.append(((ya + yb) / 2, min(xa, xb), max(xa, xb)))
            elif abs(xa - xb) <= 0.5 and abs(ya - yb) >= LEAST_RULE:
                down.append(((xa + xb) / 2, min(ya, yb), max(ya, yb)))
        self.across, self.down = _in_one(across), _in_one(down)
        self._at_y, self._at_x = [r[0] for r in self.across], [r[0] for r in self.down]

    def __bool__(self) -> bool:
        return bool(self.across or self.down)

    def turned(self, way: str) -> Rules:
        if way in ("level", "slant"):
            return self
        out = Rules()
        ends = [((x0, y), (x1, y)) for y, x0, x1 in self.across] + [((x, y0), (x, y1)) for x, y0, y1 in self.down]
        return Rules(((b[0], b[1]), (b[2], b[3])) for b in (turned((*p, *q), way) for p, q in ends)) if ends else out

    def between_rows(self, upper: float, lower: float, x0: float, x1: float) -> bool:
        """A level line runs between two rows of text, over the whole of the width."""
        first, some = bisect.bisect_right(self._at_y, upper), 1 + 0.15 * (x1 - x0)
        return any(r[1] <= x0 + some and r[2] >= x1 - some for r in itertools.takewhile(lambda r: r[0] < lower, self.across[first:]))

    def between_words(self, left: float, right: float, y: float) -> bool:
        """An upright line runs between two words of one line."""
        first = bisect.bisect_right(self._at_x, left)
        return any(r[1] <= y <= r[2] for r in itertools.takewhile(lambda r: r[0] < right, self.down[first:]))

    def box(self, x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float] | None:
        """The ruled box round a place, or None when a side of it is open. A word may stick out a little. An underline is no
        side: it is as long as the words on it."""
        cx, cy, some = (x0 + x1) / 2, (y0 + y1) / 2, 1 + 0.15 * (x1 - x0)
        wide = [r for r in self.across if r[1] <= x0 + some and r[2] >= x1 - some and not (abs(r[1] - x0) <= 1.5 and abs(r[2] - x1) <= 1.5)]
        tall = [r for r in self.down if r[1] <= cy <= r[2]]
        up, low = [r for r in wide if r[0] < cy][-6:], [r for r in wide if r[0] > cy][:6]
        # the smallest box whose sides run along the whole of each other: the stroke of a large letter is no side
        for top, bottom in sorted(itertools.product(up, low), key=lambda pair: pair[1][0] - pair[0][0]):
            sides = [r for r in tall if _along(r, top[0], bottom[0])]
            left, right = [r[0] for r in sides if r[0] < cx], [r[0] for r in sides if r[0] > cx]
            if left and right and all(_along(r, max(left), min(right)) for r in (top, bottom)):
                return max(left), top[0], min(right), bottom[0]
        return None


def _along(rule: tuple[float, float, float], start: float, end: float) -> bool:
    """A ruled line runs along nine tenths of a side."""
    return min(rule[2], end) - max(rule[1], start) >= 0.9 * (end - start) - 1


def _in_one(rules: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """Pieces of one straight line as one line."""
    out: list[tuple[float, float, float]] = []
    last: dict[int, int] = {}
    for at, start, end in sorted(set(rules), key=lambda r: (r[1], r[2])):
        near = [i for k in (round(at) - 1, round(at), round(at) + 1) if (i := last.get(k)) is not None and abs(out[i][0] - at) <= 0.4 and out[i][2] >= start - 1]
        if near:
            i = near[0]
            out[i] = (out[i][0], out[i][1], max(out[i][2], end))
        else:
            last[round(at)] = len(out)
            out.append((at, start, end))
    return sorted(out)


def cells_of(runs: Iterable[dict[str, Any]], level: float, gap: float, rules: Rules | None = None) -> list[dict[str, Any]]:
    """Runs of text joined where they stand on one line no further apart than ``gap`` and no ruled line stands between
    them; top to bottom. Each cell names the runs it was made of in ``runs``."""
    rows: list[list[dict[str, Any]]] = []
    for run in sorted(runs, key=lambda r: r["y0"]):
        if rows and abs(rows[-1][0]["y0"] - run["y0"]) <= level:
            rows[-1].append(run)
        else:
            rows.append([run])
    out = []
    for row in rows:
        row.sort(key=lambda r: r["x0"])
        parts = [row[0]]
        for run in [*row[1:], None]:
            if run is not None and run["x0"] - parts[-1]["x1"] <= min(gap, max(2.5, (gap / GAP) * max(run["size"], parts[-1]["size"]))) and not (
                    rules and rules.between_words((parts[-1]["x0"] + parts[-1]["x1"]) / 2, (run["x0"] + run["x1"]) / 2, (run["y0"] + run["y1"]) / 2)):
                parts.append(run)
                continue
            text = parts[0]["text"]
            for a, b in itertools.pairwise(parts):
                # two texts plotted one on the other are still two texts
                two = a.get("line") != b.get("line") and len(a["text"].strip()) > 1 and len(b["text"].strip()) > 1
                apart = (two or b["x0"] - a["x1"] >= 0.5) and not text[-1:].isspace() and not b["text"][:1].isspace()
                text += (" " if apart else "") + b["text"]
            out.append({"text": text.strip(), "x0": parts[0]["x0"], "x1": max(p["x1"] for p in parts), "y0": min(p["y0"] for p in parts),
                        "y1": max(p["y1"] for p in parts), "size": sum(p["size"] for p in parts) / len(parts),
                        "runs": [p.get("id") for p in parts]})
            parts = [run]
    return [c for c in out if c["text"]]


def frame(runs: Iterable[dict[str, Any]], way: str) -> list[dict[str, Any]]:
    """The runs of one way, with their boxes in the frame where they are level."""
    out = []
    for run in runs:
        if run["way"] == way:
            x0, y0, x1, y1 = turned((run["x0"], run["y0"], run["x1"], run["y1"]), way)
            out.append({**run, "x0": x0, "y0": y0, "x1": x1, "y1": y1})
    return out


def one_each(runs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Slanting text: every run is a cell of its own, for its box tells little of where it stands."""
    return [{**{k: r[k] for k in ("x0", "y0", "x1", "y1", "size")}, "text": r["text"].strip(), "runs": [r["id"]]} for r in runs]


# ---------- which line goes on from which ----------
def is_numbered(text: str) -> bool:
    return bool(_NUMBERED.fullmatch(text)) and bool(re.search(r"[^\W\d_]{2}", text))


def is_heading(text: str) -> bool:
    return bool(_HEADING.fullmatch(text))


def follows(cells: list[dict[str, Any]], rules: Rules) -> list[int | None]:
    """For each cell the one it goes on from: the line right above it, in letters of its size, where it begins at the same
    place, or is the hanging text of a numbered line. ``cells`` are top to bottom."""
    beside = [False] * len(cells)  # a number stands alone before it: "1." and then the note
    for i, c in enumerate(cells):
        if _NUMBER_ALONE.fullmatch(c["text"]):
            near = [(d["x0"] - c["x1"], j) for j, d in enumerate(cells) if j != i and abs(d["y1"] - c["y1"]) <= 0.5 * c["size"] + 1
                    and 0 <= d["x0"] - c["x1"] <= 6 * c["size"]]
            if near:
                beside[min(near)[1]] = True
    numbered = [b or is_numbered(c["text"]) for b, c in zip(beside, cells)]
    out: list[int | None] = []
    for i, c in enumerate(cells):
        best: tuple[float, float, int] | None = None
        if not beside[i] or True:
            for j in range(i - 1, -1, -1):
                d = cells[j]
                drop = c["y0"] - d["y0"]
                size = max(c["size"], d["size"], 0.1)
                if drop > 60:
                    break
                if not 0.5 * size < drop <= 2.0 * size or not 0.8 <= (c["size"] or 1) / (d["size"] or 1) <= 1.25:
                    continue
                dx = c["x0"] - d["x0"]
                if not (abs(dx) <= 0.6 * size or (numbered[j] and 0 < dx <= 5 * size) or (numbered[i] and -5 * size <= dx < 0)):
                    continue
                if rules.between_rows((d["y0"] + d["y1"]) / 2, (c["y0"] + c["y1"]) / 2, c["x0"], min(c["x1"], d["x1"])):
                    continue
                if best is None or (drop, abs(dx)) < best[:2]:
                    best = (drop, abs(dx), j)
        out.append(best[2] if best else None)
    for i, c in enumerate(cells):
        c["numbered"] = numbered[i]
    return out


def under_headings(cells: list[dict[str, Any]], goes_on: list[int | None], rules: Rules, ends: Callable[[int], bool]) -> set[int]:
    """The cells that stand under a heading such as GENERAL NOTES, the heading with them, as long as the lines go on under it
    or the next numbered one begins. A ruled line ends them, and so does a cell that ``ends`` knows for something else."""
    out: set[int] = set()
    for h, head in enumerate(cells):
        if not is_heading(head["text"]):
            continue
        out.add(h)
        size = head["size"] or 1.0
        left, right = head["x0"] - 4 * size, head["x1"] + 12 * size
        low = head["y1"]
        for i in range(len(cells)):
            c = cells[i]
            if i == h or c["y0"] <= head["y0"] + 0.5 * size or c["x0"] < left or c["x0"] > right:
                continue
            before = goes_on[i]
            again = c["numbered"] or _NUMBER_ALONE.fullmatch(c["text"]) is not None
            reach = 6.0 if again else 3.0
            if ends(i):
                break
            if rules.between_rows((head["y0"] + head["y1"]) / 2 + size, (c["y0"] + c["y1"]) / 2, c["x0"], c["x1"]) and not again:
                break
            if (before is not None and before in out) or c["y0"] - low <= reach * max(size, c["size"]):
                out.add(i)
                low = max(low, c["y1"])
            elif c["y0"] - low > 6.0 * max(size, c["size"]):
                break
    return out


def joined(cells: list[dict[str, Any]], goes_on: list[int | None]) -> list[str]:
    """The lines of each paragraph as one text. A word cut at the end of a line ("IP-", "054") is one word again."""
    texts: dict[int, str] = {}
    root: dict[int, int] = {}
    for i, c in enumerate(cells):
        before = None if c["numbered"] or _NUMBER_ALONE.fullmatch(c["text"]) else goes_on[i]  # a numbered line is a new note
        top = root[before] if before is not None and before in root else i
        root[i] = top
        if top == i:
            texts[i] = c["text"]
        else:
            cut = re.search(r"\w-$", texts[top]) and re.match(r"\w", c["text"])
            texts[top] += ("" if cut else " ") + c["text"]
    return list(texts.values())
