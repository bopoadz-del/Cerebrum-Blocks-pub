"""What a specification asks for and what it rules out. Python alone for a text; a PDF needs pymupdf."""

from .grades import lookup_grade, lookup_standard
from .spec import SAME, TAKES, analyse, answer, gather, no_text, read_pdf, read_spec, wrong_input

__all__ = ["SAME", "TAKES", "analyse", "answer", "gather", "lookup_grade", "lookup_standard", "no_text", "read_pdf", "read_spec", "wrong_input"]
