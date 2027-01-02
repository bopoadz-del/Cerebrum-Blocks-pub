#!/usr/bin/env python3
"""Each item of the Store holds its own certificate.

A certificate says what testing (the item was run) and grading (its code and
answers were judged) found, and up to which build level the item may be used. It
stands with the item: ``certificate.json`` in a block's, kit's, pack's or kernel
part's folder, ``<name>.certificate.json`` beside a container's file. A block's is
under the block's signature.

It is tied to the code: ``content_hash`` is taken over every file the item needs,
so a change to any of them ends the certificate.

    write RECORDS.json   put each record of a lane's report with its item
    check                every certificate is whole, in place and still holds, and
                         every block in block_registry holds one
    drop-ended           take away the ones whose code has changed

No item is named here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.block_package import PackageError, package_files

SCHEMA = "store_certificate.v1"
VERDICTS = ("pass", "pass_with_limits", "fail", "not_run")
LEVELS = ("prototype", "pilot")
#: What a certificate is, in every one of them, for whoever meets it in a product.
ABOUT = ("An internal check of this Store, run and judged by an AI grading lane. It is not a certification by "
         "an outside body, and it does not cover what 'not_covered' and 'limits' name.")
#: Two real inputs and the four kinds of bad input: missing, wrong type, out of range, empty.
FEWEST_TESTS = 6
#: The list of every block's class: it changes whenever any block is added, so it is no part of one block's code.
REGISTRY = "app/blocks/__init__.py"
CHECKS = ("does_its_job", "refuses_bad_input", "is_real", "runs_outside_the_store", "of_its_kind")
KEYS = {"schema", "about", "id", "kind", "verdict", "level", "testing", "grading", "limits", "reason", "files", "packages",
        "needs_account", "content_hash", "tested_by", "graded_by", "graded_at"}
#: kind -> where an item of that name may stand; a folder, or a container's one file.
PLACES = {
    "block": ("block_registry/{id}",),
    "kit": ("block_store/kits/{id}",),
    "kernel": ("block_store/kits/universal_kernel/*/{id}",),
    "pack": ("domain_packs/{id}", "block_store/packs/{id}"),
    "container": ("app/containers/{id}", "app/containers/{id}.py"),
    "store_container": ("block_store/containers/{id}.py",),
}


def content_hash(root: Path, files: list[str]) -> str:
    """One line for each file, by path: the path, a tab, the sha256 of its bytes
    with LF line ends. The hash of those lines."""
    lines = []
    for name in sorted(set(files)):
        body = (root / name).read_bytes().replace(b"\r\n", b"\n")
        lines.append(f"{name}\t{hashlib.sha256(body).hexdigest()}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def place(root: Path, kind: str, name: str) -> Path | None:
    """The certificate file of an item, or None when the Store holds no such item."""
    for pattern in PLACES.get(kind, ()):
        for found in sorted(root.glob(pattern.format(id=name))):
            return found / "certificate.json" if found.is_dir() else found.with_name(f"{name}.certificate.json")
    return None


def shape_faults(record: Any) -> list[str]:
    """Why a record is no certificate, each in a line; empty when it is one."""
    if not isinstance(record, dict):
        return ["is not a JSON object"]
    faults = [f"has no {key!r}" for key in sorted(KEYS - set(record))]
    faults += [f"has {key!r}, which a certificate does not hold" for key in sorted(set(record) - KEYS)]
    if faults:
        return faults
    testing, grading, verdict = record["testing"], record["grading"], record["verdict"]
    if record["schema"] != SCHEMA:
        faults.append(f"is not schema {SCHEMA}")
    if record["about"] != ABOUT:
        faults.append("does not say what a certificate is, in the Store's own words")
    if verdict not in VERDICTS:
        faults.append(f"has verdict {verdict!r}, not one of {', '.join(VERDICTS)}")
    counts = [testing.get(k) for k in ("ran", "passed")] if isinstance(testing, dict) else []
    if len(counts) != 2 or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts):
        faults.append("says no count of tests ran and passed in 'testing'")
        counts = [0, 0]
    if not (isinstance(testing, dict) and isinstance(testing.get("not_covered"), list)):
        faults.append("does not say in 'testing' what was not covered (an empty list when all of it was)")
    if not isinstance(grading, dict) or set(grading) != set(CHECKS) or not set(grading.values()) <= {"pass", "fail", "not_run"}:
        faults.append(f"does not grade each of {', '.join(CHECKS)} pass, fail or not_run")
        grading = {}
    if not (isinstance(record["files"], list) and record["files"] and all(isinstance(f, str) for f in record["files"])):
        faults.append("lists no files")
    elif REGISTRY in record["files"]:
        faults.append(f"lists {REGISTRY}, which changes with every other block")
    elif record["kind"] == "block" and f"block_registry/{record['id']}/block.py" not in record["files"]:
        faults.append("does not list the block's own block.py")
    passed = verdict in ("pass", "pass_with_limits")
    if passed and (counts[0] < FEWEST_TESTS or counts[0] != counts[1]):
        faults.append(f"passes with fewer than {FEWEST_TESTS} tests run, or with one that did not pass")
    if passed and record["level"] not in LEVELS:
        faults.append(f"passes for level {record['level']!r}, not one of {', '.join(LEVELS)}")
    if not passed and record["level"] is not None:
        faults.append("names a level and does not pass")
    if verdict == "pass" and isinstance(testing, dict) and testing.get("not_covered"):
        faults.append("passes in full and names something that was not covered: it passes with limits, or not yet")
    if verdict == "pass" and set(grading.values()) != {"pass"}:
        faults.append("passes with a check that did not")
    if verdict == "pass_with_limits" and (not record["limits"] or "fail" in grading.values()):
        faults.append("passes with limits and names none, or with a failed check")
    if verdict in ("fail", "not_run") and not str(record["reason"] or "").strip():
        faults.append(f"is {verdict} and gives no reason")
    return faults


def certificate_faults(root: Path) -> list[str]:
    """Every certificate in the Store that is not whole, not its item's, or ended."""
    faults: list[str] = []
    for path in _all(root):
        where = path.relative_to(root).as_posix()
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            faults.append(f"{where}: cannot be read ({exc})")
            continue
        wrong = shape_faults(record)
        if not wrong and place(root, record["kind"], record["id"]) != path:
            wrong = [f"is the certificate of the {record['kind']} {record['id']!r}, and does not stand with it"]
        faults += [f"{where}: {fault}" for fault in wrong or _ended(root, record)]
    faults += [f"{folder.relative_to(root).as_posix()}: holds no certificate" for folder in _uncertified(root)]
    return faults


