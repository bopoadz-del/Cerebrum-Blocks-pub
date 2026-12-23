"""Lengths and areas of outlines made of straight lines, arcs, ellipse arcs and curves.

An area is worked by Green's theorem edge by edge, so an arc counts as an arc and not as its chord. A spline has no
such closed form and is traced with short lines. Points are taken from an origin near the outline: a site drawing's
coordinates run to millions, and their products would drown the area.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import shapely
from shapely.geometry import Polygon

Point = tuple[float, float]
#: How finely an arc is traced where only its trace is needed (what lies in what, where a shape stands).
_STEPS_PER_TURN = 256


@dataclass(frozen=True)
class Edge:
    """One edge from its first point to its last: its length, half the integral of x dy - y dx along it, its trace."""

    points: tuple[Point, ...]
    length: float
    sweep: float
    exact: bool = True

    @property
    def start(self) -> Point:
        return self.points[0]

    @property
    def end(self) -> Point:
        return self.points[-1]

    def turned(self) -> Edge:
        return Edge(self.points[::-1], self.length, -self.sweep, self.exact)


def line(a: Point, b: Point) -> Edge:
    return Edge((a, b), math.dist(a, b), (a[0] * b[1] - b[0] * a[1]) / 2.0)


def conic(centre: Point, major: Point, minor: Point, start: float, end: float) -> Edge:
    """The ellipse arc centre + major cos t + minor sin t for t from start to end, in radians."""
    def at(t: float) -> Point:
        return (centre[0] + major[0] * math.cos(t) + minor[0] * math.sin(t),
                centre[1] + major[1] * math.cos(t) + minor[1] * math.sin(t))

    turn = end - start
    steps = max(4, math.ceil(abs(turn) / (2 * math.pi) * _STEPS_PER_TURN))
    points = [at(start + turn * i / steps) for i in range(steps + 1)]
    if math.isclose(abs(turn), 2 * math.pi, rel_tol=1e-12):
        points[-1] = points[0]
    first, last = points[0], points[-1]
    cross = major[0] * minor[1] - major[1] * minor[0]
    sweep = (centre[0] * (last[1] - first[1]) - centre[1] * (last[0] - first[0]) + cross * turn) / 2.0
    a, b = math.hypot(*major), math.hypot(*minor)
    if math.isclose(a, b, rel_tol=1e-12):
        length = a * abs(turn)
    else:
        def speed(t: float) -> float:
            return math.hypot(-major[0] * math.sin(t) + minor[0] * math.cos(t),
                              -major[1] * math.sin(t) + minor[1] * math.cos(t))
        n = 2 * max(64, steps * 4)  # Simpson's rule
        h = turn / n
        total = speed(start) + speed(end) + sum((4 if i % 2 else 2) * speed(start + i * h) for i in range(1, n))
        length = abs(h) * total / 3.0
    return Edge(tuple(points), length, sweep)


def bulged(a: Point, b: Point, bulge: float) -> Edge:
    """A polyline's edge: straight, or an arc of four times the angle whose tangent is the bulge."""
    chord = math.dist(a, b)
    if abs(bulge) < 1e-12 or chord == 0:
        return line(a, b)
    angle = 4.0 * math.atan(bulge)
    # the centre is on the chord's middle line, to the left for a small arc that turns left
    offset = (1.0 - bulge * bulge) / (4.0 * bulge)
    centre = ((a[0] + b[0]) / 2.0 - offset * (b[1] - a[1]), (a[1] + b[1]) / 2.0 + offset * (b[0] - a[0]))
    from_centre = (a[0] - centre[0], a[1] - centre[1])
    arc = conic(centre, from_centre, (-from_centre[1], from_centre[0]), 0.0, angle)
    return Edge((a, *arc.points[1:-1], b), arc.length, arc.sweep)


