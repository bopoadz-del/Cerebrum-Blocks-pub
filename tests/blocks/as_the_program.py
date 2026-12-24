"""A path as the product's own code gives it: a ``pathlib.Path``. In text it is what a request can send, and it is refused."""

from pathlib import Path

PLACES = ("file_path", "path", "folder_path", "output_path", "old_version", "new_version", "baseline", "update", "schedule_file", "baseline_file", "ifc_file", "folder")


def by_the_program(given):
    if not isinstance(given, dict):
        return given
    return {k: Path(v) if k in PLACES and isinstance(v, str) and v.strip() else v for k, v in given.items()}
