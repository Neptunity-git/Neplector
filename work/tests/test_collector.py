from __future__ import annotations

import unittest
from datetime import datetime, timezone

from neplector.collector import collect_forum_threads


UTC = timezone.utc


def _ts(value: str) -> str:
    return value


class FakeClient:
    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.forum_tags: dict[str, str] = {}
        self.active_threads: list[dict] = []
        self.archived_threads: list[dict] = []
        self.messages: dict[str, list[dict]] = {}
        self.reactors: dict[tuple[str, str, str], list[dict]] = {}

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    def get_forum_tags(self, forum_id: str) -> dict[str, str]:
        self._count("get_forum_tags")
        return dict(self.forum_tags)

    def list_active_threads(self, guild_id: str) -> list[dict]:
        self._count("list_active_threads")
        return list(self.active_threads)

    def list_archived_threads(self, forum_id: str):
        self._count("list_archived_threads")
        for item in self.archived_threads:
            yield item

    def iter_messages(self, channel_id: str):
        self._count(f"iter_messages:{channel_id}")
        for item in self.messages.get(channel_id, []):
            yield item

    def iter_reactors(self, channel_id: str, message_id: str, emoji: str):
        self._count(f"iter_reactors:{channel_id}:{message_id}:{emoji}")
        for item in self.reactors.get((channel_id, message_id, emoji), []):
            yield item


def _make_message(
    mid: str,
    author_id: str,
    content: str,
    created: datetime,
    is_bot: bool = False,
    mtype: int = 0,
    reactions: list[dict] | None = None,
    reply_to: str | None = None,
) -> dict:
    raw: dict = {
        "id": mid,
        "author": {"id": author_id, "bot": is_bot, "global_name": f"name-{author_id}"},
        "type": mtype,
        "content": content,
        "timestamp": created.isoformat(),
    }
    if reply_to is not None:
        raw["message_reference"] = {"message_id": reply_to}
    if reactions is not None:
        raw["reactions"] = reactions
    return raw


def _make_thread(
    tid: str,
    parent_id: str,
    name: str,
    created: datetime,
    applied_tags: list[str] | None = None,
    last_message_id: str | None = None,
) -> dict:
    raw: dict = {
        "id": tid,
        "parent_id": parent_id,
        "name": name,
        "thread_metadata": {"create_timestamp": created.isoformat()},
    }
    if applied_tags is not None:
        raw["applied_tags"] = applied_tags
    if last_message_id is not None:
        raw["last_message_id"] = last_message_id
    return raw


