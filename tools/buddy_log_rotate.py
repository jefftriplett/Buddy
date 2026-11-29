#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Truncate oversized Buddy log files, keeping only the most recent content."""

from __future__ import annotations

import argparse
from pathlib import Path

STATE_DIR = Path.home() / ".local" / "state" / "buddy"
MAX_BYTES = 512 * 1024   # rotate at 512 KB
KEEP_BYTES = 64 * 1024   # keep last 64 KB after rotation
SUFFIXES = (".log", ".err")


def rotate_file(path: Path, max_bytes: int, keep_bytes: int, dry_run: bool) -> None:
    try:
        size = path.stat().st_size
    except OSError:
        return

    if size <= max_bytes:
        return

    try:
        with path.open("rb") as handle:
            handle.seek(max(0, size - keep_bytes))
            tail = handle.read()
    except OSError as exc:
        print(f"buddy-log-rotate: could not read {path}: {exc}")
        return

    print(f"buddy-log-rotate: {path.name} {size // 1024}KB → {len(tail) // 1024}KB")
    if dry_run:
        return

    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_bytes(tail)
        tmp.replace(path)
    except OSError as exc:
        print(f"buddy-log-rotate: could not write {path}: {exc}")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=STATE_DIR)
    parser.add_argument("--max-kb", type=int, default=MAX_BYTES // 1024)
    parser.add_argument("--keep-kb", type=int, default=KEEP_BYTES // 1024)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    state_dir = args.state_dir.expanduser()
    max_bytes = args.max_kb * 1024
    keep_bytes = args.keep_kb * 1024

    if not state_dir.exists():
        return 0

    for suffix in SUFFIXES:
        for path in sorted(state_dir.glob(f"*{suffix}")):
            rotate_file(path, max_bytes, keep_bytes, args.dry_run)

    return 0


if __name__ == "__main__":
    raise SystemExit(main(__import__("sys").argv[1:]))
