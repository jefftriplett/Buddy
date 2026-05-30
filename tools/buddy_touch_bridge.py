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
PROVISIONAL_SESSION_KEY_PREFIXES = ("cl:", "pi:", "cx:")
TERMINAL_CONTEXT_MATCH_WINDOW_SEC = 12 * 60 * 60
TERMINAL_CONTEXT_START_GRACE_SEC = 10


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
    parts = payload.split("|", 4)
    if len(parts) < 2:
        return None

    while len(parts) < 5:
        parts.append("")

    return {
        "status": parts[0],
        "agent": parts[1],
        "project": parts[2],
        "branch": parts[3],
        "event_id": parts[4],
    }


def entry_matches(entry: dict[str, Any], event: dict[str, str]) -> bool:
    if norm(str(entry.get("agent", ""))) != norm(event["agent"]):
        return False
    if event["project"] and norm(str(entry.get("project", ""))) != norm(event["project"]):
        return False
    if event["branch"] and norm(str(entry.get("branch", ""))) != norm(event["branch"]):
        return False
    return True


def focus_ids(entry: dict[str, Any]) -> tuple[str, ...]:
    return (
        str(entry.get("focus_id", "")),
        str(entry.get("session_key", "")),
        str(entry.get("event_id", "")),
    )


def focus_id_matches(entry: dict[str, Any], focus_id: str) -> bool:
    wanted = norm(focus_id)
    return bool(wanted and any(norm(value) == wanted for value in focus_ids(entry) if value))


def entry_ts(entry: dict[str, Any]) -> float:
    return float(entry.get("ts", 0) or 0)


def best_context(event: dict[str, str], context: dict[str, Any]) -> dict[str, Any]:
    history = [entry for entry in context.get("history", []) if isinstance(entry, dict)]
    fallback = context.get("last") if isinstance(context.get("last"), dict) else {}
    focus_id = event.get("event_id", "")

    if focus_id:
        for entry in reversed(history):
            if focus_id_matches(entry, focus_id):
                return enrich_terminal_context(entry, history)

    for entry in reversed(history):
        if entry_matches(entry, event) and entry.get("status") == event["status"]:
            return enrich_terminal_context(entry, history)

    for entry in reversed(history):
        if entry_matches(entry, event):
            return enrich_terminal_context(entry, history)

    return enrich_terminal_context(fallback, history) if fallback else event


