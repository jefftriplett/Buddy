#!/usr/bin/env python3
"""Send Buddy a status with agent, project folder, and branch context."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

import buddy_signal


STATUS_ALIASES = {
    "working": "busy",
    "start": "busy",
    "finished": "done",
    "finish": "done",
    "success": "done",
    "ok": "done",
    "waiting": "approval",
    "wait": "approval",
    "approve": "approval",
    "needs-approval": "approval",
    "needs_approval": "approval",
    "ask": "question",
    "input": "question",
}
STATUSES = (
    "idle",
    "busy",
    "working",
    "done",
    "finished",
    "approval",
    "waiting",
    "question",
    "error",
    "ping",
    "mute",
    "unmute",
)
DEFAULT_CONTEXT_STATE = Path.home() / ".local" / "state" / "buddy" / "context.json"
GIT_CANDIDATES = (
    os.environ.get("GIT"),
    "/opt/homebrew/bin/git",
    "/usr/local/bin/git",
    "/usr/bin/git",
    "git",
)


def git_bin() -> str:
    for candidate in GIT_CANDIDATES:
        if not candidate:
            continue
        if "/" not in candidate or Path(candidate).exists():
            return candidate
    return "git"


def git_value(cwd: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            (git_bin(), "-C", str(cwd), *args),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""

    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def project_for(cwd: Path) -> str:
    top_level = git_value(cwd, "rev-parse", "--show-toplevel")
    if top_level:
        return Path(top_level).name
    return cwd.resolve().name or "project"


def branch_for(cwd: Path) -> str:
    branch = git_value(cwd, "branch", "--show-current")
    if branch:
        return branch

    short_sha = git_value(cwd, "rev-parse", "--short", "HEAD")
    if short_sha:
        return f"detached:{short_sha}"

    return "no-git"


def clean_part(value: str) -> str:
    return " ".join(value.replace("|", "-").split())


def short_key(prefix: str, value: str) -> str:
    digest = hashlib.sha1(value.encode("utf-8", "replace")).hexdigest()[:12]
    return f"{prefix}:{digest}"


def session_key_for(args: argparse.Namespace, agent: str, cwd: Path) -> str:
    explicit = args.session_key or os.environ.get("BUDDY_SESSION_KEY", "")
    if explicit:
        return clean_part(explicit)

    if args.ghostty_terminal_id:
        return short_key("gt", args.ghostty_terminal_id)
    if args.ghostty_tab_id:
        return short_key("gt", args.ghostty_tab_id)
    if args.tty:
        return short_key("tty", args.tty)

    return ""


def load_context(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"history": []}
    return value if isinstance(value, dict) else {"history": []}


def write_context(path: Path, context: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(context, sort_keys=True))
    tmp.replace(path)


def record_context(
    *,
    status: str,
    agent: str,
    cwd: str,
    project: str,
    branch: str,
    event_id: str,
    session_key: str,
    focus_id: str,
    ghostty_window_id: str,
    ghostty_tab_id: str,
    ghostty_terminal_id: str,
    source: str,
    app: str,
    tty: str,
    path: Path,
) -> None:
    entry = {
        "status": status,
        "agent": agent,
        "cwd": cwd,
        "project": project,
        "branch": branch,
        "event_id": event_id,
        "session_key": session_key,
        "focus_id": focus_id,
        "ghostty_window_id": ghostty_window_id,
        "ghostty_tab_id": ghostty_tab_id,
        "ghostty_terminal_id": ghostty_terminal_id,
        "source": source,
        "app": app,
        "tty": tty,
        "ts": time.time(),
    }

    context = load_context(path)
    history = context.setdefault("history", [])
    history.append(entry)
    del history[:-300]
    context["last"] = entry
    write_context(path, context)


def send_line(status: str, payload: str, args: argparse.Namespace) -> str:
    port = buddy_signal.find_port(args.port)
    line = status if not payload else f"{status} {payload}"
    wire = (line + "\n").encode("utf-8")

    prefer_posix = platform.system() == "Darwin" and port.startswith("/dev/cu.")
    if prefer_posix:
        buddy_signal.send_with_posix(port, args.baud, wire)
    elif not buddy_signal.send_with_pyserial(port, args.baud, wire, args.timeout):
        buddy_signal.send_with_posix(port, args.baud, wire)

    return f"sent to {port}: {line}"


def make_event_id() -> str:
    return f"{int(time.time() * 1000):x}-{os.getpid():x}"


def canonical_status(status: str) -> str:
    return STATUS_ALIASES.get(status, status)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("status", choices=STATUSES)
    parser.add_argument("agent_pos", nargs="?", help="Agent label, such as codex, claude, or pi.")
    parser.add_argument("--agent", dest="agent_opt", help="Agent label.")
    parser.add_argument("--cwd", default=os.getcwd(), help="Project working directory.")
    parser.add_argument("--project", help="Project folder name. Defaults to git root basename.")
    parser.add_argument("--branch", help="Branch name. Defaults to git branch for --cwd.")
    parser.add_argument("--source", default=os.environ.get("BUDDY_SOURCE", ""), help="Where the notification came from.")
    parser.add_argument("--app", default=os.environ.get("BUDDY_APP", ""), help="Preferred Mac app to focus.")
    parser.add_argument("--tty", default=os.environ.get("BUDDY_TTY", ""), help="TTY/window hint for terminal agents.")
    parser.add_argument("--ghostty-window-id", default=os.environ.get("BUDDY_GHOSTTY_WINDOW_ID", ""))
    parser.add_argument("--ghostty-tab-id", default=os.environ.get("BUDDY_GHOSTTY_TAB_ID", ""))
    parser.add_argument("--ghostty-terminal-id", default=os.environ.get("BUDDY_GHOSTTY_TERMINAL_ID", ""))
    parser.add_argument("--session-key", default=os.environ.get("BUDDY_SESSION_KEY", ""), help="Stable focus key for one agent session.")
    parser.add_argument("--context-state", type=Path, default=DEFAULT_CONTEXT_STATE)
    parser.add_argument("--no-record", action="store_true", help="Do not update the Buddy focus context state.")
    parser.add_argument("--port", help="Serial port. Defaults to BUDDY_PORT or auto-detect.")
    parser.add_argument("--baud", type=int, default=buddy_signal.DEFAULT_BAUD)
    parser.add_argument("--timeout", type=float, default=1.0)
    parser.add_argument("--dry-run", action="store_true", help="Print the payload without serial I/O.")
    parser.add_argument("--quiet", action="store_true", help="Do not print success output.")
    args = parser.parse_args(argv)
    status = canonical_status(args.status)

    if status in {"mute", "unmute"}:
        payload = ""
        cwd = Path(args.cwd).expanduser()
        agent = ""
        project = ""
        branch = ""
        event_id = ""
    else:
        cwd = Path(args.cwd).expanduser()
        agent = clean_part(args.agent_opt or args.agent_pos or os.environ.get("BUDDY_AGENT", "agent"))
        project = clean_part(args.project or project_for(cwd))
        branch = clean_part(args.branch or branch_for(cwd))
        session_key = session_key_for(args, agent, cwd)
        event_id = make_event_id() if status in {"done", "approval", "question"} else ""
        focus_id = session_key or event_id
        payload = f"{agent}|{project}|{branch}"
        if focus_id:
            payload = f"{payload}|{focus_id}"
    if status in {"mute", "unmute"}:
        session_key = ""
        focus_id = ""

    if args.dry_run:
        print(status if not payload else f"{status} {payload}")
        return 0

    try:
        message = send_line(status, payload, args)
    except SystemExit as exc:
        raise
    except Exception as exc:
        print(f"buddy notify failed: {exc}", file=sys.stderr)
        return 1

    if not args.quiet:
        print(message)

    if payload and not args.no_record:
        record_context(
            status=status,
            agent=agent,
            cwd=str(cwd),
            project=project,
            branch=branch,
            event_id=event_id,
            session_key=session_key,
            focus_id=focus_id,
            ghostty_window_id=clean_part(args.ghostty_window_id),
            ghostty_tab_id=clean_part(args.ghostty_tab_id),
            ghostty_terminal_id=clean_part(args.ghostty_terminal_id),
            source=clean_part(args.source or "manual").lower(),
            app=args.app,
            tty=args.tty,
            path=args.context_state.expanduser(),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
