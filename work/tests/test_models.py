from __future__ import annotations

import unittest
from datetime import datetime, timezone

from neplector.models import (
    AI_CATEGORIES,
    Reaction,
    parse_message,
    parse_thread,
    snowflake_to_datetime,
)


class SnowflakeToDatetimeTests(unittest.TestCase):
    def test_discord_documentation_example(self) -> None:
        result = snowflake_to_datetime("175928847299117063")
        expected = datetime(2016, 4, 30, 11, 18, 25, 796000, tzinfo=timezone.utc)
        self.assertEqual(result, expected)

    def test_returns_utc_timezone(self) -> None:
        result = snowflake_to_datetime("175928847299117063")
        self.assertEqual(result.tzinfo, timezone.utc)


class ParseMessageTests(unittest.TestCase):
    def test_normal_message(self) -> None:
        raw = {
            "id": "1001",
            "author": {"id": "2001", "bot": False},
            "type": 0,
            "content": "hello",
            "timestamp": "2026-09-30T01:02:03.456000+00:00",
        }
        message = parse_message(raw)
        self.assertEqual(message.id, "1001")
        self.assertEqual(message.author_id, "2001")
        self.assertFalse(message.author_is_bot)
        self.assertEqual(message.type, 0)
        self.assertEqual(message.content, "hello")
        self.assertEqual(message.created_at, datetime(2026, 9, 30, 1, 2, 3, 456000, tzinfo=timezone.utc))
        self.assertIsNone(message.reply_to_id)
        self.assertEqual(message.reactions, ())
        self.assertFalse(message.has_attachments)

    def test_author_name_prefers_global_name(self) -> None:
        raw = {
            "id": "1", "type": 0, "content": "x", "timestamp": "2026-09-30T01:02:03+00:00",
            "author": {"id": "2", "username": "user_a", "global_name": "Display A"},
        }
        self.assertEqual(parse_message(raw).author_name, "Display A")

    def test_author_name_falls_back_to_username_then_empty(self) -> None:
        base = {"id": "1", "type": 0, "content": "x", "timestamp": "2026-09-30T01:02:03+00:00"}
        with_username = {**base, "author": {"id": "2", "username": "user_a", "global_name": None}}
        self.assertEqual(parse_message(with_username).author_name, "user_a")
        self.assertEqual(parse_message({**base, "author": {"id": "2"}}).author_name, "")

    def test_reply_message(self) -> None:
        raw = {
            "id": "1002",
            "author": {"id": "2002"},
            "type": 19,
            "content": "reply",
            "timestamp": "2026-09-30T01:03:00+00:00",
            "message_reference": {"message_id": "1001"},
        }
        message = parse_message(raw)
        self.assertEqual(message.type, 19)
        self.assertEqual(message.reply_to_id, "1001")

    def test_attachment_message(self) -> None:
        raw = {
            "id": "1003",
            "author": {"id": "2003"},
            "type": 0,
            "content": "file",
            "timestamp": "2026-09-30T01:04:00+00:00",
            "attachments": [{"id": "9001", "filename": "a.txt"}],
        }
        message = parse_message(raw)
        self.assertTrue(message.has_attachments)

    def test_bot_message(self) -> None:
        raw = {
            "id": "1004",
            "author": {"id": "2004", "bot": True},
            "type": 0,
            "content": "bot says hi",
            "timestamp": "2026-09-30T01:05:00+00:00",
        }
        message = parse_message(raw)
        self.assertTrue(message.author_is_bot)

    def test_reactions_standard_and_custom(self) -> None:
        raw = {
            "id": "1005",
            "author": {"id": "2005"},
            "type": 0,
            "content": "react",
            "timestamp": "2026-09-30T01:06:00+00:00",
            "reactions": [
                {"count": 3, "emoji": {"id": None, "name": "👍"}},
                {"count": 1, "emoji": {"id": "777", "name": "custom"}},
            ],
        }
        message = parse_message(raw)
        self.assertEqual(
            message.reactions,
            (
                Reaction(emoji="👍", count=3, user_ids=()),
                Reaction(emoji="custom:777", count=1, user_ids=()),
            ),
        )


class ParseThreadTests(unittest.TestCase):
    def test_thread_with_create_timestamp_and_tags(self) -> None:
        raw = {
            "id": "3001",
            "parent_id": "4001",
            "name": "test thread",
            "owner_id": "6001",
            "applied_tags": ["5001", "5002", "9999"],
            "thread_metadata": {"create_timestamp": "2026-09-30T00:00:00+00:00"},
        }
        tag_names = {"5001": "tag-a", "5002": "tag-b"}
        thread = parse_thread(raw, tag_names)
        self.assertEqual(thread.id, "3001")
        self.assertEqual(thread.parent_id, "4001")
        self.assertEqual(thread.title, "test thread")
        self.assertEqual(thread.owner_id, "6001")
        self.assertEqual(thread.tags, ("tag-a", "tag-b"))
        self.assertEqual(thread.created_at, datetime(2026, 9, 30, 0, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(thread.messages, ())

    def test_thread_without_create_timestamp_uses_snowflake(self) -> None:
        raw = {
            "id": "175928847299117063",
            "parent_id": "4001",
            "name": "old thread",
            "applied_tags": [],
            "thread_metadata": {},
        }
        thread = parse_thread(raw, {})
        self.assertEqual(thread.created_at, datetime(2016, 4, 30, 11, 18, 25, 796000, tzinfo=timezone.utc))

    def test_thread_sorts_messages_oldest_first(self) -> None:
        raw = {
            "id": "3002",
            "parent_id": "4001",
            "name": "ordered",
            "applied_tags": [],
            "thread_metadata": {"create_timestamp": "2026-09-30T00:00:00+00:00"},
        }
        newer = parse_message(
            {
                "id": "1010",
                "author": {"id": "2010"},
                "type": 0,
                "content": "newer",
                "timestamp": "2026-09-30T02:00:00+00:00",
            }
        )
        older = parse_message(
            {
                "id": "1009",
                "author": {"id": "2009"},
                "type": 0,
                "content": "older",
                "timestamp": "2026-09-30T01:00:00+00:00",
            }
        )
        thread = parse_thread(raw, {}, messages=[newer, older])
        self.assertEqual([m.id for m in thread.messages], ["1009", "1010"])


class ConstantsTests(unittest.TestCase):
    def test_ai_categories_order(self) -> None:
        self.assertEqual(AI_CATEGORIES, ("answered_question", "made_proposal", "livened_up", "sharp_opinion", "celebrated", "thanked"))


if __name__ == "__main__":
    unittest.main()
