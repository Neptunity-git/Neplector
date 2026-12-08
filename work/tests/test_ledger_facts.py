"""タスク 0024 の受け入れのテスト（Claude が書いた。実装担当は変えない）。発言の事実を台帳に書く・数える発言を広げる（ADR 0014・0019）。架空の発言で確かめる。"""

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector import db
from neplector.ledger import save_threads
from neplector.models import Message, Poll, Thread
from neplector.purge import delete_messages, purge_user

UTC = timezone.utc
NOW = datetime(2026, 11, 2, 0, 0, tzinfo=UTC)


def message(message_id, **fields):
    base = dict(id=message_id, author_id="u1", author_is_bot=False, type=0, content="こんにちは",
                created_at=datetime(2026, 11, 1, 9, 0, tzinfo=UTC), reply_to_id=None, reactions=(), has_attachments=False)
    base.update(fields)
    return Message(**base)


def thread(*messages):
    return Thread(id="t1", parent_id="c1", title="相談", tags=(), created_at=datetime(2026, 11, 1, 8, 0, tzinfo=UTC),
                  messages=tuple(messages), owner_id="u1")


POLL = Poll(question="いつ集まる？", answers=((1, "土曜 20時"), (2, "日曜 14時")),
            expires_at=datetime(2026, 11, 3, 1, 0, tzinfo=UTC), multiselect=True,
            votes=((1, "u2"), (1, "u3"), (2, "u3"), (2, "u9")))


