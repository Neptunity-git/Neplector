"""discord_shapes の知らせ（ゲートウェイ）の中身の変換（ADR 0046・docs/design/discord-py-mapping.md の2）。

discord.py の部品の代わりに、同じ名前の項目を持つ架空の部品（SimpleNamespace）を使う。discord は import しない。
変換した中身を、今の gateway_events.handle_event に通して、記録が今と同じになることも確かめる。
"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

from neplector.db import open_private, open_shared
from neplector.discord_shapes import (bulk_delete, channel_delete, guild_create, message_delete, poll_vote, reaction, reaction_clear,
                                      reaction_clear_emoji, thread_delete, voice_state)
from neplector.gateway_events import handle_event

GUILD = NS(id=100)
AT = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)


def enum(value):
    return NS(value=value)


class ShapeTest(unittest.TestCase):
    def test_guild_create(self):
        voice = NS(id=500, voice_states={111: NS(), 112: NS()})
        event = NS(id=1001, guild_id=100, channel_id=500, creator_id=None, name="もくもく会", location=None,
                   start_time=AT, end_time=None, status=enum(1))
        thread = NS(id=400, guild=GUILD, parent_id=300, name="雑談", owner_id=111, type=enum(11), last_message_id=None,
                    applied_tags=[], archived=False, locked=False, created_at=AT)
        g = NS(id=100, channels=[NS(id=300), voice, NS(id=501, voice_states={})], scheduled_events=[event], threads=[thread])
        shaped = guild_create(g)
        self.assertEqual(shaped["id"], "100")
        self.assertEqual(shaped["voice_states"], [{"user_id": "111", "channel_id": "500"}, {"user_id": "112", "channel_id": "500"}])
        self.assertEqual([e["id"] for e in shaped["guild_scheduled_events"]], ["1001"])
        self.assertEqual([t["id"] for t in shaped["threads"]], ["400"])

    def test_voice_state_join_and_leave(self):
        member = NS(id=111, guild=GUILD, bot=False)
        self.assertEqual(voice_state(member, NS(channel=NS(id=500))),
                         {"guild_id": "100", "user_id": "111", "channel_id": "500", "member": {"user": {"bot": False}}})
        self.assertIsNone(voice_state(member, NS(channel=None))["channel_id"])

    def test_reaction_added_and_removed(self):
        added = NS(guild_id=100, message_id=900, user_id=111, emoji=NS(id=None, name="👍"), burst=True, member=NS(bot=False))
        self.assertEqual(reaction(added), {"guild_id": "100", "message_id": "900", "user_id": "111", "emoji": {"id": None, "name": "👍"},
                                           "burst": True, "member": {"user": {"bot": False}}})
        removed = NS(guild_id=100, message_id=900, user_id=111, emoji=NS(id=701, name="party"), burst=False, member=None)
        self.assertEqual(reaction(removed)["member"], None)
        self.assertEqual(reaction(removed)["emoji"], {"id": "701", "name": "party"})

    def test_reactions_cleared(self):
        self.assertEqual(reaction_clear_emoji(NS(guild_id=100, message_id=900, emoji=NS(id=None, name="👍"))),
                         {"guild_id": "100", "message_id": "900", "emoji": {"id": None, "name": "👍"}})
        self.assertEqual(reaction_clear(NS(guild_id=100, message_id=900)), {"guild_id": "100", "message_id": "900"})

    def test_deletes(self):
        self.assertEqual(message_delete(NS(message_id=900, guild_id=100)), {"id": "900", "guild_id": "100"})
        self.assertEqual(bulk_delete(NS(message_ids={902, 901}, guild_id=100)), {"ids": ["901", "902"], "guild_id": "100"})
        self.assertEqual(thread_delete(NS(thread_id=400, guild_id=100)), {"id": "400", "guild_id": "100"})
        self.assertEqual(channel_delete(NS(id=300, guild=GUILD)), {"id": "300", "guild_id": "100"})

    def test_no_guild_stays_none(self):
        self.assertIsNone(message_delete(NS(message_id=900, guild_id=None))["guild_id"])

    def test_poll_vote(self):
        self.assertEqual(poll_vote(NS(message_id=900, answer_id=2, user_id=111, guild_id=100)),
                         {"message_id": "900", "answer_id": 2, "user_id": "111", "guild_id": "100"})


class RecordedLikeTodayTest(unittest.TestCase):
    """変換した中身を handle_event に通すと、今の知らせと同じに記録される。"""

    def setUp(self):
        directory = Path(tempfile.mkdtemp())
        self.private, self.shared = open_private(directory / "private.db"), open_shared(directory / "shared.db")

    def handle(self, kind, data):
        handle_event(self.private, self.shared, kind, data, AT, guild_id="100", tracked={"500"}, excluded=set(), last_alive=None,
                     event_users=lambda event_id: [], channel_ids=("300",), forum_ids=())

    def test_voice_join_is_recorded(self):
        self.handle("VOICE_STATE_UPDATE", voice_state(NS(id=111, guild=GUILD, bot=False), NS(channel=NS(id=500))))
        self.assertEqual(self.shared.execute("SELECT user_id, channel_id, ended_at FROM voice_sessions").fetchall(), [("111", "500", None)])

    def test_bot_voice_is_not_recorded(self):
        self.handle("VOICE_STATE_UPDATE", voice_state(NS(id=119, guild=GUILD, bot=True), NS(channel=NS(id=500))))
        self.assertEqual(self.shared.execute("SELECT * FROM voice_sessions").fetchall(), [])

    def test_guild_create_resyncs_voice(self):
        g = NS(id=100, channels=[NS(id=500, voice_states={111: NS()})], scheduled_events=[], threads=[])
        self.handle("GUILD_CREATE", guild_create(g))
        self.assertEqual(self.shared.execute("SELECT user_id, channel_id FROM voice_sessions").fetchall(), [("111", "500")])


if __name__ == "__main__":
    unittest.main()
