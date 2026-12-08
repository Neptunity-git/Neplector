from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector import db
from neplector.ledger import save_channel, save_threads
from neplector.models import Message, Reaction, Thread

NOW = datetime(2026, 10, 2, 0, 0, tzinfo=timezone.utc)


def make_message(
    message_id: str,
    *,
    author_id: str = "u1",
    author_is_bot: bool = False,
    type: int = 0,
    content: str = "こんにちは",
    created_at: datetime | None = None,
    reply_to_id: str | None = None,
    reactions: tuple[Reaction, ...] = (),
    has_attachments: bool = False,
) -> Message:
    return Message(
        id=message_id,
        author_id=author_id,
        author_is_bot=author_is_bot,
        type=type,
        content=content,
        created_at=created_at or datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc),
        reply_to_id=reply_to_id,
        reactions=reactions,
        has_attachments=has_attachments,
    )


def make_thread(
    thread_id: str,
    *,
    parent_id: str = "c1",
    title: str = "相談",
    tags: tuple[str, ...] = (),
    created_at: datetime | None = None,
    messages: tuple[Message, ...] = (),
    owner_id: str = "u1",
) -> Thread:
    return Thread(
        id=thread_id,
        parent_id=parent_id,
        title=title,
        tags=tags,
        created_at=created_at or datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc),
        messages=messages,
        owner_id=owner_id,
    )


class LedgerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.private = db.open_private(self.dir / "private.db")
        self.shared = db.open_shared(self.dir / "shared.db")

    def tearDown(self) -> None:
        self.private.close()
        self.shared.close()
        self._tmp.cleanup()

    def test_save_channel_upsert(self) -> None:
        save_channel(self.shared, "c1", "forum", "相談")
        save_channel(self.shared, "c1", "forum", "なんでも相談")
        rows = self.shared.execute("SELECT channel_id, kind, name FROM channels").fetchall()
        self.assertEqual(rows, [("c1", "forum", "なんでも相談")])

    def test_write_thread_and_message(self) -> None:
        thread = make_thread("t1", messages=(make_message("m1"),))
        save_threads(self.private, self.shared, [thread], set(), NOW)
        rows = self.shared.execute(
            "SELECT message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length "
            "FROM messages"
        ).fetchall()
        self.assertEqual(
            rows,
            [("m1", "t1", "c1", "u1", "2026-10-01T09:00:00+00:00", None, 1, 0, 5)],
        )

    def test_edit_updates_text(self) -> None:
        thread = make_thread("t1", messages=(make_message("m1"),))
        save_threads(self.private, self.shared, [thread], set(), NOW)
        edited = make_thread("t1", messages=(make_message("m1", content="こんにちは！"),))
        save_threads(self.private, self.shared, [edited], set(), NOW)
        row = self.shared.execute("SELECT content, edited_at FROM texts WHERE message_id = 'm1'").fetchone()
        self.assertEqual(row, ("こんにちは！", "2026-10-02T00:00:00+00:00"))
        self.assertEqual(self.shared.execute("SELECT message_id, length FROM messages").fetchall(), [("m1", 6)])

    def test_same_content_keeps_edited_at_null(self) -> None:
        thread = make_thread("t1", messages=(make_message("m1"),))
        save_threads(self.private, self.shared, [thread], set(), NOW)
        save_threads(self.private, self.shared, [thread], set(), NOW)
        row = self.shared.execute("SELECT content, edited_at FROM texts WHERE message_id = 'm1'").fetchone()
        self.assertEqual(row, ("こんにちは", None))

    def test_not_counted_messages(self) -> None:
        thread = make_thread(
            "t1",
            messages=(
                make_message("mbot", author_is_bot=True),
                make_message("msys", type=7),
                make_message("mblank", content="   "),
            ),
        )
        save_threads(self.private, self.shared, [thread], set(), NOW)
        rows = self.shared.execute("SELECT message_id, counted FROM messages ORDER BY message_id").fetchall()
        self.assertEqual(rows, [("mblank", 0), ("mbot", 0), ("msys", 0)])
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM texts").fetchone()[0], 0)

    def test_excluded_author_not_written(self) -> None:
        thread = make_thread("t1", messages=(make_message("m1", author_id="u2"),))
        save_threads(self.private, self.shared, [thread], {"u2"}, NOW)
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM texts").fetchone()[0], 0)
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM reactions").fetchone()[0], 0)

    def test_reactions_skip_excluded(self) -> None:
        reactions = (Reaction("👍", 2, ("u2", "u3")), Reaction("🎉", 1, ("u3",)))
        thread = make_thread("t1", messages=(make_message("m1", reactions=reactions),))
        save_threads(self.private, self.shared, [thread], {"u2"}, NOW)
        rows = self.shared.execute("SELECT message_id, emoji, user_id FROM reactions ORDER BY emoji, user_id").fetchall()
        self.assertEqual(rows, [("m1", "🎉", "u3"), ("m1", "👍", "u3")])
        again = make_thread("t1", messages=(make_message("m1", reactions=(Reaction("🎉", 1, ("u3",)),)),))
        save_threads(self.private, self.shared, [again], {"u2"}, NOW)
        rows = self.shared.execute("SELECT message_id, emoji, user_id FROM reactions").fetchall()
        self.assertEqual(rows, [("m1", "🎉", "u3")])   # 外されたリアクションは消える

    def test_excluded_owner_nulls_title(self) -> None:
        thread = make_thread("t1", owner_id="u2", title="相談")
        save_threads(self.private, self.shared, [thread], {"u2"}, NOW)
        row = self.shared.execute("SELECT owner_id, title FROM threads WHERE thread_id = 't1'").fetchone()
        self.assertEqual(row, (None, None))

    def test_empty_owner_id_null(self) -> None:
        thread = make_thread("t1", owner_id="", title="相談")
        save_threads(self.private, self.shared, [thread], set(), NOW)
        row = self.shared.execute("SELECT owner_id, title FROM threads WHERE thread_id = 't1'").fetchone()
        self.assertEqual(row, (None, "相談"))

    def test_thread_upsert_keeps_one_row(self) -> None:
        thread = make_thread("t1", title="相談")
        save_threads(self.private, self.shared, [thread], set(), NOW)
        updated = make_thread("t1", title="来週の予定")
        save_threads(self.private, self.shared, [updated], set(), NOW)
        rows = self.shared.execute("SELECT thread_id, title FROM threads").fetchall()
        self.assertEqual(rows, [("t1", "来週の予定")])

    def test_tags_json(self) -> None:
        thread = make_thread("t1", tags=("雑談",))
        save_threads(self.private, self.shared, [thread], set(), NOW)
        row = self.shared.execute("SELECT tags FROM threads WHERE thread_id = 't1'").fetchone()
        self.assertEqual(row, ('["雑談"]',))


if __name__ == "__main__":
    unittest.main()
