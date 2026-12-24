#!/usr/bin/env python3
"""Smoke check of one real file, by the block that reads its kind.

Usage:
    python3 tests/test_single_file.py <path>

  .pdf .docx .xlsx              → pdf
  .xer .xml                     → primavera_parser
  .dxf                          → drawing_qto
  .ifc                          → bim_extractor
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

# Match the test environment so cb_dev_key loads (consistent with conftest).
os.environ.setdefault("ENV", "test")
os.environ.setdefault("CEREBRUM_VIRGIN", "false")

READER = {".pdf": "pdf", ".docx": "pdf", ".xlsx": "pdf", ".xer": "primavera_parser", ".xml": "primavera_parser",
          ".dxf": "drawing_qto", ".ifc": "bim_extractor"}


def main(path_str: str) -> int:
    path = Path(path_str).expanduser().resolve()
    if not path.exists():
        print(f"ERROR: file not found: {path}")
        return 1
    block = READER.get(path.suffix.lower())
    print(f"\n{'=' * 60}\nFile: {path}\n{'=' * 60}\n  size: {path.stat().st_size:,} bytes  block: {block}")
    if block is None:
        print(f"  no block here reads {path.suffix} without an account")
        return 2

    from app.blocks import get_block

    said = asyncio.run(get_block(block)().process({}, {"file_path": str(path)}))
    print(f"  status: {said.get('status')}  {said.get('error') or ''}")
    for name, value in said.items():
        if name not in ("status", "error"):
            print(f"  {name}: {json.dumps(value, default=str, ensure_ascii=False)[:160]}")
    return 0 if said.get("status") in ("success", "ok") else 3


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    sys.exit(main(sys.argv[1]))