class CollectorTest(unittest.TestCase):
    def test_dedup_and_sort(self) -> None:
        client = FakeClient()
        client.forum_tags = {"t1": "tag-one", "t2": "tag-two"}

        t_old = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        t_mid = datetime(2026, 1, 2, 0, 0, tzinfo=UTC)
        t_new = datetime(2026, 1, 3, 0, 0, tzinfo=UTC)

        # active: A (old), B (mid)
        # archived: B (mid, duplicate), C (new)
        client.active_threads = [
            _make_thread("100", "forum", "A", t_old, ["t1"]),
            _make_thread("200", "forum", "B", t_mid, ["t2"]),
        ]
        client.archived_threads = [
            _make_thread("200", "forum", "B", t_mid, ["t2"]),
            _make_thread("300", "forum", "C", t_new, []),
        ]

        client.messages = {
            "100": [
                _make_message("1001", "u1", "old", t_old),
                _make_message("1002", "u2", "newer", t_mid),
            ],
            "200": [
                _make_message("2001", "u1", "b1", t_mid),
            ],
            "300": [
                _make_message("3001", "u3", "c1", t_new),
            ],
        }

        result = collect_forum_threads(client, "guild", "forum")
        self.assertEqual(len(result), 3)
        self.assertEqual([t.id for t in result], ["100", "200", "300"])
        self.assertEqual(result[0].tags, ("tag-one",))
        self.assertEqual(result[1].tags, ("tag-two",))
        self.assertEqual(result[2].tags, ())

        # messages sorted old -> new
        self.assertEqual([m.id for m in result[0].messages], ["1001", "1002"])

    def test_progress_is_reported_per_thread(self) -> None:
        client = FakeClient()
        t = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        client.active_threads = [
            _make_thread("100", "forum", "A", t),
            _make_thread("200", "forum", "B", t),
        ]
        client.archived_threads = []
        client.messages = {
            "100": [_make_message("1001", "u1", "x", t), _make_message("1002", "u2", "y", t)],
            "200": [_make_message("2001", "u1", "z", t)],
        }
        notes: list[str] = []
        collect_forum_threads(client, "guild", "forum", progress=notes.append)
        self.assertEqual(notes, ["スレッド 1/2: 発言 2件", "スレッド 2/2: 発言 1件"])

    def test_parent_filter(self) -> None:
        client = FakeClient()
        t = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        client.active_threads = [
            _make_thread("100", "other-forum", "X", t),
            _make_thread("200", "forum", "Y", t),
        ]
        client.archived_threads = []
        client.messages = {"200": []}

        result = collect_forum_threads(client, "guild", "forum")
        self.assertEqual([t.id for t in result], ["200"])

    def test_reactors(self) -> None:
        client = FakeClient()
        t = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        client.active_threads = [_make_thread("100", "forum", "A", t)]
        client.archived_threads = []

        msg = _make_message(
            "1001",
            "u1",
            "hello",
            t,
            reactions=[{"count": 3, "emoji": {"name": "👍"}}],
        )
        client.messages = {"100": [msg]}

        client.reactors = {
            ("100", "1001", "👍"): [
                {"id": "u2", "bot": False},
                {"id": "u3", "bot": False},
                {"id": "bot1", "bot": True},
            ]
        }

        result = collect_forum_threads(client, "guild", "forum")
        self.assertEqual(len(result), 1)
        thread = result[0]
        self.assertEqual(len(thread.messages), 1)
        m = thread.messages[0]
        self.assertEqual(len(m.reactions), 1)
        self.assertEqual(m.reactions[0].emoji, "👍")
        self.assertEqual(m.reactions[0].user_ids, ("u2", "u3"))

        # iter_reactors called once for this emoji
        self.assertEqual(client.calls.get("iter_reactors:100:1001:👍"), 1)

    def test_since_filter(self) -> None:
        client = FakeClient()
        t_old = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        t_new = datetime(2026, 1, 10, 0, 0, tzinfo=UTC)
        since = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)

        # Thread 100: created old, last_message old -> excluded
        # Thread 200: created old, last_message new -> included
        # Thread 300: created new -> included
        client.active_threads = [
            _make_thread("100", "forum", "A", t_old, last_message_id="1001"),
            _make_thread("200", "forum", "B", t_old, last_message_id="2001"),
            _make_thread("300", "forum", "C", t_new),
        ]
        client.archived_threads = []

        # last_message_id 1001 -> old, 2001 -> new
        # snowflake: ((int(id) >> 22) + 1420070400000) / 1000
        # We can just set messages and let parse_thread handle created_at from thread_metadata
        # For last_message_id, we need snowflake_to_datetime to return old/new
        # Let's use real snowflakes or just rely on the fact that we can't easily fake snowflake time.
        # Instead, let's use a simpler approach: the test should verify that iter_messages is NOT called for excluded threads.

        # To make last_message_id work with snowflake_to_datetime, we need valid snowflakes.
        # Let's generate them:
        # t_old = 2026-01-01 -> epoch ms = 1767225600000
        # snowflake = ((epoch_ms - 1420070400000) << 22)
        import time
        epoch_ms_old = int(t_old.timestamp() * 1000)
        epoch_ms_new = int(t_new.timestamp() * 1000)
        sf_old = str(((epoch_ms_old - 1420070400000) << 22))
        sf_new = str(((epoch_ms_new - 1420070400000) << 22))

        client.active_threads = [
            _make_thread("100", "forum", "A", t_old, last_message_id=sf_old),
            _make_thread("200", "forum", "B", t_old, last_message_id=sf_new),
            _make_thread("300", "forum", "C", t_new),
        ]

        client.messages = {
            "100": [_make_message("1001", "u1", "old", t_old)],
            "200": [_make_message("2001", "u1", "new", t_new)],
            "300": [_make_message("3001", "u1", "new", t_new)],
        }

        result = collect_forum_threads(client, "guild", "forum", since=since)
        self.assertEqual([t.id for t in result], ["200", "300"])

        # iter_messages should NOT be called for thread 100
        self.assertNotIn("iter_messages:100", client.calls)
        self.assertIn("iter_messages:200", client.calls)
        self.assertIn("iter_messages:300", client.calls)

    def test_no_last_message_id_not_excluded(self) -> None:
        client = FakeClient()
        t_old = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        since = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)

        # Thread 100: created old, no last_message_id -> not excluded
        client.active_threads = [_make_thread("100", "forum", "A", t_old)]
        client.archived_threads = []
        client.messages = {"100": [_make_message("1001", "u1", "old", t_old)]}

        result = collect_forum_threads(client, "guild", "forum", since=since)
        self.assertEqual([t.id for t in result], ["100"])
        self.assertIn("iter_messages:100", client.calls)


if __name__ == "__main__":
    unittest.main()
