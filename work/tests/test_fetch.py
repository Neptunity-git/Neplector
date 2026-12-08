import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.config import Config
from neplector.db import open_private, open_shared
from neplector.fetch import make_fetch

NOW = datetime(2026, 10, 10, 0, 0, tzinfo=timezone.utc)   # 直近7日 = 10/03 0時から


def raw_message(mid, author, ts, content="本文"):
    return {"id": mid, "author": {"id": author, "global_name": "名" + author}, "type": 0, "content": content,
            "timestamp": ts, "reactions": []}


class FakeDiscord:
    """テキストチャンネル 100（スレッド無し）とフォーラム 500（スレッド 600）。iter_messages は新しい順に返す（Discord と同じ）。"""

    def __init__(self) -> None:
        self.messages = {
            "100": [raw_message("12", "u2", "2026-10-09T00:00:00+00:00"), raw_message("11", "u1", "2026-10-05T00:00:00+00:00"),
                    raw_message("10", "u1", "2026-09-01T00:00:00+00:00")],
            "600": [raw_message("61", "u1", "2026-10-08T00:00:00+00:00")],
        }

    def get_channel(self, channel_id):
        return {"id": channel_id, "name": {"100": "ざつだん", "500": "そうだん"}[channel_id]}

    def get_forum_tags(self, forum_id):
        return {}

    def iter_messages(self, channel_id):
        yield from self.messages.get(channel_id, [])

    def iter_reactors(self, channel_id, message_id, emoji):
        return iter([])

    def list_active_threads(self, guild_id):
        return [{"id": "600", "parent_id": "500", "name": "PCの相談", "owner_id": "u1",
                 "thread_metadata": {"create_timestamp": "2026-10-08T00:00:00+00:00"}}]

    def list_archived_threads(self, channel_id):
        return iter([])


class FetchTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        self.discord = FakeDiscord()
        self.config = Config(guild_id="1", forum_ids=("500",), channel_ids=("100",))
        self.logs: list[str] = []
        self.fetch = make_fetch(self.discord, self.config, NOW, log=self.logs.append)

    def ids(self) -> list:
        return [row[0] for row in self.shared.execute("SELECT message_id FROM messages ORDER BY message_id")]

    def test_recent_messages_and_channels(self) -> None:
        self.fetch(self.private, self.shared, set())
        self.assertEqual(self.ids(), ["11", "12", "61"])   # 10 は7日より前なので取り込まない
        self.assertEqual(self.shared.execute("SELECT channel_id, kind, name FROM channels ORDER BY channel_id").fetchall(),
                         [("100", "text", "ざつだん"), ("500", "forum", "そうだん")])
        self.assertEqual(self.shared.execute("SELECT title, owner_id FROM threads WHERE thread_id = '600'").fetchone(), ("PCの相談", "u1"))

    def test_messages_gone_from_discord_are_deleted(self) -> None:
        self.fetch(self.private, self.shared, set())
        self.discord.messages["100"] = [m for m in self.discord.messages["100"] if m["id"] != "11"]   # 止まっている間に消された
        self.fetch(self.private, self.shared, set())
        self.assertEqual(self.ids(), ["12", "61"])
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM texts WHERE message_id = '11'").fetchone(), (0,))
        self.assertEqual(self.logs, ["Discord で消された発言を 1件 消しました"])

    def _record_live(self, message_id: str, created_at: str) -> None:
        """知らせで台帳に入った発言（Discord への問い合わせの答えには無い）。"""
        with self.shared:
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) "
                                "VALUES (?, '100', '100', 'u1', ?, NULL, 1, 0, 2)", (message_id, created_at))

    def test_messages_written_after_asking_are_not_deleted(self) -> None:
        # 2026-12-07：処理の始まりの直後に書かれ、知らせで入った発言を「消された」と取り違えて消していた
        fetch = make_fetch(self.discord, self.config, NOW, log=self.logs.append, clock=lambda: NOW)
        self._record_live("13", "2026-10-10T00:00:05.123000+00:00")   # 問い合わせのあと
        self._record_live("14", "2026-10-09T23:59:30+00:00")          # 問い合わせの1分前より後（時計のずれの余裕）
        fetch(self.private, self.shared, set())
        self.assertEqual(self.ids(), ["11", "12", "13", "14", "61"])
        self.assertEqual(self.logs, [])
        self.assertEqual(self.private.execute("SELECT COUNT(*) FROM recently_deleted").fetchone(), (0,))

    def test_messages_from_before_asking_are_still_deleted(self) -> None:
        fetch = make_fetch(self.discord, self.config, NOW, log=self.logs.append, clock=lambda: NOW)
        self._record_live("13", "2026-10-09T23:58:59+00:00")   # 問い合わせの1分より前。答えに無いので、消された
        fetch(self.private, self.shared, set())
        self.assertEqual(self.ids(), ["11", "12", "61"])
        self.assertEqual(self.logs, ["Discord で消された発言を 1件 消しました"])

    def test_older_messages_are_not_touched(self) -> None:
        with self.shared:   # 前に取り込んだ、7日より前の発言
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES ('9', '100', '100', 'u1', '2026-09-20T00:00:00+00:00', NULL, 1, 0, 2)")
        self.fetch(self.private, self.shared, set())
        self.assertIn("9", self.ids())

    def test_excluded_people_are_not_written(self) -> None:
        self.fetch(self.private, self.shared, {"u2"})
        self.assertEqual(self.ids(), ["11", "61"])


if __name__ == "__main__":
    unittest.main()
