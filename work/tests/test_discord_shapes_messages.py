"""discord_shapes の発言の変換（ADR 0046 判断2・docs/design/discord-py-mapping.md の3）。

discord.py の部品の代わりに、同じ名前の項目を持つ架空の部品（SimpleNamespace）を使う。discord は import しない。
"""

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS

from neplector.discord_shapes import message, user
from neplector.models import parse_message

AT = datetime(2026, 4, 1, 12, 30, 15, 250000, tzinfo=timezone.utc)
EDITED = datetime(2026, 4, 1, 13, 0, tzinfo=timezone.utc)


def enum(value):
    return NS(value=value)


def fake_user(**changes):
    base = dict(id=111, name="sora", global_name="そら", avatar=NS(url="https://cdn.example/avatars/111/a1b2.png"), bot=False)
    base.update(changes)
    return NS(**base)


def fake_member(**changes):
    base = dict(id=111, name="sora", global_name="そら", avatar=NS(url="https://cdn.example/avatars/111/a1b2.png"), bot=False,
                nick="そらちゃん", guild_avatar=NS(url="https://cdn.example/guilds/100/users/111/g9.png"), joined_at=datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
    base.update(changes)
    return NS(**base)


def fake_attachment(**changes):
    base = dict(id=501, filename="photo.png", content_type="image/png", size=2048, url="https://cdn.example/photo.png",
                width=640, height=480, duration=None, title=None, is_spoiler=lambda: False)
    base.update(changes)
    return NS(**base)


def fake_message(**changes):
    base = dict(id=900, channel=NS(id=300), guild=NS(id=100), author=fake_user(), webhook_id=None, type=enum(0),
                content="こんにちは", created_at=AT, edited_at=None, pinned=False, flags=enum(0), mention_everyone=False,
                mentions=[], role_mentions=[], reference=None, message_snapshots=[], attachments=[], stickers=[],
                reactions=[], poll=None)
    base.update(changes)
    return NS(**base)


class PlainMessageTest(unittest.TestCase):
    def test_plain_message(self):
        self.assertEqual(message(fake_message()), {
            "id": "900", "channel_id": "300", "guild_id": "100",
            "author": {"id": "111", "username": "sora", "global_name": "そら", "avatar_url": "https://cdn.example/avatars/111/a1b2.png", "bot": False},
            "webhook_id": None, "type": 0, "content": "こんにちは",
            "timestamp": "2026-04-01T12:30:15.250000+00:00", "edited_timestamp": None,
            "pinned": False, "flags": 0, "mention_everyone": False, "mentions": [], "mention_roles": [],
            "message_reference": None, "message_snapshots": [], "attachments": [], "sticker_items": [],
            "reactions": [], "poll": None,
        })

    def test_no_guild_and_no_avatar(self):
        shaped = message(fake_message(guild=None, author=fake_user(avatar=None, global_name=None)))
        self.assertIsNone(shaped["guild_id"])
        self.assertIsNone(shaped["author"]["avatar_url"])
        self.assertIsNone(shaped["author"]["global_name"])
        self.assertNotIn("member", shaped)

    def test_member_author_adds_member(self):
        shaped = message(fake_message(author=fake_member()))
        self.assertEqual(shaped["member"], {"nick": "そらちゃん", "avatar_url": "https://cdn.example/guilds/100/users/111/g9.png", "joined_at": "2025-01-02T03:04:05+00:00"})
        self.assertEqual(shaped["author"]["id"], "111")

    def test_member_without_nick_avatar_joined(self):
        shaped = message(fake_message(author=fake_member(nick=None, guild_avatar=None, joined_at=None)))
        self.assertEqual(shaped["member"], {"nick": None, "avatar_url": None, "joined_at": None})

    def test_edited_webhook_pinned_flags_type(self):
        shaped = message(fake_message(edited_at=EDITED, webhook_id=777, pinned=True, flags=enum(4096), type=enum(19)))
        self.assertEqual(shaped["edited_timestamp"], "2026-04-01T13:00:00+00:00")
        self.assertEqual(shaped["webhook_id"], "777")
        self.assertTrue(shaped["pinned"])
        self.assertEqual(shaped["flags"], 4096)
        self.assertEqual(shaped["type"], 19)

    def test_mentions(self):
        shaped = message(fake_message(mentions=[fake_user(id=112), fake_user(id=113)], role_mentions=[NS(id=201)], mention_everyone=True))
        self.assertEqual(shaped["mentions"], [{"id": "112"}, {"id": "113"}])
        self.assertEqual(shaped["mention_roles"], ["201"])
        self.assertTrue(shaped["mention_everyone"])


class PartsTest(unittest.TestCase):
    def test_reply_reference(self):
        shaped = message(fake_message(reference=NS(type=enum(0), message_id=899, channel_id=300, guild_id=100)))
        self.assertEqual(shaped["message_reference"], {"type": 0, "message_id": "899", "channel_id": "300", "guild_id": "100"})

    def test_reference_with_missing_ids(self):
        shaped = message(fake_message(reference=NS(type=enum(0), message_id=None, channel_id=300, guild_id=None)))
        self.assertEqual(shaped["message_reference"], {"type": 0, "message_id": None, "channel_id": "300", "guild_id": None})

    def test_attachment(self):
        shaped = message(fake_message(attachments=[fake_attachment()]))
        self.assertEqual(shaped["attachments"], [{
            "id": "501", "filename": "photo.png", "content_type": "image/png", "size": 2048, "url": "https://cdn.example/photo.png",
            "width": 640, "height": 480, "duration_secs": None, "title": None, "flags": 0,
        }])

    def test_spoiler_voice_message_attachment(self):
        voice = fake_attachment(id=502, filename="voice-message.ogg", content_type="audio/ogg", width=None, height=None,
                                duration=3.5, title="声", is_spoiler=lambda: True)
        shaped = message(fake_message(attachments=[voice]))["attachments"][0]
        self.assertEqual(shaped["flags"], 8)
        self.assertEqual(shaped["duration_secs"], 3.5)
        self.assertEqual(shaped["title"], "声")
        self.assertIsNone(shaped["width"])

    def test_stickers(self):
        shaped = message(fake_message(stickers=[NS(id=601, name="にこにこ", format=enum(1))]))
        self.assertEqual(shaped["sticker_items"], [{"id": "601", "name": "にこにこ", "format_type": 1}])

    def test_reactions_unicode_and_custom(self):
        reactions = [NS(emoji="👍", count=3, burst_count=1), NS(emoji=NS(id=701, name="party"), count=2, burst_count=0),
                     NS(emoji=NS(id=None, name="🎉"), count=1, burst_count=0)]
        shaped = message(fake_message(reactions=reactions))
        self.assertEqual(shaped["reactions"], [
            {"emoji": {"id": None, "name": "👍"}, "count": 3, "count_details": {"burst": 1}},
            {"emoji": {"id": "701", "name": "party"}, "count": 2, "count_details": {"burst": 0}},
            {"emoji": {"id": None, "name": "🎉"}, "count": 1, "count_details": {"burst": 0}},
        ])

    def test_poll(self):
        poll = NS(question="どれにする？", multiple=True, expires_at=datetime(2026, 4, 2, tzinfo=timezone.utc),
                  answers=[NS(id=1, text="りんご", emoji=None), NS(id=2, text="", emoji="🍊"), NS(id=3, text="ぶどう", emoji=NS(id=702, name="grape"))])
        self.assertEqual(message(fake_message(poll=poll))["poll"], {
            "question": {"text": "どれにする？"},
            "answers": [
                {"answer_id": 1, "poll_media": {"text": "りんご", "emoji": None}},
                {"answer_id": 2, "poll_media": {"text": "", "emoji": {"id": None, "name": "🍊"}}},
                {"answer_id": 3, "poll_media": {"text": "ぶどう", "emoji": {"id": "702", "name": "grape"}}},
            ],
            "expiry": "2026-04-02T00:00:00+00:00",
            "allow_multiselect": True,
        })

    def test_poll_without_expiry(self):
        poll = NS(question="?", multiple=False, expires_at=None, answers=[])
        self.assertEqual(message(fake_message(poll=poll))["poll"]["expiry"], None)

    def test_forward_snapshot(self):
        snapshot = NS(content="元の発言", created_at=datetime(2026, 3, 31, 9, 0, tzinfo=timezone.utc),
                      attachments=[fake_attachment(id=503)], stickers=[NS(id=602, name="ぺこり", format=enum(2))])
        shaped = message(fake_message(content="", reference=NS(type=enum(1), message_id=800, channel_id=301, guild_id=101),
                                      message_snapshots=[snapshot]))
        self.assertEqual(shaped["message_snapshots"], [{"message": {
            "content": "元の発言", "timestamp": "2026-03-31T09:00:00+00:00",
            "attachments": [message(fake_message(attachments=[fake_attachment(id=503)]))["attachments"][0]],
            "sticker_items": [{"id": "602", "name": "ぺこり", "format_type": 2}],
        }}])


class UserTest(unittest.TestCase):
    def test_user(self):
        self.assertEqual(user(fake_user(id=114, bot=True, avatar=None)),
                         {"id": "114", "username": "sora", "global_name": "そら", "avatar_url": None, "bot": True})

    def test_member_is_also_a_user(self):
        self.assertEqual(user(fake_member())["id"], "111")


class SameAsTodayTest(unittest.TestCase):
    """変換した形を、今の parse_message に通すと、Discord から届いた形と同じ結果になる。"""

    def test_forward_reaction_poll_attachment_through_parse_message(self):
        snapshot = NS(content="元の発言", created_at=datetime(2026, 3, 31, 9, 0, tzinfo=timezone.utc),
                      attachments=[fake_attachment(id=503, is_spoiler=lambda: True)], stickers=[])
        shaped = message(fake_message(
            author=fake_member(), edited_at=EDITED, mentions=[fake_user(id=112)], role_mentions=[NS(id=201)],
            reference=NS(type=enum(1), message_id=800, channel_id=301, guild_id=101), message_snapshots=[snapshot],
            attachments=[fake_attachment()], reactions=[NS(emoji=NS(id=701, name="party"), count=2, burst_count=1)],
            poll=NS(question="どれ？", multiple=False, expires_at=None, answers=[NS(id=1, text="A", emoji=None)]),
            stickers=[NS(id=601, name="にこにこ", format=enum(1))],
        ))
        raw = {
            "id": "900", "channel_id": "300", "guild_id": "100",
            "author": {"id": "111", "username": "sora", "global_name": "そら", "avatar_url": "https://cdn.example/avatars/111/a1b2.png", "bot": False},
            "type": 0, "content": "こんにちは", "timestamp": "2026-04-01T12:30:15.250000+00:00",
            "edited_timestamp": "2026-04-01T13:00:00+00:00", "pinned": False, "flags": 0, "mention_everyone": False,
            "mentions": [{"id": "112", "username": "x"}], "mention_roles": ["201"],
            "message_reference": {"type": 1, "message_id": "800", "channel_id": "301", "guild_id": "101"},
            "message_snapshots": [{"message": {"content": "元の発言", "timestamp": "2026-03-31T09:00:00+00:00",
                                               "attachments": [{"id": "503", "filename": "photo.png", "content_type": "image/png", "size": 2048,
                                                                "url": "https://cdn.example/photo.png", "width": 640, "height": 480, "flags": 8}]}}],
            "attachments": [{"id": "501", "filename": "photo.png", "content_type": "image/png", "size": 2048,
                             "url": "https://cdn.example/photo.png", "width": 640, "height": 480}],
            "sticker_items": [{"id": "601", "name": "にこにこ", "format_type": 1}],
            "reactions": [{"emoji": {"id": "701", "name": "party"}, "count": 2, "count_details": {"burst": 1, "normal": 1}}],
            "poll": {"question": {"text": "どれ？"}, "answers": [{"answer_id": 1, "poll_media": {"text": "A"}}], "expiry": None,
                     "allow_multiselect": False},
        }
        self.assertEqual(parse_message(shaped), parse_message(raw))


if __name__ == "__main__":
    unittest.main()
