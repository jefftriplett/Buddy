#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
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

from buddy_focus import codex_session_id_from_path, session_key_for_path, valid_codex_session_id


ROOT = Path(__file__).resolve().parents[1]
NOTIFY = ROOT / "tools" / "buddy_notify.py"
DEFAULT_SESSIONS = Path.home() / ".codex" / "sessions"
DEFAULT_SESSION_INDEX = Path.home() / ".codex" / "session_index.jsonl"
DEFAULT_STATE = Path.home() / ".local" / "state" / "buddy" / "codex-watch.json"
SESSION_TITLE_WAIT_SEC = float(os.environ.get("BUDDY_CODEX_TITLE_WAIT", "3.0"))


def load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {
            "files": {},
            "turn_cwd": {},
            "file_cwd": {},
            "file_session_key": {},
            "file_title": {},
            "active_turn": {},
            "seen": [],
        }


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

    file_session_key = state.setdefault("file_session_key", {})
    if len(file_session_key) > 500:
        for key in list(file_session_key)[:-500]:
            file_session_key.pop(key, None)

    file_title = state.setdefault("file_title", {})
    if len(file_title) > 500:
        for key in list(file_title)[:-500]:
            file_title.pop(key, None)

    active_turn = state.setdefault("active_turn", {})
    if len(active_turn) > 500:
        for key in list(active_turn)[:-500]:
            active_turn.pop(key, None)

    files = state.setdefault("files", {})
    stale = [k for k in list(files) if not Path(k).exists()]
    for k in stale:
        files.pop(k, None)
        for d in ("file_cwd", "file_session_key", "file_title", "active_turn"):
            state.setdefault(d, {}).pop(k, None)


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


def codex_session_id_from_file(path: Path) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for _ in range(20):
                line = handle.readline()
                if not line:
                    break
                record = parse_line(line)
                if not record or record.get("type") != "session_meta":
                    continue
                payload = record.get("payload")
                if not isinstance(payload, dict):
                    continue
                session_id = valid_codex_session_id(payload.get("id"))
                if session_id:
                    return session_id
    except OSError:
        pass

    return codex_session_id_from_path(str(path))


def session_title_from_index(session_id: str, index_path: Path | None = None) -> str:
    session_id = valid_codex_session_id(session_id)
    if not session_id:
        return ""

    title = ""
    index_path = DEFAULT_SESSION_INDEX if index_path is None else index_path
    try:
        with index_path.expanduser().open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                record = parse_line(line)
                if not record or valid_codex_session_id(record.get("id")) != session_id:
                    continue
                thread_name = record.get("thread_name")
                if isinstance(thread_name, str) and thread_name.strip():
                    title = " ".join(thread_name.split())
    except OSError:
        return ""

    return title


def session_title_for_file(path: Path, state: dict[str, Any], index_path: Path | None = None) -> str:
    titles = state.setdefault("file_title", {})
    key = str(path)
    existing = titles.get(key)

    session_id = codex_session_id_from_file(path)
    title = session_title_from_index(session_id, index_path) if session_id else ""
    if title:
        titles[key] = title
        return title

    return existing if isinstance(existing, str) else ""


def wait_for_session_title(
    path: Path,
    state: dict[str, Any],
    index_path: Path | None = None,
    timeout: float | None = None,
    poll: float = 0.25,
) -> str:
    timeout = SESSION_TITLE_WAIT_SEC if timeout is None else timeout
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        title = session_title_for_file(path, state, index_path)
        if title or time.monotonic() >= deadline:
            return title
        time.sleep(poll)


def session_key_for_file(path: Path, cwd: str, state: dict[str, Any]) -> str:
    return session_key_for_path("codex", path, cwd, state)


def title_sent_key(path: Path, title: str) -> str:
    return f"title:{path}:{title}"


def mark_title_sent(state: dict[str, Any], path: Path, title: str) -> None:
    if title:
        seen_once(state, title_sent_key(path, title))


def maybe_notify_title_update(path: Path, state: dict[str, Any], debug: bool) -> bool:
    if not state.setdefault("active_turn", {}).get(str(path)):
        return False
    title = session_title_for_file(path, state)
    if not title or seen_once(state, title_sent_key(path, title)):
        return False
    cwd = cwd_for_turn(path, "", state)
    notify_status("busy", cwd, path, session_key_for_file(path, cwd, state), debug, title)
    return True


def notify_status(status: str, cwd: str, path: Path, session_key: str, debug: bool, title: str = "") -> None:
    session_id = codex_session_id_from_file(path)
    title = title or session_title_for_file(path, {})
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
        "--codex-session-path",
        str(path),
        "--quiet",
    ]
    if session_id:
        command.extend(("--codex-session-id", session_id))
    if title:
        command.extend(("--title", title))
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
        state.setdefault("active_turn", {})[str(path)] = turn_id
        cwd = cwd_for_turn(path, turn_id, state)
        title = wait_for_session_title(path, state)
        notify_status("busy", cwd, path, session_key_for_file(path, cwd, state), debug, title)
        mark_title_sent(state, path, title)
        return True

    if event_type in {"user_message", "agent_message"}:
        maybe_notify_title_update(path, state, debug)
        return False

    title = session_title_for_file(path, state)

    if event_type == "token_count":
        return maybe_notify_title_update(path, state, debug)

    if event_type == "dynamic_tool_call_request":
        status = approval_status(payload)
        call_id = payload.get("callId") or payload.get("call_id")
        if not status or not isinstance(call_id, str):
            return False
        if seen_once(state, f"{status}:{call_id}"):
            return False
        cwd = cwd_for_turn(path, turn_id, state)
        notify_status(status, cwd, path, session_key_for_file(path, cwd, state), debug, title)
        return True

    if event_type == "turn_aborted":
        if not isinstance(turn_id, str):
            return False
        if seen_once(state, f"error:{turn_id}"):
            return False
        cwd = cwd_for_turn(path, turn_id, state)
        notify_status("error", cwd, path, session_key_for_file(path, cwd, state), debug, title)
        state.setdefault("active_turn", {}).pop(str(path), None)
        return True

    if event_type != "task_complete":
        return False

    if not isinstance(turn_id, str):
        return False

    if seen_once(state, f"finish:{turn_id}"):
        return False

    status = "question" if looks_like_question(str(payload.get("last_agent_message") or "")) else "done"
    cwd = cwd_for_turn(path, turn_id, state)
    notify_status(status, cwd, path, session_key_for_file(path, cwd, state), debug, title)
    state.setdefault("active_turn", {}).pop(str(path), None)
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
