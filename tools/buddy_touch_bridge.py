#!/usr/bin/env python3
"""Listen for Buddy touchscreen focus events and raise the matching Mac window."""

from __future__ import annotations

import argparse
import glob
import json
import os
import select
import subprocess
import sys
import termios
import time
from pathlib import Path
from typing import Any

import buddy_signal


DEFAULT_CONTEXT_STATE = Path.home() / ".local" / "state" / "buddy" / "context.json"
APP_IDS = {
    "Codex": "com.openai.codex",
    "Ghostty": "com.mitchellh.ghostty",
}
PROCESS_NAMES = {
    "Codex": "Codex",
    "Ghostty": "ghostty",
}
TERMINAL_SOURCES = {"ghostty", "shell"}


def log(message: str) -> None:
    print(f"buddy-touch: {message}", flush=True)


def load_context(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"history": []}
    return value if isinstance(value, dict) else {"history": []}


def norm(value: str) -> str:
    return " ".join(value.casefold().split())


def parse_focus(line: str) -> dict[str, str] | None:
    line = line.strip()
    if not line.startswith("focus "):
        return None

    payload = line[len("focus ") :].strip()
    parts = payload.split("|", 3)
    if len(parts) < 2:
        return None

    while len(parts) < 4:
        parts.append("")

    return {
        "status": parts[0],
        "agent": parts[1],
        "project": parts[2],
        "branch": parts[3],
    }


def entry_matches(entry: dict[str, Any], event: dict[str, str]) -> bool:
    if norm(str(entry.get("agent", ""))) != norm(event["agent"]):
        return False
    if event["project"] and norm(str(entry.get("project", ""))) != norm(event["project"]):
        return False
    if event["branch"] and norm(str(entry.get("branch", ""))) != norm(event["branch"]):
        return False
    return True


def best_context(event: dict[str, str], context: dict[str, Any]) -> dict[str, Any]:
    history = [entry for entry in context.get("history", []) if isinstance(entry, dict)]
    fallback = context.get("last") if isinstance(context.get("last"), dict) else {}

    for entry in reversed(history):
        if entry_matches(entry, event) and entry.get("status") == event["status"]:
            return enrich_terminal_context(entry, history)

    for entry in reversed(history):
        if entry_matches(entry, event):
            return enrich_terminal_context(entry, history)

    return enrich_terminal_context(fallback, history) if fallback else event


