"""The facts of a specification, each with its sentence. Python alone for a text; a PDF needs pymupdf."""

from .facts import MEANING, read_facts
from .grades import lookup_grade, lookup_standard
from .spec import PLACES, SAME, TAKES, analyse, answer, gather, no_text, read_pdf, read_spec, wrong_input

__all__ = ["MEANING", "PLACES", "SAME", "TAKES", "analyse", "answer", "gather", "lookup_grade", "lookup_standard", "no_text", "read_facts", "read_pdf", "read_spec", "wrong_input"]
