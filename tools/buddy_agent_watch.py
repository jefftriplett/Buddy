#!/usr/bin/env python3
"""Watch Claude and Pi session logs and notify Buddy when turns complete."""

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
DEFAULT_STATE = Path.home() / ".local" / "state" / "buddy" / "agent-watch.json"
WATCHES = (
    ("claude", Path.home() / ".claude" / "projects"),
    ("pi", Path.home() / ".pi" / "agent" / "sessions"),
)


def load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"files": {}, "file_cwd": {}, "file_branch": {}, "seen": []}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True))
    tmp.replace(path)


def log_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(root.glob("**/*.jsonl"))


def parse_line(line: str) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def remember_context(agent: str, path: Path, state: dict[str, Any], record: dict[str, Any]) -> None:
    key = f"{agent}:{path}"
    cwd = record.get("cwd")
    branch = record.get("gitBranch")

    if agent == "pi" and record.get("type") == "session":
        cwd = record.get("cwd")

    if isinstance(cwd, str) and cwd:
        state.setdefault("file_cwd", {})[key] = cwd
    if isinstance(branch, str) and branch:
        state.setdefault("file_branch", {})[key] = branch


def seed_recent_context(agent: str, path: Path, state: dict[str, Any], max_bytes: int = 1024 * 1024) -> None:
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
        if record:
            remember_context(agent, path, state, record)


def mark_existing_files_at_eof(state: dict[str, Any]) -> None:
    files = state.setdefault("files", {})
    for agent, root in WATCHES:
        for path in log_files(root):
            seed_recent_context(agent, path, state)
            try:
                stat = path.stat()
            except OSError:
                continue
            files[f"{agent}:{path}"] = {"offset": stat.st_size, "inode": stat.st_ino}


def notify_done(agent: str, cwd: str, branch: str, debug: bool) -> None:
    command = [
        sys.executable,
        str(NOTIFY),
        "done",
        "--agent",
        agent,
        "--cwd",
        cwd,
        "--source",
        "agent-watch",
        "--quiet",
    ]
    if branch:
        command.extend(("--branch", branch))

    if debug:
        print(f"buddy-agent-watch: notify {' '.join(command)}", flush=True)

    try:
        subprocess.run(
            command,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"buddy-agent-watch: notify failed: {exc}", flush=True)


def claude_completion_id(record: dict[str, Any]) -> str:
    message = record.get("message")
    if not isinstance(message, dict):
        return ""
    return (
        str(record.get("requestId") or "")
        or str(message.get("id") or "")
        or str(record.get("uuid") or "")
    )


def is_claude_done(record: dict[str, Any]) -> tuple[bool, str]:
    if record.get("type") != "assistant" or record.get("isSidechain"):
        return False, ""
    message = record.get("message")
    if not isinstance(message, dict):
        return False, ""
    if message.get("role") != "assistant" or message.get("stop_reason") != "end_turn":
        return False, ""
    completion_id = claude_completion_id(record)
    return bool(completion_id), completion_id


def pi_completion_id(record: dict[str, Any]) -> str:
    message = record.get("message")
    if not isinstance(message, dict):
        return ""
    return (
        str(message.get("responseId") or "")
        or str(record.get("id") or "")
    )


def is_pi_done(record: dict[str, Any]) -> tuple[bool, str]:
    if record.get("type") != "message":
        return False, ""
    message = record.get("message")
    if not isinstance(message, dict):
        return False, ""
    if message.get("role") != "assistant" or message.get("stopReason") != "stop":
        return False, ""
    completion_id = pi_completion_id(record)
    return bool(completion_id), completion_id


def process_record(agent: str, path: Path, record: dict[str, Any], state: dict[str, Any], debug: bool) -> bool:
    remember_context(agent, path, state, record)

    if agent == "claude":
        done, completion_id = is_claude_done(record)
    elif agent == "pi":
        done, completion_id = is_pi_done(record)
    else:
        done, completion_id = False, ""

    if not done:
        return False

    seen_key = f"{agent}:{completion_id}"
    seen = state.setdefault("seen", [])
    if seen_key in seen:
        return False

    file_key = f"{agent}:{path}"
    cwd = state.setdefault("file_cwd", {}).get(file_key, "")
    branch = state.setdefault("file_branch", {}).get(file_key, "")
    if not cwd:
        cwd = str(Path.home())

    notify_done(agent, cwd, branch, debug)
    seen.append(seen_key)
    return True


def process_file(agent: str, path: Path, state: dict[str, Any], debug: bool) -> int:
    files = state.setdefault("files", {})
    key = f"{agent}:{path}"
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
        seed_recent_context(agent, path, state)

    completed = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            handle.seek(offset)
            for line in handle:
                record = parse_line(line)
                if record and process_record(agent, path, record, state, debug):
                    completed += 1
            files[key] = {"offset": handle.tell(), "inode": stat.st_ino}
    except OSError as exc:
        if debug:
            print(f"buddy-agent-watch: could not read {path}: {exc}", flush=True)

    return completed


def trim_state(state: dict[str, Any]) -> None:
    seen = state.setdefault("seen", [])
    if len(seen) > 1000:
        del seen[:-1000]


def process_once(state: dict[str, Any], debug: bool) -> int:
    completed = 0
    for agent, root in WATCHES:
        for path in log_files(root):
            completed += process_file(agent, path, state, debug)
    trim_state(state)
    return completed


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-file", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--poll", type=float, default=1.0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--reset", action="store_true", help="Mark existing session logs as already seen.")
    parser.add_argument("--test-notify", choices=("claude", "pi"), help="Send a test ping for one agent and exit.")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args(argv)

    if args.test_notify:
        subprocess.run(
            (sys.executable, str(NOTIFY), "ping", "--agent", args.test_notify, "--cwd", os.getcwd()),
            check=False,
        )
        return 0

    state_file = args.state_file.expanduser()
    state = load_state(state_file)

    if args.reset or not state_file.exists():
        mark_existing_files_at_eof(state)
        save_state(state_file, state)
        if args.reset:
            return 0
    else:
        for agent, root in WATCHES:
            for path in log_files(root):
                seed_recent_context(agent, path, state)

    while True:
        process_once(state, args.debug)
        save_state(state_file, state)
        if args.once:
            return 0
        time.sleep(args.poll)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