def _uncertified(root: Path) -> list[Path]:
    """Every block of block_registry without a certificate: a block the Store offers is certified, or it is a fault."""
    return sorted(folder for folder in (root / "block_registry").glob("*")
                  if folder.is_dir() and not folder.name.startswith((".", "__")) and not (folder / "certificate.json").is_file())


def _all(root: Path) -> list[Path]:
    found = {path for patterns in PLACES.values() for pattern in patterns
             for item in root.glob(pattern.format(id="*"))
             for path in ([item / "certificate.json"] if item.is_dir() else [item.with_name(f"{item.stem}.certificate.json")])
             if path.is_file()}
    return sorted(found)


def _ended(root: Path, record: dict) -> list[str]:
    if record["kind"] == "block":
        folder = root / "block_registry" / record["id"]
        card = folder / "block.json"
        try:
            carried = package_files(folder, json.loads(card.read_text(encoding="utf-8"))) if card.is_file() else []
        except PackageError as exc:
            return [str(exc)]
        unlisted = {f"block_registry/{record['id']}/{name}" for name in carried} - set(record["files"])
        if unlisted:
            return [f"does not list {len(unlisted)} files of the block's package, {min(unlisted)} first"]
    gone = [name for name in record["files"] if not (root / name).is_file()]
    if gone:
        return [f"has ended: {', '.join(sorted(gone))} is no longer in the Store"]
    if content_hash(root, record["files"]) != record["content_hash"]:
        return ["has ended: its code changed after it was given (grade it again, or run drop-ended)"]
    return []


def write(root: Path, records: list[dict]) -> list[str]:
    """Put each record with its item. All of them are good, or none is written."""
    faults, ready = [], []
    for record in [{**r, "about": ABOUT} if isinstance(r, dict) else r for r in records]:
        name = record.get("id") if isinstance(record, dict) else None
        wrong = shape_faults(record)
        target = None if wrong else place(root, record["kind"], record["id"])
        if not wrong and target is None:
            wrong = [f"the Store holds no {record['kind']} of that name"]
        faults += [f"{name}: {fault}" for fault in wrong or _ended(root, record)]
        ready.append((target, record))
    if not faults:
        for target, record in ready:
            target.write_text(json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return faults


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask = parser.add_subparsers(dest="ask", required=True)
    ask.add_parser("check")
    ask.add_parser("drop-ended")
    ask.add_parser("write").add_argument("records", type=Path)
    args = parser.parse_args(argv)
    if args.ask == "write":
        faults = write(ROOT, json.loads(args.records.read_text(encoding="utf-8")))
    elif args.ask == "check":
        faults = certificate_faults(ROOT)
    else:
        faults = []
        for path in _all(ROOT):
            if _ended(ROOT, json.loads(path.read_text(encoding="utf-8"))):
                path.unlink()
                print(f"taken away: {path.relative_to(ROOT).as_posix()}")
    print("\n".join(faults) if faults else f"{len(_all(ROOT))} certificates in the Store")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
