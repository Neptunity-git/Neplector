import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.models import Reaction
from neplector.thread_loader import load_threads

UTC = timezone.utc
START = datetime(2026, 10, 1, 1, 0, tzinfo=UTC)
END = datetime(2026, 10, 1, 13, 0, tzinfo=UTC)


def add_message(private, shared, message_id, thread_id, author_id, created_at, counted=1, text="本文", reply_to_id=None):
    with shared:
        shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES (?, ?, 'c1', ?, ?, ?, ?, 0, 2)",
                       (message_id, thread_id, author_id, created_at, reply_to_id, counted))
    if text is not None:
        with private:
            shared.execute("INSERT INTO texts VALUES (?, ?, ?, ?, NULL)", (message_id, thread_id, created_at, text))


class LoadThreadsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        p = self.private = open_private(directory / "private.db")
        s = self.shared = open_shared(directory / "shared.db")
        with s:
            s.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES ('t1', 'c1', 'u1', '2026-09-30T00:00:00+00:00', '週末の予定', '[\"雑談\"]')")
        add_message(p, s, "a1", "t1", "u1", "2026-09-30T00:00:00+00:00", text="土曜あいてる？")   # 区切りの前
        add_message(p, s, "a2", "t1", "u2", "2026-10-01T02:00:00+00:00", text="あいてるよ", reply_to_id="a1")
        add_message(p, s, "a3", "t1", "b1", "2026-10-01T03:00:00+00:00", counted=0, text=None)   # bot の発言
        add_message(p, s, "a4", "t1", "u1", "2026-09-29T00:00:00+00:00", text=None)              # 本文が消えた発言
        add_message(p, s, "b1", "t2", "u3", "2026-10-01T05:00:00+00:00", text="こんにちは")      # threads に行が無い
        add_message(p, s, "c1", "t3", "u1", "2026-10-02T00:00:00+00:00", text="区切りの後")      # 対象外
        with s:
            s.executemany("INSERT INTO reactions (message_id, emoji, user_id) VALUES (?, ?, ?)", [("a2", "👍", "u1"), ("a2", "🎉", "u3"), ("a2", "👍", "u3")])

    def test_threads_with_counted_messages_in_the_window(self) -> None:
        t1, t2 = load_threads(self.private, self.shared, START, END)
        self.assertEqual((t1.id, t1.title, t1.tags, t1.owner_id, t1.parent_id), ("t1", "週末の予定", ("雑談",), "u1", "c1"))
        self.assertEqual([m.id for m in t1.messages], ["a1", "a2"])   # 区切りの前の発言も入る
        a1, a2 = t1.messages
        self.assertEqual((a1.content, a1.reactions), ("土曜あいてる？", ()))
        self.assertEqual(a2.reply_to_id, "a1")
        self.assertEqual(a2.reactions, (Reaction("👍", 2, ("u1", "u3")), Reaction("🎉", 1, ("u3",))))
        self.assertEqual((t2.id, t2.title, t2.tags, t2.owner_id, t2.parent_id), ("t2", "", (), "", "c1"))
        self.assertEqual(t2.created_at, datetime(2026, 10, 1, 5, 0, tzinfo=UTC))
        self.assertEqual([m.id for m in t2.messages], ["b1"])

    def test_nothing_in_the_window(self) -> None:
        self.assertEqual(load_threads(self.private, self.shared, datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 2, tzinfo=UTC)), [])


if __name__ == "__main__":
    unittest.main()
