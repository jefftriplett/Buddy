#!/usr/bin/env python3
"""Watch Claude and Pi session logs and notify Buddy when turns complete."""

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
DEFAULT_STATE = Path.home() / ".local" / "state" / "buddy" / "agent-watch.json"
DEFAULT_CONTEXT_STATE = Path.home() / ".local" / "state" / "buddy" / "context.json"
TERMINAL_SOURCES = {"ghostty", "shell"}
WATCHES = (
    ("claude", Path.home() / ".claude" / "projects"),
    ("pi", Path.home() / ".pi" / "agent" / "sessions"),
)
QUESTION_STARTS = (
    "which ",
    "what ",
    "should ",
    "do you ",
    "can you ",
    "would you ",
    "could you ",
    "tell me ",
    "did you mean ",
)
APPROVAL_PHRASES = (
    "waiting for approval",
    "waiting for your approval",
    "needs approval",
    "needs your approval",
    "requires approval",
    "requires your approval",
    "please approve",
    "approve this",
)
APPROVAL_TOOL_HINTS = (
    "approval",
    "approve",
    "permission",
    "confirm",
    "confirmation",
)


def load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"files": {}, "file_cwd": {}, "file_branch": {}, "file_session_key": {}, "seen": []}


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


def fallback_session_key(agent: str, path: Path) -> str:
    prefix = "cl" if agent == "claude" else "pi"
    return short_key(prefix, f"{agent}:{path}")


def is_fallback_session_key(agent: str, path: Path, session_key: str) -> bool:
    return session_key == fallback_session_key(agent, path)


def match_terminal_session_key(agent: str, cwd: str, state: dict[str, Any]) -> str:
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
        if norm(str(entry.get("agent", ""))) != norm(agent):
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


def session_key_for_file(agent: str, path: Path, cwd: str, state: dict[str, Any]) -> str:
    key = f"{agent}:{path}"
    file_session_key = state.setdefault("file_session_key", {})
    existing = file_session_key.get(key)
    if isinstance(existing, str) and existing:
        if is_fallback_session_key(agent, path, existing):
            upgraded = match_terminal_session_key(agent, cwd, state)
            if upgraded:
                file_session_key[key] = upgraded
                return upgraded
        return existing

    session_key = match_terminal_session_key(agent, cwd, state) or fallback_session_key(agent, path)
    file_session_key[key] = session_key
    return session_key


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


def notify_status(agent: str, status: str, cwd: str, branch: str, session_key: str, debug: bool) -> None:
    command = [
        sys.executable,
        str(NOTIFY),
        status,
        "--agent",
        agent,
        "--cwd",
        cwd,
        "--source",
        "agent-watch",
        "--session-key",
        session_key,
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


def looks_like_question(text: str) -> bool:
    stripped = " ".join(text.strip().split())
    if not stripped:
        return False
    lowered = stripped.lower()
    return stripped.endswith("?") or any(lowered.startswith(prefix) for prefix in QUESTION_STARTS)


def looks_like_approval(text: str) -> bool:
    lowered = " ".join(text.strip().lower().split())
    return bool(lowered and any(phrase in lowered for phrase in APPROVAL_PHRASES))


def content_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    pieces = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            pieces.append(part["text"])
    return "\n".join(pieces)


def tool_use_names(message: dict[str, Any]) -> list[str]:
    content = message.get("content")
    if not isinstance(content, list):
        return []
    names = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "tool_use" and isinstance(part.get("name"), str):
            names.append(part["name"])
    return names


def has_tool_use(message: dict[str, Any], tool_name: str) -> bool:
    return tool_name in tool_use_names(message)


def has_approval_tool_use(message: dict[str, Any]) -> bool:
    for name in tool_use_names(message):
        lowered = name.lower()
        if any(hint in lowered for hint in APPROVAL_TOOL_HINTS):
            return True
    return False


def claude_completion_id(record: dict[str, Any]) -> str:
    message = record.get("message")
    if not isinstance(message, dict):
        return ""
    return (
        str(record.get("requestId") or "")
        or str(message.get("id") or "")
        or str(record.get("uuid") or "")
    )


def final_text_status(message: dict[str, Any]) -> str:
    text = content_text(message)
    if looks_like_approval(text):
        return "approval"
    if looks_like_question(text):
        return "question"
    return "done"


def claude_status(record: dict[str, Any]) -> tuple[str, str]:
    if record.get("type") != "assistant" or record.get("isSidechain"):
        return "", ""
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return "", ""

    completion_id = claude_completion_id(record)
    stop_reason = message.get("stop_reason")
    if has_tool_use(message, "AskUserQuestion"):
        return "question", completion_id
    if has_approval_tool_use(message):
        return "approval", completion_id
    if stop_reason == "tool_use":
        return "busy", completion_id
    if stop_reason in {"end_turn", "stop_sequence"}:
        return final_text_status(message), completion_id
    return "", ""


def pi_completion_id(record: dict[str, Any]) -> str:
    message = record.get("message")
    if not isinstance(message, dict):
        return ""
    return (
        str(message.get("responseId") or "")
        or str(record.get("id") or "")
    )


def pi_status(record: dict[str, Any]) -> tuple[str, str]:
    if record.get("type") != "message":
        return "", ""
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return "", ""

    completion_id = pi_completion_id(record)
    stop_reason = message.get("stopReason")
    if stop_reason == "toolUse":
        if has_approval_tool_use(message):
            return "approval", completion_id or str(record.get("id") or "")
        return "busy", completion_id or str(record.get("id") or "")
    if stop_reason == "stop":
        return final_text_status(message), completion_id
    if stop_reason in {"error", "aborted"}:
        return "error", completion_id or str(record.get("id") or "")
    return "", ""


def process_record(agent: str, path: Path, record: dict[str, Any], state: dict[str, Any], debug: bool) -> bool:
    remember_context(agent, path, state, record)

    if agent == "claude":
        status, completion_id = claude_status(record)
    elif agent == "pi":
        status, completion_id = pi_status(record)
    else:
        status, completion_id = "", ""

    if not status:
        return False

    seen_key = f"{agent}:{status}:{completion_id}"
    seen = state.setdefault("seen", [])
    if completion_id and seen_key in seen:
        return False

    file_key = f"{agent}:{path}"
    cwd = state.setdefault("file_cwd", {}).get(file_key, "")
    branch = state.setdefault("file_branch", {}).get(file_key, "")
    if not cwd:
        cwd = str(Path.home())

    session_key = session_key_for_file(agent, path, cwd, state)
    notify_status(agent, status, cwd, branch, session_key, debug)
    if completion_id:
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
