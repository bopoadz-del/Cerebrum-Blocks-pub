"""The facts of a construction text, each with its sentence. Needs nothing but Python."""

from .document import KINDS, TAKES, analyse, ask, detect_kind
from .facts import MEANING, read_facts
from .units import base_unit, unit_of

__all__ = ["KINDS", "MEANING", "TAKES", "analyse", "ask", "base_unit", "detect_kind", "read_facts", "unit_of"]
