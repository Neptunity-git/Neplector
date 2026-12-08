import tempfile
import unittest
from pathlib import Path

from neplector import db
from neplector.purge import purge_user


class PurgeUserTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.private = db.open_private(self.dir / "private.db")
        self.shared = db.open_shared(self.dir / "shared.db")

    def tearDown(self):
        self.private.close()
        self.shared.close()
        self._tmp.cleanup()

    def _seed(self):
        with self.shared:
            self.shared.executemany(
                "INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("t1", "c1", "u2", "2026-10-01T09:00:00+00:00", "u2の相談", "[]"),
                    ("t2", "c1", "u1", "2026-10-01T09:00:00+00:00", "雑談", "[]"),
                ],
            )
            self.shared.executemany(
                "INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) "
                "VALUES (?, ?, ?, ?, ?, ?, 1, 0, 10)",
                [
                    ("m1", "t1", "c1", "u2", "2026-10-01T09:01:00+00:00", None),
                    ("m2", "t1", "c1", "u1", "2026-10-01T09:02:00+00:00", "m1"),
                    ("m3", "t2", "c1", "u1", "2026-10-01T09:03:00+00:00", None),
                ],
            )
            self.shared.executemany(
                "INSERT INTO reactions (message_id, emoji, user_id) VALUES (?, ?, ?)",
                [("m1", "👍", "u1"), ("m3", "🎉", "u2"), ("m3", "👍", "u3")],
            )
            self.shared.execute(
                "INSERT INTO readings (reading_id, window_start, window_end, model, prompt_version, read_at) "
                "VALUES (1, '2026-10-01T00:00:00+00:00', '2026-10-01T12:00:00+00:00', 'm', 'p', '2026-10-01T12:00:00+00:00')"
            )
            self.shared.executemany(
                "INSERT INTO labels (reading_id, message_id, label, target_user_id, target_message_id, reason) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (1, "m1", "question", None, None, "r"),
                    (1, "m2", "answer", None, "m1", "r"),
                    (1, "m3", "gratitude", "u2", None, "r"),
                ],
            )
            self.shared.executemany(
                "INSERT INTO members (user_id, display_name, avatar_url, is_bot, joined_at, first_message_at) VALUES (?, ?, NULL, 0, NULL, NULL)",
                [("u1", "one"), ("u2", "two")],
            )
            self.shared.executemany(
                "INSERT INTO membership_snapshots (recorded_at, user_id) VALUES (?, ?)",
                [("2026-10-01T00:00:00+00:00", "u1"), ("2026-10-01T00:00:00+00:00", "u2")],
            )
            self.shared.executemany(
                "INSERT INTO role_snapshots (recorded_at, user_id, role_id) VALUES (?, ?, ?)",
                [("2026-10-01T00:00:00+00:00", "u1", "r1"), ("2026-10-01T00:00:00+00:00", "u2", "r1")],
            )
            self.shared.executemany(
                "INSERT INTO daily_stats (day, user_id, messages) VALUES (?, ?, ?)",
                [("2026-10-01", "u1", 2), ("2026-10-01", "u2", 1)],
            )
            self.shared.executemany(
                "INSERT INTO daily_labels (day, user_id, label, count) VALUES (?, ?, ?, ?)",
                [("2026-10-01", "u1", "humor", 1), ("2026-10-01", "u2", "humor", 1)],
            )
        with self.private:
            self.shared.executemany(
                "INSERT INTO texts (message_id, thread_id, created_at, content) VALUES (?, ?, ?, ?)",
                [
                    ("m1", "t1", "2026-10-01T09:01:00+00:00", "c1"),
                    ("m2", "t1", "2026-10-01T09:02:00+00:00", "c2"),
                    ("m3", "t2", "2026-10-01T09:03:00+00:00", "c3"),
                ],
            )

    def _all_values(self, conn):
        values = []
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for table in tables:
            for row in conn.execute("SELECT * FROM {}".format(table)):
                values.extend(row)
        return values

    def test_purge_user_removes_u2(self):
        self._seed()
        purge_user(self.private, self.shared, "u2")

        ids = [r[0] for r in self.shared.execute("SELECT message_id FROM messages ORDER BY message_id")]
        self.assertEqual(["m2", "m3"], ids)
        reply = self.shared.execute("SELECT reply_to_id FROM messages WHERE message_id = 'm2'").fetchone()[0]
        self.assertIsNone(reply)

        text_ids = [r[0] for r in self.shared.execute("SELECT message_id FROM texts ORDER BY message_id")]
        self.assertEqual(["m2", "m3"], text_ids)

        reactions = [tuple(r) for r in self.shared.execute("SELECT message_id, emoji, user_id FROM reactions")]
        self.assertEqual([("m3", "👍", "u3")], reactions)

        labels = [tuple(r) for r in self.shared.execute("SELECT message_id, target_user_id, target_message_id FROM labels ORDER BY message_id")]
        self.assertEqual([("m2", None, None), ("m3", None, None)], labels)

        members = [r[0] for r in self.shared.execute("SELECT user_id FROM members")]
        self.assertEqual(["u1"], members)
        snapshots = [r[0] for r in self.shared.execute("SELECT user_id FROM membership_snapshots")]
        self.assertEqual(["u1"], snapshots)
        role_snapshots = [r[0] for r in self.shared.execute("SELECT user_id FROM role_snapshots")]
        self.assertEqual(["u1"], role_snapshots)
        stats = [r[0] for r in self.shared.execute("SELECT user_id FROM daily_stats")]
        self.assertEqual(["u1"], stats)
        label_stats = [r[0] for r in self.shared.execute("SELECT user_id FROM daily_labels")]
        self.assertEqual(["u1"], label_stats)

        t1 = self.shared.execute("SELECT owner_id, title FROM threads WHERE thread_id = 't1'").fetchone()
        self.assertEqual((None, None), t1)
        t2 = self.shared.execute("SELECT owner_id, title FROM threads WHERE thread_id = 't2'").fetchone()
        self.assertEqual(("u1", "雑談"), t2)

        for value in self._all_values(self.shared):
            self.assertNotEqual("u2", value)

    def test_purge_user_no_messages(self):
        self._seed()
        purge_user(self.private, self.shared, "u9")
        ids = [r[0] for r in self.shared.execute("SELECT message_id FROM messages ORDER BY message_id")]
        self.assertEqual(["m1", "m2", "m3"], ids)

    def test_purge_user_twice(self):
        self._seed()
        purge_user(self.private, self.shared, "u2")
        purge_user(self.private, self.shared, "u2")
        ids = [r[0] for r in self.shared.execute("SELECT message_id FROM messages ORDER BY message_id")]
        self.assertEqual(["m2", "m3"], ids)


if __name__ == "__main__":
    unittest.main()
