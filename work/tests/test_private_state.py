from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector import db
from neplector import private_state


NOW = datetime(2026, 10, 29, 1, 0, tzinfo=timezone.utc)


class PrivateStateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.private = db.open_private(self.dir / "private.db")
        self.shared = db.open_shared(self.dir / "shared.db")
        self.addCleanup(self.private.close)
        self.addCleanup(self.shared.close)

    def test_add_excluded_first_then_duplicate(self) -> None:
        self.assertTrue(private_state.add_excluded(self.private, "u1", "command", NOW))
        self.assertFalse(private_state.add_excluded(self.private, "u1", "config", NOW))
        row = self.private.execute(
            "SELECT user_id, source, since FROM excluded WHERE user_id = 'u1'"
        ).fetchone()
        self.assertEqual(row, ("u1", "command", "2026-10-29T01:00:00+00:00"))

    def test_add_excluded_invalid_source(self) -> None:
        with self.assertRaises(ValueError):
            private_state.add_excluded(self.private, "u1", "other", NOW)

    def test_remove_excluded_command_then_missing(self) -> None:
        private_state.add_excluded(self.private, "u1", "command", NOW)
        self.assertTrue(private_state.remove_excluded(self.private, "u1"))
        self.assertEqual(private_state.excluded_ids(self.private), set())
        self.assertFalse(private_state.remove_excluded(self.private, "u1"))

    def test_remove_excluded_non_command(self) -> None:
        private_state.add_excluded(self.private, "u2", "config", NOW)
        self.assertFalse(private_state.remove_excluded(self.private, "u2"))
        self.assertEqual(private_state.excluded_ids(self.private), {"u2"})

        private_state.add_excluded(self.private, "u3", "deleted_account", NOW)
        self.assertFalse(private_state.remove_excluded(self.private, "u3"))
        self.assertEqual(private_state.excluded_ids(self.private), {"u2", "u3"})


    def test_state_get_set_upsert(self) -> None:
        self.assertIsNone(private_state.get_state(self.private, "k"))
        private_state.set_state(self.private, "k", "a")
        private_state.set_state(self.private, "k", "b")
        self.assertEqual(private_state.get_state(self.private, "k"), "b")

    def test_expire_texts(self) -> None:
        self.shared.executemany(
            "INSERT INTO texts (message_id, thread_id, created_at, content) VALUES (?, ?, ?, ?)",
            [
                ("old", "t", "2025-10-28T00:00:00+00:00", "old text"),
                ("edge", "t", "2025-10-29T01:00:00+00:00", "edge text"),
                ("new", "t", "2026-10-01T00:00:00+00:00", "new text"),
            ],
        )
        self.shared.commit()

        remaining = lambda: {row[0] for row in self.shared.execute("SELECT message_id FROM texts")}  # noqa: E731
        self.assertEqual(private_state.expire_texts(self.shared, NOW), 1)
        self.assertEqual(remaining(), {"edge", "new"})   # ちょうど365日前の edge は残る
        self.assertEqual(private_state.expire_texts(self.shared, NOW, days=30), 1)
        self.assertEqual(remaining(), {"new"})   # new は28日前なので残る

        with self.assertRaises(ValueError):
            private_state.expire_texts(self.shared, NOW, days=0)


if __name__ == "__main__":
    unittest.main()
