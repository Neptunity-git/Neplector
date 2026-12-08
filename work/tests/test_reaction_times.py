"""タスク 0022 の受け入れのテスト（Claude が書いた。実装担当は変えない）。リアクションを付けた時刻の記録（ADR 0019 判断1）。架空のデータで確かめる。"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event
from neplector.purge import delete_messages, purge_user
from neplector.reaction_times import (emoji_key, reaction_added, reaction_removed, reactions_cleared,
                                      settle_pending_reactions)

UTC = timezone.utc
T1 = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
T2 = datetime(2026, 11, 2, 11, 0, tzinfo=UTC)
GUILD = "g1"
HEART = {"id": None, "name": "❤️"}
PARTY = {"id": "77", "name": "party", "animated": False}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES ('t1', 'c1', 'u1', '2026-10-01T00:00:00+00:00', '料理', '[]')")
            for message_id in ("m1", "m2"):                          # 2か月前の発言（取り込み直しの7日より前）
                self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES (?, 't1', 'c1', 'u1', '2026-09-01T02:00:00+00:00', NULL, 1, 0, 2)",
                                    (message_id,))
            self.shared.execute("INSERT INTO reactions (message_id, emoji, user_id) VALUES ('m1', '❤️', 'u2')")   # 前からあるリアクション（時刻は分からない）

    def rows(self, sql, db=None):
        return (db or self.shared).execute(sql).fetchall()

    def reactions(self):
        return self.rows("SELECT message_id, emoji, user_id FROM reactions ORDER BY message_id, emoji, user_id")

    def times(self):
        return self.rows("SELECT message_id, emoji, user_id, reacted_at FROM reaction_times ORDER BY message_id, emoji, user_id")

    def pending(self):
        return self.rows("SELECT message_id, emoji, user_id, reacted_at FROM pending_reactions ORDER BY message_id, emoji, user_id",
                         self.private)


class EmojiKeyTests(unittest.TestCase):
    def test_same_as_the_ledger(self) -> None:                       # 取り込み（models.py）と同じ書き方
        self.assertEqual(emoji_key(HEART), "❤️")
        self.assertEqual(emoji_key(PARTY), "party:77")
        self.assertEqual(emoji_key({"id": 77, "name": None}), ":77")


class ReactionTimeTests(Base):
    def test_added_to_a_message_in_the_ledger(self) -> None:
        reaction_added(self.private, self.shared, "m1", "party:77", "u3", T1, excluded=set())
        reaction_added(self.private, self.shared, "m1", "party:77", "u3", T2, excluded=set())   # 2回目は最初の時刻のまま
        reaction_added(self.private, self.shared, "m1", "❤️", "u2", T2, excluded=set())        # 前からある組にも時刻を付ける
        self.assertEqual(self.reactions(), [("m1", "party:77", "u3"), ("m1", "❤️", "u2")])
        self.assertEqual(self.times(), [("m1", "party:77", "u3", "2026-11-02T10:00:00+00:00"),
                                        ("m1", "❤️", "u2", "2026-11-02T11:00:00+00:00")])
        self.assertEqual(self.pending(), [])

    def test_excluded_people_are_not_recorded(self) -> None:
        reaction_added(self.private, self.shared, "m1", "party:77", "u9", T1, excluded={"u9"})
        reaction_added(self.private, self.shared, "m5", "party:77", "u9", T1, excluded={"u9"})
        self.assertEqual(self.reactions(), [("m1", "❤️", "u2")])
        self.assertEqual(self.times(), [])
        self.assertEqual(self.pending(), [])

    def test_a_message_not_in_the_ledger_waits_in_private(self) -> None:
        reaction_added(self.private, self.shared, "m5", "❤️", "u2", T1, excluded=set())
        self.assertEqual(self.pending(), [("m5", "❤️", "u2", "2026-11-02T10:00:00+00:00")])
        self.assertEqual(self.times(), [])
        self.assertEqual(self.rows("SELECT * FROM reactions WHERE message_id = 'm5'"), [])

    def test_removed(self) -> None:
        reaction_added(self.private, self.shared, "m1", "party:77", "u3", T1, excluded=set())
        reaction_added(self.private, self.shared, "m5", "party:77", "u3", T1, excluded=set())
        reaction_removed(self.private, self.shared, "m1", "party:77", "u3")
        reaction_removed(self.private, self.shared, "m5", "party:77", "u3")
        reaction_removed(self.private, self.shared, "m1", "❤️", "u2")
        self.assertEqual(self.reactions(), [])
        self.assertEqual(self.times(), [])
        self.assertEqual(self.pending(), [])

    def test_cleared(self) -> None:
        for message_id in ("m1", "m2", "m5"):
            reaction_added(self.private, self.shared, message_id, "party:77", "u3", T1, excluded=set())
            reaction_added(self.private, self.shared, message_id, "❤️", "u3", T1, excluded=set())
        reactions_cleared(self.private, self.shared, "m1", "party:77")   # 1つの絵文字だけ
        reactions_cleared(self.private, self.shared, "m2", None)         # 全部
        reactions_cleared(self.private, self.shared, "m5", None)
        self.assertEqual(self.reactions(), [("m1", "❤️", "u2"), ("m1", "❤️", "u3")])
        self.assertEqual(self.times(), [("m1", "❤️", "u3", "2026-11-02T10:00:00+00:00")])
        self.assertEqual(self.pending(), [])


class SettleTests(Base):
    def test_pending_moves_when_the_message_arrives(self) -> None:
        reaction_added(self.private, self.shared, "m5", "❤️", "u2", T1, excluded=set())
        reaction_added(self.private, self.shared, "m5", "❤️", "u9", T1, excluded=set())      # 待っているあいだに外れた
        reaction_added(self.private, self.shared, "m6", "❤️", "u2", T1, excluded=set())      # まだ台帳に無い
        with self.shared:
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES ('m5', 't1', 'c1', 'u1', '2026-11-02T09:59:00+00:00', NULL, 1, 0, 2)")
        moved = settle_pending_reactions(self.private, self.shared, T2, excluded={"u9"})
        self.assertEqual(moved, 1)
        self.assertIn(("m5", "❤️", "u2"), self.reactions())
        self.assertNotIn(("m5", "❤️", "u9"), self.reactions())
        self.assertEqual(self.times(), [("m5", "❤️", "u2", "2026-11-02T10:00:00+00:00")])
        self.assertEqual(self.pending(), [("m6", "❤️", "u2", "2026-11-02T10:00:00+00:00")])

    def test_pending_older_than_two_days_is_dropped(self) -> None:   # 読んでいないチャンネルの発言は、台帳に入らない
        reaction_added(self.private, self.shared, "m6", "❤️", "u2", T1, excluded=set())
        reaction_added(self.private, self.shared, "m7", "❤️", "u2", T1 + timedelta(days=1), excluded=set())
        settle_pending_reactions(self.private, self.shared, T1 + timedelta(days=2, minutes=1), excluded=set())
        self.assertEqual([row[0] for row in self.pending()], ["m7"])

    def test_times_without_a_reaction_are_dropped(self) -> None:      # bot が止まっていたあいだに外され、取り込み直しで消えた
        reaction_added(self.private, self.shared, "m1", "party:77", "u3", T1, excluded=set())
        reaction_added(self.private, self.shared, "m2", "party:77", "u3", T1, excluded=set())
        with self.shared:
            self.shared.execute("DELETE FROM reactions WHERE message_id = 'm2'")
        settle_pending_reactions(self.private, self.shared, T2, excluded=set())
        self.assertEqual([row[0] for row in self.times()], ["m1"])


class PurgeTests(Base):
    def test_deleted_messages_and_excluded_people(self) -> None:
        for message_id in ("m1", "m2", "m5"):
            reaction_added(self.private, self.shared, message_id, "❤️", "u3", T1, excluded=set())
            reaction_added(self.private, self.shared, message_id, "❤️", "u4", T1, excluded=set())
        delete_messages(self.private, self.shared, ["m2", "m5"])
        self.assertEqual([row[:3] for row in self.times()], [("m1", "❤️", "u3"), ("m1", "❤️", "u4")])
        self.assertEqual(self.pending(), [])
        reaction_added(self.private, self.shared, "m6", "❤️", "u3", T1, excluded=set())
        purge_user(self.private, self.shared, "u3")
        self.assertEqual([row[:3] for row in self.times()], [("m1", "❤️", "u4")])
        self.assertEqual(self.pending(), [])


class GatewayTests(Base):
    def handle(self, kind, data, at=T1):
        handle_event(self.private, self.shared, kind, data, at, guild_id=GUILD, tracked=set(), excluded={"u9"},
                     last_alive=None, event_users=lambda event_id: [])

    def test_reaction_events(self) -> None:
        self.handle("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m1", "user_id": "u3",
                                             "emoji": PARTY, "member": {"user": {"id": "u3"}}})
        self.handle("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m2", "user_id": "u3", "emoji": HEART})
        self.handle("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m2", "user_id": "u9", "emoji": HEART})
        self.handle("MESSAGE_REACTION_ADD", {"guild_id": "g2", "channel_id": "t1", "message_id": "m2", "user_id": "u4", "emoji": HEART})
        self.handle("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m2", "user_id": "b1", "emoji": HEART,
                                             "member": {"user": {"id": "b1", "bot": True}}})        # bot は取り込みと同じく記録しない
        with self.shared:
            self.shared.execute("INSERT INTO members VALUES ('b2', 'helper', NULL, 1, NULL, NULL)")
        self.handle("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m2", "user_id": "b2", "emoji": HEART})
        self.assertEqual([row[:3] for row in self.times()], [("m1", "party:77", "u3"), ("m2", "❤️", "u3")])
        self.handle("MESSAGE_REACTION_REMOVE", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m1", "user_id": "u3", "emoji": PARTY})
        self.assertEqual([row[:3] for row in self.times()], [("m2", "❤️", "u3")])
        self.handle("MESSAGE_REACTION_REMOVE_EMOJI", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m2", "emoji": HEART})
        self.assertEqual(self.times(), [])
        self.handle("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m2", "user_id": "u3", "emoji": PARTY})
        self.handle("MESSAGE_REACTION_REMOVE_ALL", {"guild_id": GUILD, "channel_id": "t1", "message_id": "m1"})
        self.assertEqual(self.reactions(), [("m2", "party:77", "u3")])


if __name__ == "__main__":
    unittest.main()