def with_terminal_context(entry: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(entry)
    enriched["source"] = candidate.get("source", entry.get("source", ""))
    enriched["app"] = candidate.get("app") or "Ghostty"
    enriched["tty"] = candidate.get("tty", "")
    enriched["ghostty_window_id"] = candidate.get("ghostty_window_id", "")
    enriched["ghostty_tab_id"] = candidate.get("ghostty_tab_id", "")
    enriched["ghostty_terminal_id"] = candidate.get("ghostty_terminal_id", "")
    return enriched


def terminal_context_candidates(entry: dict[str, Any], history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    agent = norm(str(entry.get("agent", "")))
    cwd = str(entry.get("cwd", ""))
    branch = norm(str(entry.get("branch", "")))
    ts = entry_ts(entry)
    candidates = []

    for candidate in history:
        if str(candidate.get("source", "")) not in TERMINAL_SOURCES:
            continue
        if norm(str(candidate.get("agent", ""))) != agent:
            continue
        if str(candidate.get("cwd", "")) != cwd:
            continue
        candidate_branch = norm(str(candidate.get("branch", "")))
        if branch and candidate_branch and candidate_branch != branch:
            continue
        candidate_ts = entry_ts(candidate)
        if ts and abs(ts - candidate_ts) > TERMINAL_CONTEXT_MATCH_WINDOW_SEC:
            continue
        candidates.append(candidate)

    return candidates


def first_session_ts(history: list[dict[str, Any]], session_key: str) -> float:
    timestamps = [entry_ts(entry) for entry in history if focus_id_matches(entry, session_key) and entry_ts(entry)]
    return min(timestamps) if timestamps else 0


def unique_terminal_context(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    identities = {
        (
            str(candidate.get("ghostty_window_id", "")),
            str(candidate.get("ghostty_tab_id", "")),
            str(candidate.get("ghostty_terminal_id", "")),
            str(candidate.get("tty", "")),
        )
        for candidate in candidates
    }
    identities = {identity for identity in identities if any(identity)}
    if len(identities) == 1:
        return candidates[-1]
    return candidates[0] if len(candidates) == 1 else None


def enrich_terminal_context(entry: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    source = str(entry.get("source", ""))
    agent = norm(str(entry.get("agent", "")))
    cwd = str(entry.get("cwd", ""))

    if source in TERMINAL_SOURCES or not agent or not cwd:
        return entry

    session_key = str(entry.get("session_key") or entry.get("focus_id") or "")
    if session_key:
        for candidate in reversed(history):
            if str(candidate.get("source", "")) not in TERMINAL_SOURCES:
                continue
            if not focus_id_matches(candidate, session_key):
                continue
            return with_terminal_context(entry, candidate)

    candidates = terminal_context_candidates(entry, history)
    if session_key:
        if session_key.startswith(PROVISIONAL_SESSION_KEY_PREFIXES):
            started = first_session_ts(history, session_key) or entry_ts(entry)
            earlier = [
                candidate
                for candidate in candidates
                if entry_ts(candidate) <= started + TERMINAL_CONTEXT_START_GRACE_SEC
            ]
            if earlier:
                return with_terminal_context(entry, earlier[-1])

        unique_candidate = unique_terminal_context(candidates)
        if unique_candidate:
            return with_terminal_context(entry, unique_candidate)
        return entry

    if candidates:
        return with_terminal_context(entry, candidates[-1])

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
    command = ["osascript", "-e", script, *args]
    try:
        return subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(
            command,
            124,
            stdout=exc.stdout or "",
            stderr=f"osascript timed out after {exc.timeout}s",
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


def select_ghostty_tab(entry: dict[str, Any]) -> bool:
    window_id = str(entry.get("ghostty_window_id", ""))
    tab_id = str(entry.get("ghostty_tab_id", ""))
    terminal_id = str(entry.get("ghostty_terminal_id", ""))
    cwd = str(entry.get("cwd", ""))
    cwd_name = Path(cwd).name
    project = str(entry.get("project", ""))
    branch = str(entry.get("branch", ""))
    agent = str(entry.get("agent", ""))

    script = r'''
on hasNeedle(haystack, needle)
  if needle is "" then return false
  ignoring case
    return (haystack as text) contains (needle as text)
  end ignoring
end hasNeedle

on titleMatches(titleText, projectNeedle, cwdNeedle, agentNeedle, branchNeedle)
  set hasProject to false
  if projectNeedle is not "" and my hasNeedle(titleText, projectNeedle) then set hasProject to true
  if cwdNeedle is not "" and my hasNeedle(titleText, cwdNeedle) then set hasProject to true
  if hasProject is false then return false

  if agentNeedle is not "" and my hasNeedle(titleText, agentNeedle) then return true
  if branchNeedle is not "" and my hasNeedle(titleText, branchNeedle) then return true
  return true
end titleMatches

on run argv
  set wantedWindow to item 1 of argv
  set wantedTab to item 2 of argv
  set wantedTerminal to item 3 of argv
  set wantedCwd to item 4 of argv
  set projectNeedle to item 5 of argv
  set branchNeedle to item 6 of argv
  set agentNeedle to item 7 of argv
  set cwdNeedle to item 8 of argv

  tell application id "com.mitchellh.ghostty"
    activate

    if wantedTab is not "" then
      repeat with w in windows
        if wantedWindow is "" or (id of w as text) is wantedWindow then
          repeat with t in tabs of w
            if (id of t as text) is wantedTab then
              select tab t
              try
                focus focused terminal of t
              end try
              activate window w
              return "selected tab-id " & (name of t as text)
            end if
          end repeat
        end if
      end repeat
    end if

    if wantedTerminal is not "" then
      repeat with w in windows
        if wantedWindow is "" or (id of w as text) is wantedWindow then
          repeat with t in tabs of w
            repeat with trm in terminals of t
              if (id of trm as text) is wantedTerminal then
                select tab t
                try
                  focus trm
                end try
                activate window w
                return "selected terminal-id " & (name of t as text)
              end if
            end repeat
          end repeat
        end if
      end repeat
    end if

    repeat with w in windows
      set windowOk to wantedWindow is ""
      if windowOk is false and (id of w as text) is wantedWindow then set windowOk to true
      if windowOk then
        repeat with t in tabs of w
          set titleText to name of t as text
          repeat with trm in terminals of t
            set titleText to titleText & " " & (name of trm as text)
          end repeat
          if my titleMatches(titleText, projectNeedle, cwdNeedle, agentNeedle, branchNeedle) then
            select tab t
            try
              focus focused terminal of t
            end try
            activate window w
            return "selected title " & (name of t as text)
          end if
        end repeat
      end if
    end repeat

    if wantedCwd is not "" then
      repeat with w in windows
        set windowOk to wantedWindow is ""
        if windowOk is false and (id of w as text) is wantedWindow then set windowOk to true
        if windowOk then
          repeat with t in tabs of w
            repeat with trm in terminals of t
              if (working directory of trm as text) is wantedCwd then
                select tab t
                try
                  focus trm
                end try
                activate window w
                return "selected cwd " & (name of t as text)
              end if
            end repeat
          end repeat
        end if
      end repeat
    end if
  end tell

  return "not found"
end run
'''

    result = run_osascript(script, window_id, tab_id, terminal_id, cwd, project, branch, agent, cwd_name)
    if result.returncode != 0:
        log(f"ghostty tab select failed: {result.stderr.strip()}")
        return False

    output = result.stdout.strip()
    if output:
        log(output)
    return output.startswith("selected")


def raise_matching_window(app: str, entry: dict[str, Any]) -> bool:
    if app == "Ghostty" and select_ghostty_tab(entry):
        return True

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
