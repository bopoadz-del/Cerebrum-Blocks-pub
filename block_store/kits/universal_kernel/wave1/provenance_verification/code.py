"""Neutral provenance verification: file digests and manifest root hashes.

The manifest names every file of the kit's folder and what was left out of it (``ignored``). It shows that the files are the
ones it was made from. It is not signed: whoever can change the files and the manifest together can make a new one, so the
product keeps ``root_hash`` apart and gives it to ``verify_kit``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Set


class ProvenanceMismatch(Exception):
    """Raised when a kit's provenance manifest does not match on-disk files."""


DEFAULT_IGNORE_NAMES = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    "node_modules",
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _root_hash(files: Dict[str, str], ignored: Optional[Iterable[str]] = None) -> str:
    """Deterministic root hash over the files with their digests, and over what was left out."""
    canonical = "".join(f"{rel}:{digest}\n" for rel, digest in sorted(files.items()))
    if ignored is not None:
        canonical += "ignored:" + json.dumps(sorted(ignored)) + "\n"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _collect_files(
    root: Path,
    output_name: str,
    ignore_names: Iterable[str],
) -> Dict[str, str]:
    """Every file under ``root``. Names are ignored inside the kit only: where the kit itself lies says nothing about it."""
    ignore = set(ignore_names)
    files: Dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if rel.as_posix() == output_name or any(part in ignore for part in rel.parts):
            continue
        if path.is_symlink() and not path.resolve().is_relative_to(root):
            raise ProvenanceMismatch(f"{rel.as_posix()} leads out of the kit's folder")
        if path.is_file():
            files[rel.as_posix()] = _sha256_file(path)
    return files


def _none_in(root: Path) -> ProvenanceMismatch:
    return ProvenanceMismatch(f"there is no file in {root.name} to vouch for")


def build_provenance(
    root_dir: str | Path,
    output_name: str = "provenance.json",
    ignore_names: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Write a provenance manifest for ``root_dir`` and return it."""
    root = Path(root_dir).resolve()
    ignored = sorted(DEFAULT_IGNORE_NAMES if ignore_names is None else ignore_names)
    files = _collect_files(root, output_name, ignored)
    if not files:
        raise _none_in(root)
    manifest: Dict[str, Any] = {
        "schema": "universal_kernel.provenance.v1",
        "algorithm": "sha256",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "root_hash": _root_hash(files, ignored),
        "files": files,
        "ignored": ignored,
    }
    out_path = root / output_name
    out_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def verify_kit(manifest_path: str | Path, root_hash: Optional[str] = None) -> bool:
    """Verify that the kit's folder holds the files of its manifest, unchanged, and no other.

    ``root_hash`` is the manifest's, kept by the product apart from the kit; a manifest made anew has another one. What the
    manifest lists as ``ignored`` is not looked at.
    """
    manifest_path = Path(manifest_path).resolve()
    if not manifest_path.is_file():
        raise ProvenanceMismatch(f"manifest not found: {manifest_path}")
    root = manifest_path.parent
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files: Dict[str, str] = dict(manifest.get("files") or {})
        ignored = [str(name) for name in manifest.get("ignored", DEFAULT_IGNORE_NAMES)]
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProvenanceMismatch(f"the manifest cannot be read: {exc}") from exc
    expected_root = manifest.get("root_hash")
    if not expected_root:
        raise ProvenanceMismatch("manifest missing root_hash")
    if root_hash is not None and expected_root != root_hash:
        raise ProvenanceMismatch("root hash mismatch: the manifest is not the one the product keeps the hash of")
    if manifest.get("algorithm", "sha256") != "sha256":
        raise ProvenanceMismatch(f"the manifest's algorithm is {manifest['algorithm']!r}, not sha256")
    if not files:
        raise _none_in(root)

    # Only what lies in the folder is read: a name that leads out of it is no file of the kit.
    there = _collect_files(root, manifest_path.name, ignored)
    not_listed = sorted(there.keys() - files.keys())
    if not_listed:
        raise ProvenanceMismatch(f"{len(not_listed)} files are not in the manifest: {', '.join(not_listed[:5])}")
    for rel_path, expected_digest in files.items():
        actual_digest = there.get(rel_path)
        if actual_digest is None:
            raise ProvenanceMismatch(f"missing file: {rel_path}")
        if actual_digest != expected_digest:
            raise ProvenanceMismatch(
                f"digest mismatch for {rel_path}: expected {expected_digest}, got {actual_digest}"
            )

    actual_root = _root_hash(files, ignored if "ignored" in manifest else None)
    if actual_root != expected_root:
        raise ProvenanceMismatch(
            f"root hash mismatch: expected {expected_root}, got {actual_root}"
        )

    return True


def sha256_of_file(path: str | Path) -> str:
    """Convenience helper for computing the sha256 digest of a single file."""
    return _sha256_file(Path(path))
