"""Clash and clearance check of boxes, by the IFC class of each element."""

from .clash import DEFAULT_RULES, TAKES, ask, detect, gap, intersection
from .classes import kinds_of

__all__ = ["DEFAULT_RULES", "TAKES", "ask", "detect", "gap", "intersection", "kinds_of"]
