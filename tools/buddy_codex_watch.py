#!/usr/bin/env python3
"""Watch Codex session logs and notify Buddy when a turn completes."""

from __future__ import annotations

import argparse
import hashlib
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
DEFAULT_CONTEXT_STATE = Path.home() / ".local" / "state" / "buddy" / "context.json"
TERMINAL_SOURCES = {"ghostty", "shell"}


def load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"files": {}, "turn_cwd": {}, "file_cwd": {}, "file_session_key": {}, "seen": []}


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


def norm(value: str) -> str:
    return " ".join(value.casefold().split())


def load_context_history(path: Path = DEFAULT_CONTEXT_STATE) -> list[dict[str, Any]]:
    try:
        value = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(value, dict):
        return []
    history = value.get("history", [])
    return [entry for entry in history if isinstance(entry, dict)]


def short_key(prefix: str, value: str) -> str:
    digest = hashlib.sha1(value.encode("utf-8", "replace")).hexdigest()[:12]
    return f"{prefix}:{digest}"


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

    file_session_key = state.setdefault("file_session_key", {})
    if len(file_session_key) > 500:
        for key in list(file_session_key)[:-500]:
            file_session_key.pop(key, None)


QUESTION_STARTS = (
    "which ",
    "what ",
    "should ",
    "do you ",
    "can you ",
    "would you ",
    "could you ",
    "tell me ",
)


def looks_like_question(text: str) -> bool:
    stripped = " ".join(text.strip().split())
    if not stripped:
        return False
    lowered = stripped.lower()
    return stripped.endswith("?") or any(lowered.startswith(prefix) for prefix in QUESTION_STARTS)


def fallback_session_key(path: Path) -> str:
    return short_key("cx", str(path))


def is_fallback_session_key(path: Path, session_key: str) -> bool:
    return session_key == fallback_session_key(path)


def match_terminal_session_key(cwd: str, state: dict[str, Any]) -> str:
    if not cwd:
        return ""

    assigned = {
        value
        for value in state.setdefault("file_session_key", {}).values()
        if isinstance(value, str) and value
    }
    first_match = ""
    for entry in reversed(load_context_history()):
        if str(entry.get("source", "")) not in TERMINAL_SOURCES:
            continue
        if norm(str(entry.get("agent", ""))) != "codex":
            continue
        if str(entry.get("cwd", "")) != cwd:
            continue

        session_key = str(entry.get("session_key") or entry.get("focus_id") or "")
        if not session_key:
            continue
        if not first_match:
            first_match = session_key
        if session_key not in assigned:
            return session_key

    return first_match


def session_key_for_file(path: Path, cwd: str, state: dict[str, Any]) -> str:
    key = str(path)
    file_session_key = state.setdefault("file_session_key", {})
    existing = file_session_key.get(key)
    if isinstance(existing, str) and existing:
        if is_fallback_session_key(path, existing):
            upgraded = match_terminal_session_key(cwd, state)
            if upgraded:
                file_session_key[key] = upgraded
                return upgraded
        return existing

    session_key = match_terminal_session_key(cwd, state) or fallback_session_key(path)
    file_session_key[key] = session_key
    return session_key


def notify_status(status: str, cwd: str, session_key: str, debug: bool) -> None:
    command = [
        sys.executable,
        str(NOTIFY),
        status,
        "--agent",
        "codex",
        "--cwd",
        cwd,
        "--source",
        "codex-watch",
        "--app",
        "Codex",
        "--session-key",
        session_key,
        "--quiet",
    ]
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


def cwd_for_turn(path: Path, turn_id: Any, state: dict[str, Any]) -> str:
    cwd = ""
    if isinstance(turn_id, str):
        cwd = state.setdefault("turn_cwd", {}).get(turn_id, "")
    cwd = cwd or state.setdefault("file_cwd", {}).get(str(path), "")
    return cwd or str(Path.home())


def seen_once(state: dict[str, Any], key: str) -> bool:
    seen = state.setdefault("seen", [])
    if key in seen:
        return True
    seen.append(key)
    return False


def approval_status(payload: dict[str, Any]) -> str:
    tool = str(payload.get("tool") or "")
    args = payload.get("arguments")
    if tool == "request_user_input":
        return "question"
    if isinstance(args, dict) and str(args.get("mode", "")).startswith("suggested_"):
        return "approval"
    return ""


def process_record(path: Path, record: dict[str, Any], state: dict[str, Any], debug: bool) -> bool:
    kind = record.get("type")
    payload = record.get("payload")
    if kind == "turn_context" and isinstance(payload, dict):
        remember_context(state, path, payload)
        return False

    if kind != "event_msg" or not isinstance(payload, dict):
        return False

    event_type = payload.get("type")
    turn_id = payload.get("turn_id") or payload.get("turnId")

    if event_type == "task_started":
        if not isinstance(turn_id, str):
            return False
        if seen_once(state, f"busy:{turn_id}"):
            return False
        cwd = cwd_for_turn(path, turn_id, state)
        notify_status("busy", cwd, session_key_for_file(path, cwd, state), debug)
        return True

    if event_type == "dynamic_tool_call_request":
        status = approval_status(payload)
        call_id = payload.get("callId") or payload.get("call_id")
        if not status or not isinstance(call_id, str):
            return False
        if seen_once(state, f"{status}:{call_id}"):
            return False
        cwd = cwd_for_turn(path, turn_id, state)
        notify_status(status, cwd, session_key_for_file(path, cwd, state), debug)
        return True

    if event_type == "turn_aborted":
        if not isinstance(turn_id, str):
            return False
        if seen_once(state, f"error:{turn_id}"):
            return False
        cwd = cwd_for_turn(path, turn_id, state)
        notify_status("error", cwd, session_key_for_file(path, cwd, state), debug)
        return True

    if event_type != "task_complete":
        return False

    if not isinstance(turn_id, str):
        return False

    if seen_once(state, f"finish:{turn_id}"):
        return False

    status = "question" if looks_like_question(str(payload.get("last_agent_message") or "")) else "done"
    cwd = cwd_for_turn(path, turn_id, state)
    notify_status(status, cwd, session_key_for_file(path, cwd, state), debug)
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
