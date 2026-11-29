#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = [
#     "pyserial",
# ]
# ///
"""Watch hc terminals via JSON-RPC and notify Buddy on state changes."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTIFY = ROOT / "tools" / "buddy_notify.py"

DEFAULT_SOCK = Path.home() / ".local" / "state" / "herdr-core" / "default" / "default.sock"
DEFAULT_AGENT = "herdr"

# hc agent names that map directly to a Buddy provider.
KNOWN_PROVIDERS = {"claude-code", "claude", "codex", "openai", "gpt", "pi", "raspberry", "anthropic"}

# Map hc OSC 7501 states to Buddy states.
STATE_MAP = {
    "working": "busy",
    "done": "done",
    "error": "error",
    "idle": "idle",
}

# blocked kind values -> Buddy state
BLOCKED_KIND_MAP = {
    "permission": "approval",
    "question": "question",
    "auth": "approval",
}


def sock_path() -> Path:
    env = os.environ.get("HC_TERMINAL_SOCKET")
    if env:
        return Path(env)
    return DEFAULT_SOCK


def rpc_call(path: Path, method: str, params: dict) -> dict:
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5.0)
        s.connect(str(path))
        s.sendall(request.encode())
        buf = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
            if b"\n" in buf:
                break
    line = buf.decode("utf-8", "replace").strip().splitlines()[0]
    return json.loads(line)


def list_terminals(path: Path) -> list[dict]:
    resp = rpc_call(path, "terminal.list", {"all": False})
    result = resp.get("result", {})
    if isinstance(result, dict):
        return result.get("terminals", [])
    return []


def buddy_state_for(terminal: dict) -> str | None:
    status = terminal.get("status")
    if not status:
        return None
    state = status.get("state", "")
    if state == "blocked":
        kind = status.get("kind") or ""
        return BLOCKED_KIND_MAP.get(kind, "approval")
    return STATE_MAP.get(state)


SHELL_NAMES = {"bash", "sh", "zsh", "fish", "dash", "tcsh", "csh"}


def terminal_label(terminal: dict) -> str:
    hc_agent = (terminal.get("agent") or "").lower()

    # 1. Prefer the explicit --name given at hc run time.
    name = terminal.get("name") or ""
    if name:
        return name

    # 2. Use argv[0] when it is not a bare shell and not just the agent name.
    argv = terminal.get("argv") or []
    if argv:
        cmd = Path(argv[0]).name
        if cmd not in SHELL_NAMES and cmd.lower() != hc_agent:
            return cmd

    # 3. Fall back to the cwd basename (the project folder).
    cwd = terminal.get("cwd") or ""
    if cwd:
        return Path(cwd).name

    return ""


def provider_for(terminal: dict, fallback: str) -> str:
    hc_agent = (terminal.get("agent") or "").lower()
    return hc_agent if hc_agent in KNOWN_PROVIDERS else fallback


def notify(buddy_state: str, terminal: dict, agent: str, debug: bool) -> None:
    cwd = terminal.get("cwd") or str(Path.home())
    label = terminal_label(terminal)
    title = label or terminal.get("address", "")
    provider = provider_for(terminal, agent)
    session_key = terminal.get("address", "")

    command = [
        sys.executable,
        str(NOTIFY),
        buddy_state,
        "--agent", provider,
        "--cwd", cwd,
        "--source", "hc-watch",
        "--session-key", session_key,
        "--quiet",
    ]
    if title:
        command.extend(("--title", title))

    if debug:
        print(f"buddy-hc-watch: {' '.join(command)}", flush=True)

    try:
        subprocess.run(
            command,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"buddy-hc-watch: notify failed: {exc}", flush=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", default=DEFAULT_AGENT, help="Agent label sent to Buddy.")
    parser.add_argument("--poll", type=float, default=2.0, help="Poll interval in seconds.")
    parser.add_argument("--sock", type=Path, help="hc socket path.")
    parser.add_argument("--once", action="store_true", help="Poll once and exit.")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args(argv)

    path = args.sock.expanduser() if args.sock else sock_path()

    if not path.exists():
        print(f"buddy-hc-watch: socket not found: {path}", flush=True)
        print("buddy-hc-watch: is hc running?", flush=True)
        return 1

    # address -> last Buddy state sent
    last: dict[str, str] = {}

    # Seed initial state silently so startup does not flood Buddy.
    try:
        for t in list_terminals(path):
            addr = t.get("address", "")
            if not addr:
                continue
            buddy_state = buddy_state_for(t)
            if buddy_state:
                last[addr] = buddy_state
        if args.debug:
            print(f"buddy-hc-watch: seeded {len(last)} terminal(s)", flush=True)
    except Exception as exc:
        if args.debug:
            print(f"buddy-hc-watch: seed failed: {exc}", flush=True)

    if args.once:
        return 0

    while True:
        time.sleep(args.poll)
        try:
            terminals = list_terminals(path)
        except Exception as exc:
            if args.debug:
                print(f"buddy-hc-watch: list_terminals failed: {exc}", flush=True)
            continue

        seen = set()
        for t in terminals:
            addr = t.get("address", "")
            if not addr:
                continue
            seen.add(addr)
            buddy_state = buddy_state_for(t)
            prev = last.get(addr)
            if buddy_state and buddy_state != "idle" and buddy_state != prev:
                notify(buddy_state, t, args.agent, args.debug)
                last[addr] = buddy_state
                if args.debug:
                    print(f"buddy-hc-watch: {addr} {prev!r} -> {buddy_state!r}", flush=True)
            elif not buddy_state and addr in last:
                del last[addr]

        # Clean up terminals that finished and disappeared.
        for addr in set(last) - seen:
            del last[addr]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
