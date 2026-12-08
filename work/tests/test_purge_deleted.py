"""purge.delete_messages・delete_thread・_chunks のテスト。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from neplector import db, purge


def _insert_message(shared, message_id, thread_id, author_id, reply_to_id=None):
    shared.execute(
        "INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) "
        "VALUES (?, ?, ?, ?, ?, ?, 1, 0, 10)",
        (message_id, thread_id, "c1", author_id, "2026-10-28T01:00:00+00:00", reply_to_id),
    )


def _insert_text(shared, message_id, thread_id):
    shared.execute(
        "INSERT INTO texts (message_id, thread_id, created_at, content) VALUES (?, ?, ?, ?)",
        (message_id, thread_id, "2026-10-28T01:00:00+00:00", "body"),
    )


def _insert_thread(shared, thread_id):
    shared.execute(
        "INSERT INTO threads (thread_id, channel_id, created_at) VALUES (?, ?, ?)",
        (thread_id, "c1", "2026-10-28T00:00:00+00:00"),
    )


class PurgeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.private = db.open_private(root / "private.db")
        self.shared = db.open_shared(root / "shared.db")
        self.addCleanup(self.private.close)
        self.addCleanup(self.shared.close)

    def _seed(self):
        _insert_thread(self.shared, "t1")
        _insert_thread(self.shared, "t2")
        _insert_message(self.shared, "m1", "t1", "u1")
        _insert_message(self.shared, "m2", "t1", "u2", reply_to_id="m1")
        _insert_message(self.shared, "m3", "t2", "u1")
        _insert_text(self.shared, "m1", "t1")
        _insert_text(self.shared, "m2", "t1")
        _insert_text(self.shared, "m3", "t2")

    def _rows(self, conn, sql, params=()):
        return conn.execute(sql, params).fetchall()

    def test_delete_messages_removes_rows_and_nulls_references(self):
        self._seed()
        self.shared.execute("INSERT INTO reactions (message_id, emoji, user_id) VALUES ('m1', '👍', 'u2')")
        self.shared.execute("INSERT INTO labels (reading_id, message_id, label, target_message_id) VALUES (1, 'm2', 'answer', 'm1')")
        self.shared.execute("INSERT INTO segment_messages (segment_id, message_id) VALUES (1, 'm1')")
        self.shared.execute("INSERT INTO topic_mentions (segment_id, raw_name, message_id) VALUES (1, 'x', 'm1')")
        self.shared.execute("INSERT INTO event_mentions (segment_id, kind, message_id) VALUES (1, 'welcome', 'm1')")

        purge.delete_messages(self.private, self.shared, ["m1"])

        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM texts ORDER BY message_id"), [("m2",), ("m3",)])
        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM messages ORDER BY message_id"), [("m2",), ("m3",)])
        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM reactions"), [])
        self.assertEqual(self._rows(self.shared, "SELECT message_id, target_message_id FROM labels"), [("m2", None)])
        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM segment_messages"), [])
        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM topic_mentions"), [])
        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM event_mentions"), [])
        self.assertEqual(self._rows(self.shared, "SELECT message_id, reply_to_id FROM messages WHERE message_id = 'm2'"), [("m2", None)])

    def test_delete_messages_empty_is_noop(self):
        self._seed()
        before = self._rows(self.shared, "SELECT message_id FROM messages ORDER BY message_id")
        purge.delete_messages(self.private, self.shared, [])
        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM messages ORDER BY message_id"), before)

    def test_delete_thread_removes_thread_and_keeps_other(self):
        self._seed()
        purge.delete_thread(self.private, self.shared, "t1")

        self.assertEqual(self._rows(self.shared, "SELECT thread_id FROM threads ORDER BY thread_id"), [("t2",)])
        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM messages ORDER BY message_id"), [("m3",)])
        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM texts ORDER BY message_id"), [("m3",)])

    def test_delete_thread_removes_text_only_message(self):
        self._seed()
        _insert_text(self.shared, "m9", "t1")
        purge.delete_thread(self.private, self.shared, "t1")

        self.assertEqual(self._rows(self.shared, "SELECT message_id FROM texts ORDER BY message_id"), [("m3",)])

    def test_chunks(self):
        result = purge._chunks(list(range(1200)), 500)
        self.assertEqual([len(part) for part in result], [500, 500, 200])
        self.assertEqual(sum(result, []), list(range(1200)))


if __name__ == "__main__":
    unittest.main()
