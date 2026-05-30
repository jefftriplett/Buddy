#!/usr/bin/env python3
"""Watch Codex session logs and notify Buddy when a turn completes."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
NOTIFY = ROOT / "tools" / "buddy_notify.py"
DEFAULT_SESSIONS = Path.home() / ".codex" / "sessions"
DEFAULT_STATE = Path.home() / ".local" / "state" / "buddy" / "codex-watch.json"


def load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"files": {}, "turn_cwd": {}, "file_cwd": {}, "seen": []}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True))
    tmp.replace(path)


def session_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(root.glob("**/*.jsonl"))


def parse_line(line: str) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def remember_context(state: dict[str, Any], path: Path, payload: dict[str, Any]) -> None:
    turn_id = payload.get("turn_id")
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return
    state.setdefault("file_cwd", {})[str(path)] = cwd
    if isinstance(turn_id, str) and turn_id:
        state.setdefault("turn_cwd", {})[turn_id] = cwd


def seed_recent_context(path: Path, state: dict[str, Any], max_bytes: int = 1024 * 1024) -> None:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            start = max(0, size - max_bytes)
            handle.seek(start)
            if start:
                handle.readline()
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return

    for line in lines:
        record = parse_line(line)
        if not record or record.get("type") != "turn_context":
            continue
        payload = record.get("payload")
        if isinstance(payload, dict):
            remember_context(state, path, payload)


def mark_existing_files_at_eof(root: Path, state: dict[str, Any]) -> None:
    files = state.setdefault("files", {})
    for path in session_files(root):
        seed_recent_context(path, state)
        try:
            stat = path.stat()
        except OSError:
            continue
        files[str(path)] = {"offset": stat.st_size, "inode": stat.st_ino}


def trim_state(state: dict[str, Any]) -> None:
    seen = state.setdefault("seen", [])
    if len(seen) > 500:
        del seen[:-500]

    turn_cwd = state.setdefault("turn_cwd", {})
    if len(turn_cwd) > 500:
        for key in list(turn_cwd)[:-500]:
            turn_cwd.pop(key, None)


def notify_done(cwd: str, debug: bool) -> None:
    command = (
        sys.executable,
        str(NOTIFY),
        "done",
        "--agent",
        "codex",
        "--cwd",
        cwd,
        "--source",
        "codex-watch",
        "--app",
        "Codex",
        "--quiet",
    )
    if debug:
        print(f"buddy-codex-watch: notify {' '.join(command)}", flush=True)
    try:
        subprocess.run(
            command,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"buddy-codex-watch: notify failed: {exc}", flush=True)


def process_record(path: Path, record: dict[str, Any], state: dict[str, Any], debug: bool) -> bool:
    kind = record.get("type")
    payload = record.get("payload")
    if kind == "turn_context" and isinstance(payload, dict):
        remember_context(state, path, payload)
        return False

    if kind != "event_msg" or not isinstance(payload, dict):
        return False

    if payload.get("type") != "task_complete":
        return False

    turn_id = payload.get("turn_id")
    seen = state.setdefault("seen", [])
    if isinstance(turn_id, str) and turn_id in seen:
        return False

    cwd = ""
    if isinstance(turn_id, str):
        cwd = state.setdefault("turn_cwd", {}).get(turn_id, "")
    cwd = cwd or state.setdefault("file_cwd", {}).get(str(path), "")
    if not cwd:
        cwd = str(Path.home())

    notify_done(cwd, debug)
    if isinstance(turn_id, str):
        seen.append(turn_id)
    return True


def process_file(path: Path, state: dict[str, Any], debug: bool) -> int:
    files = state.setdefault("files", {})
    key = str(path)
    try:
        stat = path.stat()
    except OSError:
        return 0

    file_state = files.get(key)
    if file_state:
        offset = int(file_state.get("offset", 0))
        if file_state.get("inode") != stat.st_ino or stat.st_size < offset:
            offset = 0
    else:
        offset = 0
        seed_recent_context(path, state)

    completed = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            handle.seek(offset)
            for line in handle:
                record = parse_line(line)
                if record and process_record(path, record, state, debug):
                    completed += 1
            files[key] = {"offset": handle.tell(), "inode": stat.st_ino}
    except OSError as exc:
        if debug:
            print(f"buddy-codex-watch: could not read {path}: {exc}", flush=True)

    return completed


def process_once(root: Path, state: dict[str, Any], debug: bool) -> int:
    completed = 0
    for path in session_files(root):
        completed += process_file(path, state, debug)
    trim_state(state)
    return completed


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions-root", type=Path, default=DEFAULT_SESSIONS)
    parser.add_argument("--state-file", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--poll", type=float, default=1.0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--reset", action="store_true", help="Mark existing session logs as already seen.")
    parser.add_argument("--test-notify", action="store_true", help="Send a test ping for the current directory and exit.")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args(argv)

    if args.test_notify:
        subprocess.run(
            (sys.executable, str(NOTIFY), "ping", "--agent", "codex", "--cwd", os.getcwd()),
            check=False,
        )
        return 0

    state = load_state(args.state_file)
    if args.reset or not args.state_file.exists():
        mark_existing_files_at_eof(args.sessions_root.expanduser(), state)
        save_state(args.state_file.expanduser(), state)
        if args.reset:
            return 0
    else:
        for path in session_files(args.sessions_root.expanduser()):
            seed_recent_context(path, state)

    while True:
        process_once(args.sessions_root.expanduser(), state, args.debug)
        save_state(args.state_file.expanduser(), state)
        if args.once:
            return 0
        time.sleep(args.poll)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