def cubic(p0: Point, p1: Point, p2: Point, p3: Point) -> Edge:
    """A Bezier curve: its area term is exact, its length is measured on its trace."""
    def cross(a: Point, b: Point) -> float:
        return a[0] * b[1] - a[1] * b[0]

    sweep = (6 * cross(p0, p1) + 3 * cross(p0, p2) + cross(p0, p3) + 3 * cross(p1, p2) + 3 * cross(p1, p3)
             + 6 * cross(p2, p3)) / 20.0
    points = []
    for i in range(65):
        t = i / 64
        u = 1 - t
        w = (u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t)
        points.append(tuple(sum(k * p[axis] for k, p in zip(w, (p0, p1, p2, p3))) for axis in (0, 1)))
    points[0], points[-1] = p0, p3
    return Edge(tuple(points), sum(math.dist(a, b) for a, b in itertools.pairwise(points)), sweep, exact=False)


def trace(points: Sequence[Point]) -> Edge:
    """A curve that is known by points on it."""
    parts = [line(a, b) for a, b in itertools.pairwise(points)]
    return Edge(tuple(points), sum(p.length for p in parts), sum(p.sweep for p in parts), exact=False)


def near(a: Point, b: Point, within: float) -> bool:
    return abs(a[0] - b[0]) <= within and abs(a[1] - b[1]) <= within


def chained(edges: Iterable[Edge], within: float) -> list[Edge] | None:
    """The edges put end to end into one closed outline, each turned where it has to be; None when they do not close."""
    left = list(edges)
    if not left:
        return None
    for first in (left[0], left[0].turned()):
        rest, out = left[1:], [first]
        while rest:
            here = out[-1].end
            for i, edge in enumerate(rest):
                if near(edge.start, here, within):
                    out.append(edge)
                elif near(edge.end, here, within):
                    out.append(edge.turned())
                else:
                    continue
                del rest[i]
                break
            else:
                break
        if not rest and near(out[-1].end, out[0].start, within):
            return out
    return None


class Ring:
    """One closed outline."""

    def __init__(self, edges: Sequence[Edge]) -> None:
        self.edges = list(edges)
        self.length = sum(e.length for e in self.edges)
        self.area = abs(sum(e.sweep for e in self.edges))
        self.exact = all(e.exact for e in self.edges)
        points = [p for e in self.edges for p in e.points[:-1]]
        self.points = [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]

    @property
    def flat(self) -> bool:
        """It closes on itself but holds nothing: a line drawn there and back."""
        return len(self.points) < 3 or self.area <= 1e-12 * max(self.length, 1e-300) ** 2 and not self.crosses

    @property
    def crosses(self) -> bool:
        """Its line runs through itself, so its parts cancel out and one area for it would be wrong. An outline that only
        touches itself, as one cut open to reach a hole does, has a true area."""
        if len(self.points) < 4:
            return False
        shape = Polygon(self.points)
        if shape.is_valid:
            return False
        signed = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(self.points, self.points[1:] + self.points[:1]))) / 2
        true = shapely.make_valid(shape).area
        return abs(true - signed) > 1e-6 * max(true, signed)

    def polygon(self) -> Polygon:
        shape = Polygon(self.points)
        return shape if shape.is_valid else shapely.make_valid(shape)


def filled(rings: Sequence[Ring], holes: str = "every") -> tuple[float, int]:
    """``(area, holes)`` of an area filled between outlines, by which lies in which and not by the flags a program wrote:
    an outline inside another cuts a hole, one inside that is filled again. ``holes``: "every", "first" (nothing is
    filled inside a hole) or "none" (what lies inside is filled over)."""
    order = sorted(rings, key=lambda r: r.area, reverse=True)
    shapes = [r.polygon() for r in order]
    depth: list[int | None] = []
    total, cut = 0.0, 0
    for i, ring in enumerate(order):
        level: int | None = 0
        for j in range(i):
            if depth[j] is None or not shapes[j].intersects(shapes[i]):
                continue
            shared = shapes[j].intersection(shapes[i]).area
            if shared > 0.999 * max(order[j].area, ring.area):
                level = None  # the same outline given twice
                break
            if shared > 0.5 * ring.area:
                level += 1
        depth.append(level)
        if level is None or (holes == "first" and level > 1) or (holes == "none" and level > 0):
            continue
        total += -ring.area if level % 2 else ring.area
        cut += level % 2
    return total, cut
