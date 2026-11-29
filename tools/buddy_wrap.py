#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Run an agent command and notify Buddy when it finishes."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

from buddy_notify import branch_for, project_for


NOTIFY = Path(__file__).resolve().with_name("buddy_notify.py")
TRIVIAL_ARGS = {
    "-h",
    "--help",
    "help",
    "-v",
    "--version",
    "version",
    "completion",
    "completions",
}


def detect_source() -> str:
    if os.environ.get("BUDDY_SOURCE"):
        return os.environ["BUDDY_SOURCE"]
    if os.environ.get("GHOSTTY_RESOURCES_DIR") or os.environ.get("TERM_PROGRAM", "").lower() == "ghostty":
        return "ghostty"
    if "ghostty" in os.environ.get("TERM", "").lower():
        return "ghostty"
    return "shell"


def current_tty() -> str:
    try:
        return os.ttyname(0)
    except OSError:
        return ""


def ghostty_identity(source: str) -> dict[str, str]:
    if source != "ghostty":
        return {}

    script = r'''
tell application id "com.mitchellh.ghostty"
  set w to front window
  set t to selected tab of w
  set trm to focused terminal of t
  return (id of w as text) & linefeed & (id of t as text) & linefeed & (id of trm as text)
end tell
'''
    try:
        result = subprocess.run(
            ("osascript", "-e", script),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
        )
    except (OSError, subprocess.SubprocessError):
        return {}

    if result.returncode != 0:
        return {}

    parts = result.stdout.splitlines()
    if len(parts) < 3:
        return {}

    return {
        "window_id": parts[0].strip(),
        "tab_id": parts[1].strip(),
        "terminal_id": parts[2].strip(),
    }


def set_terminal_title(agent: str, cwd: str) -> None:
    if not sys.stdout.isatty() or os.environ.get("BUDDY_NO_TITLE"):
        return

    cwd_path = Path(cwd).expanduser()
    project = project_for(cwd_path)
    branch = branch_for(cwd_path)
    title = f"Buddy {agent.upper()} {project} {branch}"
    sys.stdout.write(f"\033]0;{title}\007")
    sys.stdout.flush()


def restore_terminal_title(cwd: str) -> None:
    if not sys.stdout.isatty() or os.environ.get("BUDDY_NO_TITLE"):
        return
    sys.stdout.write(f"\033]0;{Path(cwd).expanduser().name}\007")
    sys.stdout.flush()


def notify(status: str, agent: str, cwd: str) -> None:
    if os.environ.get("BUDDY_DISABLE"):
        return

    source = detect_source()
    tty = current_tty()
    identity = ghostty_identity(source)
    env = os.environ.copy()
    env.setdefault("BUDDY_SOURCE", source)
    env.setdefault("BUDDY_TTY", tty)
    if source == "ghostty":
        env.setdefault("BUDDY_APP", "Ghostty")

    try:
        subprocess.run(
            (
                sys.executable,
                str(NOTIFY),
                status,
                "--agent",
                agent,
                "--cwd",
                cwd,
                "--source",
                source,
                "--tty",
                tty,
                "--ghostty-window-id",
                identity.get("window_id", ""),
                "--ghostty-tab-id",
                identity.get("tab_id", ""),
                "--ghostty-terminal-id",
                identity.get("terminal_id", ""),
                "--quiet",
            ),
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def is_trivial(command: list[str]) -> bool:
    args = command[1:]
    return bool(args and args[0] in TRIVIAL_ARGS)


def exit_code(returncode: int) -> int:
    if returncode >= 0:
        return returncode
    return 128 + abs(returncode)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", required=True, help="Agent label shown on Buddy.")
    parser.add_argument("--cwd", default=os.getcwd(), help="Working directory to report.")
    parser.add_argument("--no-busy", action="store_true", help="Skip the starting busy notification.")
    parser.add_argument("--watch-handles-done", action="store_true", help="Only send errors; the log watcher sends done.")
    parser.add_argument("--codex-watch-handles-done", action="store_true", help="Compatibility alias for --watch-handles-done.")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("missing command after --")

    cwd = str(Path(args.cwd).expanduser())
    should_notify = not is_trivial(command)

    if should_notify and not args.no_busy:
        set_terminal_title(args.agent, cwd)
        notify("busy", args.agent, cwd)

    try:
        proc = subprocess.Popen(command)
        returncode = proc.wait()
    except KeyboardInterrupt:
        try:
            proc.send_signal(signal.SIGINT)
            returncode = proc.wait()
        except UnboundLocalError:
            returncode = -signal.SIGINT
    except FileNotFoundError:
        if should_notify:
            notify("error", args.agent, cwd)
        print(f"buddy-wrap: command not found: {command[0]}", file=sys.stderr)
        return 127

    if should_notify:
        if returncode == 0:
            if not (args.watch_handles_done or args.codex_watch_handles_done):
                notify("done", args.agent, cwd)
        else:
            notify("error", args.agent, cwd)

    restore_terminal_title(cwd)

    return exit_code(returncode)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
