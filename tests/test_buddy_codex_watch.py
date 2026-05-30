from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import buddy_codex_watch  # noqa: E402


SESSION_ID = "019e7a86-3b5f-7572-87cf-bad0eb3950d0"


def json_line(value: dict) -> str:
    return json.dumps(value) + "\n"


class BuddyCodexWatchTests(unittest.TestCase):
    def test_session_title_from_index_returns_latest_thread_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "session_index.jsonl"
            index_path.write_text(
                json_line({"id": SESSION_ID, "thread_name": "Old title"})
                + json_line({"id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "thread_name": "Other title"})
                + json_line({"id": SESSION_ID, "thread_name": "Use session name"})
            )

            title = buddy_codex_watch.session_title_from_index(SESSION_ID, index_path)

        self.assertEqual(title, "Use session name")

    def test_task_started_notification_includes_session_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            session_path = tmp_path / f"rollout-2026-05-30T22-14-37-{SESSION_ID}.jsonl"
            session_path.write_text(
                json_line(
                    {
                        "type": "session_meta",
                        "payload": {
                            "id": SESSION_ID,
                            "cwd": "/repo",
                            "originator": "Codex Desktop",
                        },
                    }
                )
            )
            index_path = tmp_path / "session_index.jsonl"
            index_path.write_text(json_line({"id": SESSION_ID, "thread_name": "Use session name"}))
            state = {"file_cwd": {str(session_path): "/repo"}, "seen": []}
            record = {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-1"}}

            old_index = buddy_codex_watch.DEFAULT_SESSION_INDEX
            buddy_codex_watch.DEFAULT_SESSION_INDEX = index_path
            try:
                with patch.object(buddy_codex_watch.subprocess, "run") as run:
                    processed = buddy_codex_watch.process_record(session_path, record, state, debug=False)
            finally:
                buddy_codex_watch.DEFAULT_SESSION_INDEX = old_index

        self.assertTrue(processed)
        command = run.call_args.args[0]
        self.assertIn("--title", command)
        self.assertEqual(command[command.index("--title") + 1], "Use session name")

    def test_title_update_does_not_resurrect_inactive_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            session_path = tmp_path / f"rollout-2026-05-30T22-14-37-{SESSION_ID}.jsonl"
            session_path.write_text(json_line({"type": "session_meta", "payload": {"id": SESSION_ID}}))
            index_path = tmp_path / "session_index.jsonl"
            index_path.write_text(json_line({"id": SESSION_ID, "thread_name": "Use session name"}))
            state = {"seen": []}
            record = {"type": "event_msg", "payload": {"type": "token_count"}}

            old_index = buddy_codex_watch.DEFAULT_SESSION_INDEX
            buddy_codex_watch.DEFAULT_SESSION_INDEX = index_path
            try:
                with patch.object(buddy_codex_watch.subprocess, "run") as run:
                    processed = buddy_codex_watch.process_record(session_path, record, state, debug=False)
            finally:
                buddy_codex_watch.DEFAULT_SESSION_INDEX = old_index

        self.assertFalse(processed)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
