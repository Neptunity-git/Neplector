"""discord_shapes のスレッド・チャンネル・サーバー・ロール・メンバー・絵文字・イベント・コマンドの変換
（ADR 0046 判断2・docs/design/discord-py-mapping.md の3）。

discord.py の部品の代わりに、同じ名前の項目を持つ架空の部品（SimpleNamespace）を使う。discord は import しない。
"""

import sqlite3
import unittest
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace as NS

from neplector.category_reading import visible_to_role
from neplector.discord_shapes import channel, guild, guild_emoji, member, role, scheduled_event, thread
from neplector.ledger import save_forum_tags
from neplector.members import _avatar_url, _display_name, _joined_at
from neplector.models import parse_thread

GUILD = NS(id=100)


def enum(value):
    return NS(value=value)


def fake_thread(**changes):
    base = dict(id=400, guild=GUILD, parent_id=300, name="雑談スレ", owner_id=111, type=enum(11), last_message_id=950,
                applied_tags=[NS(id=801), NS(id=802)], archived=False, locked=False,
                created_at=datetime(2026, 4, 1, 8, 0, tzinfo=timezone.utc))
    base.update(changes)
    return NS(**base)


@dataclass(frozen=True)
class Target:
    """権限の上書きの相手（ロールか人）。discord.py の overwrites の鍵と同じく、辞書の鍵に使える。"""
    id: int


def overwrite(allow, deny):
    return NS(pair=lambda: (NS(value=allow), NS(value=deny)))


def fake_channel(**changes):
    base = dict(id=300, guild=GUILD, type=enum(0), name="general", position=2, category_id=200, overwrites={})
    base.update(changes)
    return NS(**base)


def fake_member(**changes):
    base = dict(id=111, name="sora", global_name="そら", avatar=NS(url="https://cdn.example/avatars/111/a1b2.png"), bot=False, guild=GUILD,
                nick="そらちゃん", guild_avatar=None, joined_at=datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                roles=[NS(id=100), NS(id=201), NS(id=202)])
    base.update(changes)
    return NS(**base)


class ThreadTest(unittest.TestCase):
    def test_thread(self):
        self.assertEqual(thread(fake_thread()), {
            "id": "400", "guild_id": "100", "parent_id": "300", "name": "雑談スレ", "owner_id": "111", "type": 11,
            "last_message_id": "950", "applied_tags": ["801", "802"],
            "thread_metadata": {"archived": False, "locked": False, "create_timestamp": "2026-04-01T08:00:00+00:00"},
        })

    def test_old_archived_thread_without_owner(self):
        shaped = thread(fake_thread(created_at=None, owner_id=None, last_message_id=None, applied_tags=[], archived=True, locked=True))
        self.assertEqual(shaped["thread_metadata"], {"archived": True, "locked": True, "create_timestamp": None})
        self.assertIsNone(shaped["owner_id"])
        self.assertIsNone(shaped["last_message_id"])
        self.assertEqual(shaped["applied_tags"], [])

    def test_same_as_today_through_parse_thread(self):
        raw = {"id": "400", "guild_id": "100", "parent_id": "300", "name": "雑談スレ", "owner_id": "111", "type": 11,
               "last_message_id": "950", "applied_tags": ["801", "802"],
               "thread_metadata": {"archived": False, "locked": False, "create_timestamp": "2026-04-01T08:00:00+00:00",
                                   "archive_timestamp": "2026-04-01T08:00:00+00:00", "auto_archive_duration": 1440}}
        names = {"801": "質問", "802": "解決"}
        self.assertEqual(parse_thread(thread(fake_thread()), names), parse_thread(raw, names))
        self.assertEqual(parse_thread(thread(fake_thread()), names).tags, ("質問", "解決"))


