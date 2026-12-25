#!/usr/bin/env python3
"""Writes a pack's level from what the Store's own check did with its image.

    python scripts/pack_level_from_ci.py <pack id> --run <id of a workflow run>

A pack that carries a Dockerfile runs its release gate while its image is built. Whoever tries a pack where there is
no Docker cannot say that it starts; the shelf check can, for it builds the image of every pack that changed. This
reads one run of it: a job that ended well and whose log shows the build of this pack's Dockerfile, on a commit where
the pack is file for file the one the certificate is tied to. With that the level is ``pilot`` and the certificate
names the run; without it the level is ``prototype`` and the certificate says that no check built the image.

The run is read with ``gh api``. No pack, workflow or job is named here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import certificates  # noqa: E402

PACKS = "block_store/packs"
BUILT, NOT_BUILT = "pilot", "prototype"
#: What this script writes in 'not_covered' and after the tester's name; it takes its own words away before it writes.
NO_IMAGE = "The image: "
RUN = "; the image was built, with the release gate inside the build, by the Store's check in run "


def gh(path: str) -> str:
    """What GitHub answers for a path of this repository's API."""
    return subprocess.run(["gh", "api", f"repos/{{owner}}/{{repo}}/{path}"], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def hash_at(root: Path, commit: str, files: list[str]) -> str | None:
    """The content hash of these files as they stand in a commit; None when one is not in it."""
    lines = []
    for name in sorted(set(files)):
        shown = subprocess.run(["git", "-C", str(root), "show", f"{commit}:{name}"], capture_output=True, check=False)
        if shown.returncode:
            return None
        body = shown.stdout.replace(b"\r\n", b"\n")
        lines.append(f"{name}\t{hashlib.sha256(body).hexdigest()}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def built_in(run: str, dockerfile: str, fetch: Callable[[str], str]) -> tuple[str, str] | None:
    """The commit of a run and the job in it that built this Dockerfile and ended well; None when there is none."""
    commit = json.loads(fetch(f"actions/runs/{run}"))["head_sha"]
    for job in json.loads(fetch(f"actions/runs/{run}/jobs?per_page=100"))["jobs"]:
        if job.get("conclusion") == "success" and f"docker build -f {dockerfile} " in fetch(f"actions/jobs/{job['id']}/logs"):
            return commit, str(job["id"])
    return None


def level(root: Path, pack: str, run: str, fetch: Callable[[str], str] = gh) -> tuple[dict, str]:
    """The pack's certificate with the level the run gives it, and why, in a line."""
    folder = root / PACKS / pack
    record = json.loads((folder / "certificate.json").read_text(encoding="utf-8"))
    dockerfile = f"{PACKS}/{pack}/{json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))['dockerfile']}"
    found = built_in(run, dockerfile, fetch)
    if found is None:
        why = f"run {run} has no job that built {dockerfile} and ended well"
    elif hash_at(root, found[0], record["files"]) != record["content_hash"]:
        found, why = None, f"run {run} built the pack as it was in {found[0][:7]}, which is not the pack the certificate is tied to"
    else:
        why = f"run {run}, job {found[1]}, built {dockerfile} on {found[0][:7]}"
    testing = dict(record["testing"])
    testing["not_covered"] = [line for line in testing["not_covered"] if not line.startswith(NO_IMAGE)]
    who = {key: record[key].split(RUN)[0] for key in ("tested_by", "graded_by")}
    if found is None:
        testing["not_covered"].append(f"{NO_IMAGE}no check of the Store has built it from this pack, so its release gate has not run in it.")
    else:
        who["tested_by"] += f"{RUN}{run} on commit {found[0]}"
    return {**record, **who, "testing": testing, "level": BUILT if found else NOT_BUILT}, why


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack")
    parser.add_argument("--run", required=True)
    args = parser.parse_args(argv)
    record, why = level(ROOT, args.pack, args.run)
    faults = certificates.write(ROOT, [record])
    print("\n".join(faults) if faults else f"{args.pack}: {record['level']} ({why})")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