def enrich_terminal_context(entry: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    source = str(entry.get("source", ""))
    agent = norm(str(entry.get("agent", "")))
    cwd = str(entry.get("cwd", ""))
    ts = float(entry.get("ts", 0) or 0)

    if source in TERMINAL_SOURCES or not agent or not cwd:
        return entry

    for candidate in reversed(history):
        if str(candidate.get("source", "")) not in TERMINAL_SOURCES:
            continue
        if norm(str(candidate.get("agent", ""))) != agent:
            continue
        if str(candidate.get("cwd", "")) != cwd:
            continue
        candidate_ts = float(candidate.get("ts", 0) or 0)
        if ts and abs(ts - candidate_ts) > 12 * 60 * 60:
            continue
        enriched = dict(entry)
        enriched["source"] = candidate.get("source", source)
        enriched["app"] = candidate.get("app") or "Ghostty"
        enriched["tty"] = candidate.get("tty", "")
        return enriched

    return entry


def target_app(entry: dict[str, Any]) -> str:
    explicit = str(entry.get("app", "")).strip()
    if explicit:
        return explicit

    source = str(entry.get("source", ""))
    agent = norm(str(entry.get("agent", "")))
    if source in TERMINAL_SOURCES or agent in {"claude", "pi"}:
        return "Ghostty"
    if agent == "codex":
        return "Codex"
    return "Ghostty"


def run_osascript(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["osascript", "-e", script, *args],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=5,
    )


def activate_app(app: str) -> bool:
    app_id = APP_IDS.get(app)
    if app_id:
        script = 'on run argv\n  tell application id (item 1 of argv) to activate\nend run'
        result = run_osascript(script, app_id)
    else:
        script = 'on run argv\n  tell application (item 1 of argv) to activate\nend run'
        result = run_osascript(script, app)

    if result.returncode != 0:
        log(f"activate {app} failed: {result.stderr.strip()}")
        return False
    return True


def raise_matching_window(app: str, entry: dict[str, Any]) -> bool:
    process_name = PROCESS_NAMES.get(app, app)
    project = str(entry.get("project", ""))
    branch = str(entry.get("branch", ""))
    agent = str(entry.get("agent", ""))
    cwd_name = Path(str(entry.get("cwd", ""))).name

    script = r'''
on run argv
  set procName to item 1 of argv
  set projectNeedle to item 2 of argv
  set branchNeedle to item 3 of argv
  set agentNeedle to item 4 of argv
  set cwdNeedle to item 5 of argv

  tell application "System Events"
    tell process procName
      set frontmost to true
      repeat with w in windows
        set winName to name of w as text
        if projectNeedle is not "" and agentNeedle is not "" then
          if winName contains projectNeedle and winName contains agentNeedle then
            perform action "AXRaise" of w
            return "raised " & winName
          end if
        end if
      end repeat
      repeat with w in windows
        set winName to name of w as text
        if projectNeedle is not "" and winName contains projectNeedle then
          perform action "AXRaise" of w
          return "raised " & winName
        end if
        if cwdNeedle is not "" and winName contains cwdNeedle then
          perform action "AXRaise" of w
          return "raised " & winName
        end if
        if branchNeedle is not "" and winName contains branchNeedle then
          perform action "AXRaise" of w
          return "raised " & winName
        end if
      end repeat
    end tell
  end tell
  return "activated"
end run
'''

    result = run_osascript(script, process_name, project, branch, agent, cwd_name)
    if result.returncode != 0:
        log(f"window raise needs Accessibility or failed: {result.stderr.strip()}")
        return False

    output = result.stdout.strip()
    if output:
        log(output)
    return output.startswith("raised")


def focus_event(event: dict[str, str], context_path: Path) -> int:
    context = load_context(context_path)
    entry = best_context(event, context)
    entry = {**event, **entry}
    app = target_app(entry)

    log(
        "focus "
        f"{app} agent={entry.get('agent', '')} "
        f"project={entry.get('project', '')} branch={entry.get('branch', '')} "
        f"source={entry.get('source', '')}"
    )

    if not activate_app(app):
        return 1

    raise_matching_window(app, entry)
    return 0


def open_serial(port: str, baud: int) -> int:
    baud_const = getattr(termios, f"B{baud}", termios.B115200)
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    attrs = termios.tcgetattr(fd)
    attrs[0] = 0
    attrs[1] = 0
    attrs[2] = baud_const | termios.CS8 | termios.CLOCAL | termios.CREAD
    attrs[3] = 0
    attrs[4] = baud_const
    attrs[5] = baud_const
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    return fd


def run_bridge(args: argparse.Namespace) -> int:
    buffer = ""
    while True:
        try:
            port = buddy_signal.find_port(args.port)
            fd = open_serial(port, args.baud)
            log(f"listening on {port}")
        except Exception as exc:
            log(f"waiting for Buddy serial: {exc}")
            time.sleep(args.retry_delay)
            continue

        try:
            while True:
                ready, _, _ = select.select([fd], [], [], 1.0)
                if not ready:
                    continue

                chunk = os.read(fd, 512).decode("utf-8", "replace")
                if not chunk:
                    continue
                buffer += chunk

                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.strip()
                    if args.debug and line:
                        log(f"serial {line}")
                    event = parse_focus(line)
                    if event:
                        focus_event(event, args.context_state.expanduser())
        except OSError as exc:
            log(f"serial disconnected: {exc}")
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

        time.sleep(args.retry_delay)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="Serial port. Defaults to BUDDY_PORT or auto-detect.")
    parser.add_argument("--baud", type=int, default=buddy_signal.DEFAULT_BAUD)
    parser.add_argument("--context-state", type=Path, default=DEFAULT_CONTEXT_STATE)
    parser.add_argument("--retry-delay", type=float, default=2.0)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--test-focus", help="Focus payload, e.g. 'done|codex|Buddy|main', then exit.")
    args = parser.parse_args(argv)

    if args.test_focus:
        event = parse_focus(f"focus {args.test_focus}")
        if not event:
            print("invalid --test-focus payload", file=sys.stderr)
            return 2
        return focus_event(event, args.context_state.expanduser())

    return run_bridge(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
