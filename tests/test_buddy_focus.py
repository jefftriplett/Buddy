from __future__ import annotations

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import buddy_focus  # noqa: E402


class BuddyFocusTests(unittest.TestCase):
    def test_existing_fallback_session_key_is_stable(self) -> None:
        path = Path("/tmp/claude-session.jsonl")
        fallback = buddy_focus.fallback_session_key("claude", path)
        state = {"file_session_key": {buddy_focus.file_session_key("claude", path): fallback}}
        history = [
            {
                "source": "ghostty",
                "agent": "claude",
                "cwd": "/repo",
                "session_key": "gt:newer",
                "ghostty_terminal_id": "terminal-newer",
            }
        ]

        session_key = buddy_focus.session_key_for_path("claude", path, "/repo", state, history=history)

        self.assertEqual(session_key, fallback)
        self.assertEqual(state["file_session_key"][buddy_focus.file_session_key("claude", path)], fallback)

    def test_new_session_uses_available_terminal_key(self) -> None:
        path = Path("/tmp/codex-session.jsonl")
        state: dict[str, object] = {"file_session_key": {}}
        history = [
            {
                "source": "ghostty",
                "agent": "codex",
                "cwd": "/repo",
                "session_key": "gt:terminal",
                "ghostty_terminal_id": "terminal-1",
            }
        ]

        session_key = buddy_focus.session_key_for_path("codex", path, "/repo", state, history=history)

        self.assertEqual(session_key, "gt:terminal")
        self.assertEqual(state["file_session_key"][str(path)], "gt:terminal")

    def test_unique_terminal_context_returns_identified_candidate(self) -> None:
        identified = {
            "source": "ghostty",
            "agent": "codex",
            "cwd": "/repo",
            "ghostty_window_id": "window-1",
            "ghostty_tab_id": "tab-1",
            "ghostty_terminal_id": "terminal-1",
            "tty": "/dev/ttys001",
        }
        blank = {"source": "shell", "agent": "codex", "cwd": "/repo"}

        self.assertIs(buddy_focus.unique_terminal_context([identified, blank]), identified)

    def test_fallback_enrichment_declines_ambiguous_terminals(self) -> None:
        entry = {
            "source": "agent-watch",
            "agent": "claude",
            "cwd": "/repo",
            "session_key": "cl:fallback",
        }
        history = [
            {
                "source": "ghostty",
                "agent": "claude",
                "cwd": "/repo",
                "session_key": "gt:first",
                "ghostty_terminal_id": "terminal-1",
            },
            {
                "source": "ghostty",
                "agent": "claude",
                "cwd": "/repo",
                "session_key": "gt:second",
                "ghostty_terminal_id": "terminal-2",
            },
        ]

        self.assertEqual(buddy_focus.enrich_terminal_context(entry, history), entry)

    def test_explicit_codex_app_is_not_turned_into_ghostty_guess(self) -> None:
        entry = {
            "source": "codex-watch",
            "app": "Codex",
            "agent": "codex",
            "cwd": "/repo",
            "session_key": "cx:fallback",
        }
        history = [
            {
                "source": "ghostty",
                "agent": "codex",
                "cwd": "/repo",
                "session_key": "gt:terminal",
                "ghostty_terminal_id": "terminal-1",
            }
        ]

        enriched = buddy_focus.enrich_terminal_context(entry, history)

        self.assertEqual(enriched, entry)

    def test_codex_session_ids_are_normalized_from_paths(self) -> None:
        session_id = "A1B2C3D4-1234-ABCD-8E7F-123456789ABC"
        path = f"/tmp/rollout-{session_id}.jsonl"

        self.assertEqual(buddy_focus.codex_session_id_from_path(path), session_id.lower())
        self.assertEqual(buddy_focus.valid_codex_session_id(session_id), session_id.lower())
        self.assertEqual(buddy_focus.valid_codex_session_id(f"{session_id}.jsonl"), "")


if __name__ == "__main__":
    unittest.main()
