#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Shared Buddy focus/session identity helpers."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


DEFAULT_CONTEXT_STATE = Path.home() / ".local" / "state" / "buddy" / "context.json"
TERMINAL_SOURCES = {"ghostty", "shell", "cmux"}
TERMINAL_CONTEXT_MATCH_WINDOW_SEC = 12 * 60 * 60
TERMINAL_ID_FIELDS = (
    "ghostty_window_id",
    "ghostty_tab_id",
    "ghostty_terminal_id",
    "cmux_panel_id",
    "cmux_workspace_id",
    "tty",
)
CODEX_SESSION_ID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def norm(value: str) -> str:
    return " ".join(value.casefold().split())


def load_json_dict(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def load_context(path: Path) -> dict[str, Any]:
    context = load_json_dict(path)
    return context if context else {"history": []}


def load_context_history(path: Path = DEFAULT_CONTEXT_STATE) -> list[dict[str, Any]]:
    history = load_context(path).get("history", [])
    return [entry for entry in history if isinstance(entry, dict)]


def short_key(prefix: str, value: str) -> str:
    digest = hashlib.sha1(value.encode("utf-8", "replace")).hexdigest()[:12]
    return f"{prefix}:{digest}"


def fallback_session_key(agent: str, path: Path) -> str:
    normalized = norm(agent)
    if normalized == "codex":
        return short_key("cx", str(path))
    prefix = {"claude": "cl", "pi": "pi"}.get(normalized, normalized[:2] or "ag")
    return short_key(prefix, f"{normalized}:{path}")


def file_session_key(agent: str, path: Path) -> str:
    normalized = norm(agent)
    return str(path) if normalized == "codex" else f"{normalized}:{path}"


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
    try:
        return float(entry.get("ts", 0) or 0)
    except (TypeError, ValueError):
        return 0


def context_session_key(entry: dict[str, Any]) -> str:
    return str(entry.get("session_key") or entry.get("focus_id") or "")


def is_terminal_source(source: Any) -> bool:
    return str(source) in TERMINAL_SOURCES


def is_terminal_entry(entry: dict[str, Any]) -> bool:
    return is_terminal_source(entry.get("source", ""))


def terminal_identity(entry: dict[str, Any]) -> tuple[str, ...]:
    return tuple(str(entry.get(field, "")) for field in TERMINAL_ID_FIELDS)


def has_terminal_identity(entry: dict[str, Any]) -> bool:
    return any(terminal_identity(entry))


def with_terminal_context(entry: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(entry)
    enriched["source"] = candidate.get("source", entry.get("source", ""))
    enriched["app"] = candidate.get("app") or "Ghostty"
    for field in TERMINAL_ID_FIELDS:
        enriched[field] = candidate.get(field, "")
    return enriched


def terminal_context_candidates(
    entry: dict[str, Any],
    history: list[dict[str, Any]],
    *,
    match_window_sec: int = TERMINAL_CONTEXT_MATCH_WINDOW_SEC,
) -> list[dict[str, Any]]:
    agent = norm(str(entry.get("agent", "")))
    cwd = str(entry.get("cwd", ""))
    branch = norm(str(entry.get("branch", "")))
    ts = entry_ts(entry)
    candidates = []

    if not agent or not cwd:
        return candidates

    for candidate in history:
        if not is_terminal_entry(candidate):
            continue
        if norm(str(candidate.get("agent", ""))) != agent:
            continue
        if str(candidate.get("cwd", "")) != cwd:
            continue
        candidate_branch = norm(str(candidate.get("branch", "")))
        if branch and candidate_branch and candidate_branch != branch:
            continue
        candidate_ts = entry_ts(candidate)
        if ts and (not candidate_ts or abs(ts - candidate_ts) > match_window_sec):
            continue
        candidates.append(candidate)

    return candidates


def unique_terminal_context(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    identified = [candidate for candidate in candidates if has_terminal_identity(candidate)]
    identities = {terminal_identity(candidate) for candidate in identified}
    if len(identities) == 1:
        identity = next(iter(identities))
        for candidate in reversed(candidates):
            if terminal_identity(candidate) == identity:
                return candidate
    return candidates[0] if len(candidates) == 1 else None


def enrich_terminal_context(entry: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    source = str(entry.get("source", ""))
    app = str(entry.get("app", "")).strip()
    agent = norm(str(entry.get("agent", "")))
    cwd = str(entry.get("cwd", ""))

    if is_terminal_source(source) or not agent or not cwd:
        return entry

    session_key = context_session_key(entry)
    if session_key:
        for candidate in reversed(history):
            if is_terminal_entry(candidate) and focus_id_matches(candidate, session_key):
                return with_terminal_context(entry, candidate)

    if app and app != "Ghostty":
        return entry

    candidates = terminal_context_candidates(entry, history)
    if session_key:
        candidate = unique_terminal_context(candidates)
        return with_terminal_context(entry, candidate) if candidate else entry

    return with_terminal_context(entry, candidates[-1]) if candidates else entry


def assigned_session_keys(state: dict[str, Any]) -> set[str]:
    return {
        value
        for value in state.setdefault("file_session_key", {}).values()
        if isinstance(value, str) and value
    }


def match_terminal_session_key(
    agent: str,
    cwd: str,
    state: dict[str, Any],
    *,
    history: list[dict[str, Any]] | None = None,
) -> str:
    if not cwd:
        return ""

    assigned = assigned_session_keys(state)
    first_match = ""
    entry = {"agent": agent, "cwd": cwd}
    search_history = load_context_history() if history is None else history
    for candidate in reversed(terminal_context_candidates(entry, search_history)):
        session_key = context_session_key(candidate)
        if not session_key:
            continue
        if not first_match:
            first_match = session_key
        if session_key not in assigned:
            return session_key

    return first_match


def session_key_for_path(
    agent: str,
    path: Path,
    cwd: str,
    state: dict[str, Any],
    *,
    history: list[dict[str, Any]] | None = None,
) -> str:
    key = file_session_key(agent, path)
    file_keys = state.setdefault("file_session_key", {})
    existing = file_keys.get(key)
    if isinstance(existing, str) and existing:
        return existing

    session_key = match_terminal_session_key(agent, cwd, state, history=history)
    session_key = session_key or fallback_session_key(agent, path)
    file_keys[key] = session_key
    return session_key


def valid_codex_session_id(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    match = CODEX_SESSION_ID_RE.fullmatch(value.strip())
    return match.group(0).lower() if match else ""


def codex_session_id_from_path(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    match = CODEX_SESSION_ID_RE.search(Path(value).name)
    return match.group(0).lower() if match else ""