class ChannelTest(unittest.TestCase):
    def test_text_channel(self):
        shaped = channel(fake_channel(overwrites={Target(100): overwrite(0, 1024), Target(201): overwrite(1024, 0)}))
        self.assertEqual(shaped, {
            "id": "300", "guild_id": "100", "type": 0, "name": "general", "position": 2, "parent_id": "200",
            "permission_overwrites": [{"id": "100", "allow": "0", "deny": "1024"}, {"id": "201", "allow": "1024", "deny": "0"}],
        })
        self.assertNotIn("available_tags", shaped)

    def test_category_has_no_parent(self):
        shaped = channel(fake_channel(id=200, type=enum(4), name="おしゃべり", position=0, category_id=None))
        self.assertIsNone(shaped["parent_id"])
        self.assertEqual(shaped["type"], 4)

    def test_forum_tags(self):
        tags = [NS(id=801, name="質問", emoji=NS(id=None, name="❓")), NS(id=802, name="解決", emoji=NS(id=703, name="done")),
                NS(id=803, name="その他", emoji=None)]
        shaped = channel(fake_channel(type=enum(15), available_tags=tags))
        # Discord から届く形と同じ：カスタム絵文字は ID だけで、名前は空
        self.assertEqual(shaped["available_tags"], [
            {"id": "801", "name": "質問", "emoji_id": None, "emoji_name": "❓"},
            {"id": "802", "name": "解決", "emoji_id": "703", "emoji_name": None},
            {"id": "803", "name": "その他", "emoji_id": None, "emoji_name": None},
        ])

    def test_forum_tags_saved_like_today(self):
        tags = [NS(id=801, name="質問", emoji=NS(id=None, name="❓")), NS(id=802, name="解決", emoji=NS(id=703, name="done"))]
        shared = sqlite3.connect(":memory:")
        shared.execute("CREATE TABLE forum_tags (channel_id TEXT, tag_id TEXT, name TEXT, emoji TEXT, PRIMARY KEY (channel_id, tag_id))")
        save_forum_tags(shared, "300", channel(fake_channel(type=enum(15), available_tags=tags))["available_tags"])
        self.assertEqual(shared.execute("SELECT tag_id, name, emoji FROM forum_tags ORDER BY tag_id").fetchall(),
                         [("801", "質問", "❓"), ("802", "解決", ":703")])

    def test_visible_to_role_like_today(self):
        roles = [{"id": "100", "name": "@everyone", "permissions": "0"}, {"id": "201", "name": "member", "permissions": "0"}]
        hidden = channel(fake_channel(overwrites={Target(100): overwrite(0, 1024)}))
        shown = channel(fake_channel(overwrites={Target(100): overwrite(0, 1024), Target(201): overwrite(1024, 0)}))
        self.assertFalse(visible_to_role(hidden, "100", roles, "member"))
        self.assertTrue(visible_to_role(shown, "100", roles, "member"))


class ServerTest(unittest.TestCase):
    def test_guild(self):
        self.assertEqual(guild(NS(id=100, name="ひみつ基地", icon=NS(url="https://cdn.example/icons/100/i5.png"))), {"id": "100", "name": "ひみつ基地", "icon_url": "https://cdn.example/icons/100/i5.png"})
        self.assertIsNone(guild(NS(id=100, name="ひみつ基地", icon=None))["icon_url"])

    def test_role(self):
        self.assertEqual(role(NS(id=201, name="member", position=3, permissions=NS(value=1024))),
                         {"id": "201", "name": "member", "position": 3, "permissions": "1024"})

    def test_member_drops_everyone_role(self):
        self.assertEqual(member(fake_member()), {
            "user": {"id": "111", "username": "sora", "global_name": "そら", "avatar_url": "https://cdn.example/avatars/111/a1b2.png", "bot": False},
            "nick": "そらちゃん", "avatar_url": None, "joined_at": "2025-01-02T03:04:05+00:00", "roles": ["201", "202"],
        })

    def test_member_like_today(self):
        shaped = member(fake_member(guild_avatar=NS(url="https://cdn.example/guilds/100/users/111/g9.png"), nick=None))
        self.assertEqual(_display_name(shaped), "そら")
        self.assertEqual(_avatar_url(shaped), "https://cdn.example/guilds/100/users/111/g9.png")                       # サーバーごとのアバターを先に
        self.assertEqual(_joined_at(shaped), "2025-01-02T03:04:05+00:00")
        self.assertIsNone(member(fake_member(joined_at=None))["joined_at"])

    def test_emoji(self):
        self.assertEqual(guild_emoji(NS(id=701, name="party", animated=True, available=False)),
                         {"id": "701", "name": "party", "animated": True, "available": False})

    def test_scheduled_event(self):
        event = NS(id=1001, guild_id=100, channel_id=None, creator_id=111, name="お茶会", location="駅前のカフェ",
                   start_time=datetime(2026, 4, 5, 10, 0, tzinfo=timezone.utc), end_time=datetime(2026, 4, 5, 12, 0, tzinfo=timezone.utc),
                   status=enum(1))
        self.assertEqual(scheduled_event(event), {
            "id": "1001", "guild_id": "100", "channel_id": None, "creator_id": "111", "name": "お茶会",
            "entity_metadata": {"location": "駅前のカフェ"},
            "scheduled_start_time": "2026-04-05T10:00:00+00:00", "scheduled_end_time": "2026-04-05T12:00:00+00:00", "status": 1,
        })

    def test_voice_event_without_location(self):
        event = NS(id=1002, guild_id=100, channel_id=500, creator_id=None, name="もくもく会", location=None,
                   start_time=datetime(2026, 4, 6, 20, 0, tzinfo=timezone.utc), end_time=None, status=enum(2))
        shaped = scheduled_event(event)
        self.assertEqual(shaped["channel_id"], "500")
        self.assertIsNone(shaped["creator_id"])
        self.assertIsNone(shaped["entity_metadata"])
        self.assertIsNone(shaped["scheduled_end_time"])


if __name__ == "__main__":
    unittest.main()
