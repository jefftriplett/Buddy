#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Listen for Buddy touchscreen focus events and raise the matching Mac window."""

from __future__ import annotations

import argparse
import os
import select
import shutil
import subprocess
import sys
import termios
import time
from pathlib import Path
from typing import Any

from buddy_focus import (
    DEFAULT_CONTEXT_STATE,
    TERMINAL_SOURCES,
    codex_session_id_from_path,
    context_session_key,
    enrich_terminal_context,
    focus_id_matches,
    load_context,
    load_json_dict,
    norm,
    valid_codex_session_id,
)
import buddy_signal


DEFAULT_CODEX_WATCH_STATE = Path.home() / ".local" / "state" / "buddy" / "codex-watch.json"
APP_IDS = {
    "Codex": "com.openai.codex",
    "Ghostty": "com.mitchellh.ghostty",
    "cmux": "com.cmuxterm.app",
}
PROCESS_NAMES = {
    "Codex": "Codex",
    "Ghostty": "ghostty",
    "cmux": "cmux",
}


def log(message: str) -> None:
    print(f"buddy-touch: {message}", flush=True)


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


def path_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def codex_session_id_from_watch_state(session_key: str) -> str:
    if not session_key:
        return ""

    file_session_key = load_json_dict(DEFAULT_CODEX_WATCH_STATE).get("file_session_key", {})
    if not isinstance(file_session_key, dict):
        return ""

    matches = [
        Path(path)
        for path, key in file_session_key.items()
        if isinstance(path, str) and isinstance(key, str) and key == session_key
    ]
    matches.sort(key=path_mtime, reverse=True)
    for path in matches:
        session_id = codex_session_id_from_path(str(path))
        if session_id:
            return session_id
    return ""


def codex_session_id_for_entry(entry: dict[str, Any]) -> str:
    session_id = valid_codex_session_id(entry.get("codex_session_id"))
    if session_id:
        return session_id

    session_id = codex_session_id_from_path(entry.get("codex_session_path"))
    if session_id:
        return session_id

    return codex_session_id_from_watch_state(context_session_key(entry))


def open_codex_session(entry: dict[str, Any]) -> bool:
    session_id = codex_session_id_for_entry(entry)
    if not session_id:
        return False

    url = f"codex://threads/{session_id}"
    command = ["open", "-b", APP_IDS["Codex"], url]
    try:
        result = subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"open Codex session failed: {exc}")
        return False

    if result.returncode != 0:
        log(f"open Codex session failed: {result.stderr.strip()}")
        return False

    log(f"opened Codex session {session_id}")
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


def cmux_bin() -> str:
    candidates = [
        os.environ.get("CMUX_CLAUDE_HOOK_CMUX_BIN", ""),
        "/Applications/cmux.app/Contents/Resources/bin/cmux",
        shutil.which("cmux") or "",
    ]
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate
    return ""


def run_cmux(cmux: str, args: list[str]) -> bool:
    env = dict(os.environ)
    env.setdefault(
        "CMUX_SOCKET_PATH",
        str(Path.home() / "Library/Application Support/cmux/cmux.sock"),
    )
    env["CMUX_QUIET"] = "1"
    try:
        result = subprocess.run(
            [cmux, *args],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"cmux {' '.join(args)} failed: {exc}")
        return False
    if result.returncode != 0:
        log(f"cmux {' '.join(args)} failed: {result.stderr.strip()}")
        return False
    return True


def focus_cmux(entry: dict[str, Any]) -> bool:
    """Bring a cmux session's panel to the front via the cmux CLI socket."""
    panel = str(entry.get("cmux_panel_id", "")).strip()
    workspace = str(entry.get("cmux_workspace_id", "")).strip()
    if not panel and not workspace:
        return False

    cmux = cmux_bin()
    if not cmux:
        log("cmux focus skipped: cmux CLI not found")
        return False

    focused = False
    if panel:
        # focus-panel selects the workspace and focuses the surface in one call.
        focused = run_cmux(cmux, ["focus-panel", "--panel", panel])
    if not focused and workspace:
        focused = run_cmux(cmux, ["workspace", "select", "--workspace", workspace])
    run_cmux(cmux, ["set-app-focus", "active"])

    log(f"cmux focus panel={panel or '-'} workspace={workspace or '-'} ok={focused}")
    return focused


def front_cmux() -> bool:
    """Bring the cmux app to the front without AppleScript/Accessibility.

    Used when a tapped session has no addressable cmux pane. `open -b` and the
    cmux socket both avoid macOS automation prompts.
    """
    cmux = cmux_bin()
    if cmux:
        run_cmux(cmux, ["set-app-focus", "active"])

    try:
        result = subprocess.run(
            ["open", "-b", APP_IDS["cmux"]],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"front cmux failed: {exc}")
        return False

    ok = result.returncode == 0
    log(f"no cmux pane for session; brought cmux to front ok={ok}")
    return ok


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

    if focus_cmux(entry):
        return 0

    if app == "Codex" and open_codex_session(entry):
        activate_app(app)
        return 0

    # No addressable cmux pane for this session (e.g. launched via `mise run
    # claude` outside cmux). On a cmux machine, bring cmux to the front instead
    # of activating Ghostty — the Ghostty fallback opens the wrong app and needs
    # Accessibility/Automation permission. Non-cmux machines keep the old path.
    if app != "Codex" and cmux_bin() and front_cmux():
        return 0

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
    waiting_logged = False
    while True:
        try:
            port = buddy_signal.find_port(args.port)
            if not port:
                raise OSError("no device found")
            fd = open_serial(port, args.baud)
            waiting_logged = False
            log(f"listening on {port}")
        except Exception as exc:
            if not waiting_logged:
                log(f"waiting for Buddy serial: {exc}")
                waiting_logged = True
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
    parser.add_argument("--retry-delay", type=float, default=30.0)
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