class Base(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = db.open_private(directory / "private.db")
        self.shared = db.open_shared(directory / "shared.db")

    def save(self, *messages, excluded=frozenset()):
        save_threads(self.private, self.shared, [thread(*messages)], set(excluded), NOW)

    def rows(self, sql):
        return self.shared.execute(sql).fetchall()


class CountedTests(Base):
    def test_attachments_stickers_and_forwards_are_counted(self) -> None:
        self.save(message("m1"),
                  message("m2", content="", has_attachments=True, attachment_kinds=("image",)),   # 画像だけ
                  message("m3", content="", sticker=True),                                         # スタンプだけ
                  message("m4", content="", forwarded=True),                                       # 転送
                  message("m5", content="   "),                                                    # 何も無い
                  message("m6", content="", has_attachments=True, author_is_bot=True),             # bot
                  message("m7", content="", has_attachments=True, type=7))                         # システムの知らせ
        self.assertEqual(self.rows("SELECT message_id, counted, length FROM messages ORDER BY message_id"),
                         [("m1", 1, 5), ("m2", 1, 0), ("m3", 1, 0), ("m4", 1, 0), ("m5", 0, 3), ("m6", 0, 0), ("m7", 0, 0)])
        # 本文は、今までどおり本文のある人の発言だけ
        self.assertEqual(self.shared.execute("SELECT message_id FROM texts").fetchall(), [("m1",)])

    def test_message_columns(self) -> None:
        self.save(message("m1", type=19, edited_at=datetime(2026, 11, 1, 19, 0, tzinfo=timezone.utc), pinned=True),
                  message("m2", content="", sticker=True, forwarded=True))
        self.assertEqual(self.rows("SELECT message_id, type, edited_at, pinned, sticker, forwarded FROM messages ORDER BY message_id"),
                         [("m1", 19, "2026-11-01T19:00:00+00:00", 1, 0, 0), ("m2", 0, None, 0, 1, 1)])


class FactTests(Base):
    def test_links_attachments_mentions(self) -> None:
        self.save(message("m1", links=("https://www.Example.com/a", "https://docs.example.org/x", "http://localhost:8000/p"),
                          has_attachments=True, attachment_kinds=("image", "other", "image"),
                          mentions=(("user", "u2"), ("user", "u9"), ("role", "r1"), ("everyone", ""))),
                  excluded={"u9"})
        self.assertEqual(self.rows("SELECT message_id, url, domain FROM links ORDER BY url"),
                         [("m1", "http://localhost:8000/p", "localhost"),
                          ("m1", "https://docs.example.org/x", "docs.example.org"),
                          ("m1", "https://www.Example.com/a", "example.com")])        # ドメインは小文字にし、先頭の www. を取る
        self.assertEqual(self.rows("SELECT message_id, kind, count FROM attachments ORDER BY kind"),
                         [("m1", "image", 2), ("m1", "other", 1)])
        self.assertEqual(self.rows("SELECT message_id, kind, target_id FROM mentions ORDER BY kind, target_id"),
                         [("m1", "everyone", ""), ("m1", "role", "r1"), ("m1", "user", "u2")])   # 外れた人を呼んだ行は入れない

    def test_resave_replaces_facts(self) -> None:                     # 編集でリンクやメンションが消えたら、台帳からも消える
        self.save(message("m1", links=("https://example.com/a",), mentions=(("user", "u2"),),
                          has_attachments=True, attachment_kinds=("image",)))
        self.save(message("m1", links=("https://example.com/b",)))
        self.assertEqual(self.rows("SELECT url FROM links"), [("https://example.com/b",)])
        self.assertEqual(self.rows("SELECT * FROM mentions"), [])
        self.assertEqual(self.rows("SELECT * FROM attachments"), [])

    def test_poll(self) -> None:
        self.save(message("m1", content="", poll=POLL), excluded={"u9"})
        self.assertEqual(self.rows("SELECT message_id, question, expires_at, multiselect FROM polls"),
                         [("m1", "いつ集まる？", "2026-11-03T01:00:00+00:00", 1)])
        self.assertEqual(self.rows("SELECT message_id, answer_id, text FROM poll_answers ORDER BY answer_id"),
                         [("m1", 1, "土曜 20時"), ("m1", 2, "日曜 14時")])
        self.assertEqual(self.rows("SELECT message_id, answer_id, user_id FROM poll_votes ORDER BY answer_id, user_id"),
                         [("m1", 1, "u2"), ("m1", 1, "u3"), ("m1", 2, "u3")])              # 外れた人の票は入れない
        self.assertEqual(self.rows("SELECT counted FROM messages"), [(1,)])                 # 投票だけの発言も、人の発言として数える（ADR 0039）
        self.save(message("m1", content=""))                                                 # 投票が無くなった（取り込み直し）
        self.assertEqual(self.rows("SELECT COUNT(*) FROM polls UNION ALL SELECT COUNT(*) FROM poll_answers "
                                   "UNION ALL SELECT COUNT(*) FROM poll_votes"), [(0,), (0,), (0,)])

    def test_poll_without_expiry(self) -> None:
        self.save(message("m1", poll=Poll(question="?", answers=(), expires_at=None, multiselect=False)))
        self.assertEqual(self.rows("SELECT question, expires_at, multiselect FROM polls"), [("?", None, 0)])


class PurgeTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.save(message("m1", links=("https://example.com/a",), has_attachments=True, attachment_kinds=("image",),
                          mentions=(("user", "u2"),), poll=POLL),
                  message("m2", author_id="u2", mentions=(("user", "u3"),)),
                  message("m3", mentions=(("user", "u3"), ("role", "r1"))))

    def count(self, table, message_id):
        return self.shared.execute(f"SELECT COUNT(*) FROM {table} WHERE message_id = ?", (message_id,)).fetchone()[0]

    def test_deleted_message(self) -> None:
        delete_messages(self.private, self.shared, ["m1"])
        for table in ("links", "attachments", "mentions", "polls", "poll_answers", "poll_votes"):
            self.assertEqual(self.count(table, "m1"), 0, table)
        self.assertEqual(self.count("mentions", "m3"), 2)

    def test_excluded_person(self) -> None:
        purge_user(self.private, self.shared, "u3")
        self.assertEqual(self.rows("SELECT message_id, kind, target_id FROM mentions ORDER BY message_id, kind"),
                         [("m1", "user", "u2"), ("m3", "role", "r1")])           # u3 を呼んだ行は消える
        self.assertEqual(self.rows("SELECT answer_id, user_id FROM poll_votes ORDER BY answer_id, user_id"),
                         [(1, "u2"), (2, "u9")])                                      # u3 の票は消える

    def test_excluded_author(self) -> None:
        purge_user(self.private, self.shared, "u2")                  # u2 の発言（m2）と一緒に、その中のメンションも消える
        self.assertEqual(self.count("mentions", "m2"), 0)
        self.assertEqual(self.rows("SELECT message_id, target_id FROM mentions WHERE kind = 'user' ORDER BY message_id"),
                         [("m3", "u3")])


class OldFileTests(unittest.TestCase):
    def test_old_messages_table_gets_the_new_columns(self) -> None:
        path = Path(tempfile.mkdtemp()) / "shared.db"
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE messages (message_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, channel_id TEXT NOT NULL, "
                    "author_id TEXT NOT NULL, created_at TEXT NOT NULL, reply_to_id TEXT, counted INTEGER NOT NULL, "
                    "has_attachments INTEGER NOT NULL, length INTEGER NOT NULL)")
        old.execute("INSERT INTO messages VALUES ('m1', 't1', 'c1', 'u1', '2026-11-01T00:00:00+00:00', NULL, 1, 0, 2)")
        old.commit()
        old.close()
        shared = db.open_shared(path)
        self.assertEqual(shared.execute("SELECT message_id, type, edited_at, pinned, sticker, forwarded FROM messages").fetchall(),
                         [("m1", 0, None, 0, 0, 0)])


if __name__ == "__main__":
    unittest.main()
