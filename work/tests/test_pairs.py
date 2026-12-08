"""同じ会話の組（ADR 0035 判断7・0048）のテスト。会話はすべて架空。"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.config import ConfigError, load_config
from neplector.conversation_reader import read_conversations
from neplector.db import open_private, open_shared
from neplector.pairs import link_pairs, pair_keys
from neplector.purge import delete_channel, delete_thread
from neplector.reply_reader import pending_messages
from neplector.thread_loader import load_threads

UTC = timezone.utc
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
CATEGORY_A, CATEGORY_B, CATEGORY_OTHER = "1001", "2001", "3001"
LINKED = ((CATEGORY_A, CATEGORY_B),)


def sf(moment: datetime) -> str:
    """その時刻に作られた Discord の ID。"""
    return str((int(moment.timestamp() * 1000) - 1420070400000) << 22)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


class PairsTestBase(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")

    def add_channel(self, created: datetime, name: str, category: str, kind: str = "text", guild: str = "g") -> str:
        channel_id = sf(created)
        with self.shared:
            self.shared.execute("INSERT INTO channels (channel_id, kind, name, guild_id, category_id) VALUES (?, ?, ?, ?, ?)",
                                (channel_id, kind, name, guild, category))
            if kind == "text":   # テキストチャンネルは、チャンネルそのものが1つのスレッド
                self.shared.execute("INSERT INTO threads (thread_id, channel_id, created_at, title) VALUES (?, ?, ?, ?)",
                                    (channel_id, channel_id, iso(created), name))
        return channel_id

    def add_thread(self, created: datetime, channel_id: str, title: str | None) -> str:
        thread_id = sf(created)
        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, created_at, title) VALUES (?, ?, ?, ?)",
                                (thread_id, channel_id, iso(created), title))
        return thread_id

    def add_message(self, thread_id: str, channel_id: str, author: str, created: datetime, text: str | None, counted: int = 1) -> str:
        message_id = sf(created)
        with self.shared:
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                                "VALUES (?, ?, ?, ?, ?, ?, 0, ?)", (message_id, thread_id, channel_id, author, iso(created), counted, len(text or "")))
            if text is not None:
                self.shared.execute("INSERT INTO texts VALUES (?, ?, ?, ?, NULL)", (message_id, thread_id, iso(created), text))
        return message_id

    def link(self, now: datetime = NOW) -> list[str]:
        return link_pairs(self.private, self.shared, LINKED, now)

    def pairs(self) -> list[tuple[str, str, str]]:
        return self.shared.execute("SELECT item_id, pair_id, kind FROM conversation_pairs ORDER BY item_id").fetchall()

    def cursors(self) -> dict[str, str]:
        return dict(self.private.execute("SELECT thread_id, read_until FROM read_cursors"))


class LinkChannelsTests(PairsTestBase):
    def test_same_names_in_the_linked_categories_become_one_pair(self) -> None:
        a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "雑談", CATEGORY_A)
        b = self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "雑談", CATEGORY_B, guild="h")
        self.add_channel(datetime(2026, 6, 1, tzinfo=UTC), "雑談", CATEGORY_OTHER)   # 組のカテゴリの外は、同じ名前でも組にしない
        self.assertEqual(self.link(), [])
        self.assertEqual(self.pairs(), sorted([(a, a, "channel"), (b, a, "channel")]))   # 組の ID は、先に作られたほう

    def test_once_linked_a_rename_keeps_the_pair(self) -> None:
        a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "雑談", CATEGORY_A)
        b = self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "雑談", CATEGORY_B)
        self.link()
        with self.shared:
            self.shared.execute("UPDATE channels SET name = '雑談部屋' WHERE channel_id = ?", (a,))
        self.assertEqual(self.link(), [])
        self.assertEqual(pair_keys(self.shared), {a: a, b: a})

    def test_different_kinds_are_not_linked(self) -> None:
        self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "作品", CATEGORY_A, kind="forum")
        self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "作品", CATEGORY_B, kind="text")
        self.link()
        self.assertEqual(self.pairs(), [])

    def test_missing_partner_is_told_once_after_the_grace_time(self) -> None:
        lonely = self.add_channel(NOW - timedelta(minutes=10), "告知", CATEGORY_A)
        self.assertEqual(self.link(), [])   # 相手は少し遅れてできるので、まだ知らせない
        later = NOW + timedelta(hours=1)
        notices = self.link(later)
        self.assertEqual(len(notices), 1)
        self.assertIn("#告知", notices[0])
        self.assertIn("見つかりません", notices[0])
        self.assertEqual(self.link(later + timedelta(minutes=30)), [])   # 2回目は知らせない
        self.assertNotIn(lonely, pair_keys(self.shared))

    def test_two_channels_with_the_same_name_are_not_guessed(self) -> None:
        self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "質問", CATEGORY_A)
        self.add_channel(datetime(2026, 5, 2, tzinfo=UTC), "質問", CATEGORY_A)
        self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "質問", CATEGORY_B)
        notices = self.link()
        self.assertEqual(self.pairs(), [])
        self.assertEqual(len(notices), 3)
        self.assertTrue(all("2つ以上" in notice for notice in notices))

    def test_channels_no_longer_read_are_skipped(self) -> None:
        a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "雑談", CATEGORY_A)
        self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "雑談", CATEGORY_B)
        with self.shared:
            self.shared.execute("UPDATE channels SET reading = 0 WHERE channel_id = ?", (a,))
        self.link()
        self.assertEqual(self.pairs(), [])


class CursorTests(PairsTestBase):
    def test_the_pair_is_read_again_from_when_the_second_channel_was_made(self) -> None:
        a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "雑談", CATEGORY_A)
        b = self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "雑談", CATEGORY_B)
        with self.private:
            self.private.executemany("INSERT INTO read_cursors VALUES (?, ?)",
                                     [(a, "2026-11-14T08:00:00+00:00"), (b, "2026-11-14T09:00:00+00:00")])
        self.link()
        self.assertEqual(self.cursors(), {a: "2026-11-09T00:00:00+00:00"})

    def test_an_earlier_cursor_is_kept(self) -> None:
        a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "雑談", CATEGORY_A)
        b = self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "雑談", CATEGORY_B)
        with self.private:
            self.private.execute("INSERT INTO read_cursors VALUES (?, ?)", (a, "2026-11-01T00:00:00+00:00"))   # まだ読んでいない分がある
        self.link()
        self.assertEqual(self.cursors(), {a: "2026-11-01T00:00:00+00:00"})

    def test_a_channel_never_read_is_read_from_its_start(self) -> None:
        a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "雑談", CATEGORY_A)
        b = self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "雑談", CATEGORY_B)
        with self.private:
            self.private.execute("INSERT INTO read_cursors VALUES (?, ?)", (b, "2026-11-14T09:00:00+00:00"))
        self.link()
        self.assertEqual(self.cursors(), {a: "2026-05-01T00:00:00+00:00"})

    def test_forum_channels_do_not_get_a_cursor(self) -> None:
        self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "作品", CATEGORY_A, kind="forum")
        self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "作品", CATEGORY_B, kind="forum")
        self.link()
        self.assertEqual(len(self.pairs()), 2)
        self.assertEqual(self.cursors(), {})


class LinkThreadsTests(PairsTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "作品", CATEGORY_A, kind="forum")
        self.b = self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "作品", CATEGORY_B, kind="forum")

    def test_threads_with_the_same_title_are_linked_by_closest_time(self) -> None:
        old_a = self.add_thread(datetime(2026, 11, 10, 0, 0, tzinfo=UTC), self.a, "進捗")
        new_a = self.add_thread(datetime(2026, 11, 12, 0, 0, tzinfo=UTC), self.a, "進捗")
        new_b = self.add_thread(datetime(2026, 11, 12, 0, 1, tzinfo=UTC), self.b, "進捗")
        old_b = self.add_thread(datetime(2026, 11, 10, 0, 1, tzinfo=UTC), self.b, "進捗")
        self.link()
        keys = pair_keys(self.shared)
        self.assertEqual(keys[new_b], new_a)
        self.assertEqual(keys[old_b], old_a)

    def test_threads_from_before_the_channel_pair_are_not_told(self) -> None:
        self.add_thread(datetime(2026, 8, 1, tzinfo=UTC), self.a, "昔の話")       # 同期の前。相手が無くて当たり前
        recent = self.add_thread(datetime(2026, 11, 13, tzinfo=UTC), self.a, "新しい話")
        notices = self.link()
        self.assertEqual(len(notices), 1)
        self.assertIn("新しい話", notices[0])
        self.assertNotIn(recent, pair_keys(self.shared))

    def test_threads_without_a_title_are_skipped(self) -> None:   # 持ち主が外れた人のスレッドは、題名を持たない
        self.add_thread(datetime(2026, 11, 13, tzinfo=UTC), self.a, None)
        self.assertEqual(self.link(), [])


class ReadingTests(PairsTestBase):
    """組になったチャンネルの発言は、時刻順に並べた1つの会話として読む。"""

    def setUp(self) -> None:
        super().setUp()
        self.a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "雑談", CATEGORY_A)
        self.b = self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "雑談", CATEGORY_B)
        at = datetime(2026, 11, 14, 1, 0, tzinfo=UTC)
        self.q = self.add_message(self.a, self.a, "u1", at, "この本おすすめある？")
        self.add_message(self.b, self.b, "hook", at + timedelta(seconds=2), None, counted=0)   # 相手のサーバーへの写し
        self.ans = self.add_message(self.b, self.b, "u2", at + timedelta(minutes=3), "冒険ものが好きならこれ")
        self.thanks = self.add_message(self.a, self.a, "u1", at + timedelta(minutes=5), "読んでみる")
        self.link()

    def test_the_loader_merges_the_pair(self) -> None:
        start = datetime(2026, 11, 14, 1, 4, tzinfo=UTC)   # 区切りの中には、片方のチャンネルの発言しか無い
        (thread,) = load_threads(self.private, self.shared, start, start + timedelta(hours=1))
        self.assertEqual(thread.id, self.a)
        self.assertEqual([m.id for m in thread.messages], [self.q, self.ans, self.thanks])

    def test_a_question_and_its_answer_are_read_together(self) -> None:
        prompts = []

        def llm(prompt):
            prompts.append(prompt)
            return json.dumps({"labels": [], "topics": []})

        result = read_conversations(self.private, self.shared, llm, "model-x", NOW, set())
        self.assertEqual(result.conversations, 1)
        self.assertEqual(len(prompts), 1)
        for text in ("この本おすすめある？", "冒険ものが好きならこれ", "読んでみる"):
            self.assertIn(text, prompts[0])
        self.assertEqual(self.cursors(), {self.a: iso(datetime(2026, 11, 14, 1, 5, tzinfo=UTC))})

    def test_reply_targets_are_read_per_pair(self) -> None:
        pending = pending_messages(self.shared, [self.a, self.b], "2026-11-01T00:00:00+00:00")
        self.assertEqual(list(pending), [self.a])
        self.assertEqual([message for message, _ in pending[self.a]], [self.q, self.ans, self.thanks])


class DeleteTests(PairsTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.a = self.add_channel(datetime(2026, 5, 1, tzinfo=UTC), "雑談", CATEGORY_A)
        self.b = self.add_channel(datetime(2026, 11, 9, tzinfo=UTC), "雑談", CATEGORY_B)
        self.link()

    def test_the_pair_cursor_stays_while_a_member_remains(self) -> None:
        delete_thread(self.private, self.shared, self.a)
        self.assertEqual(pair_keys(self.shared), {self.b: self.a})
        self.assertIn(self.a, self.cursors())
        delete_channel(self.private, self.shared, self.b)
        self.assertEqual(pair_keys(self.shared), {})
        self.assertEqual(self.cursors(), {})


class ConfigTests(unittest.TestCase):
    def load(self, extra: str):
        path = Path(tempfile.mkdtemp()) / "neplector.toml"
        path.write_text('guild_id = "1"\ncategory_ids = ["11", "12"]\n' + extra +
                        '\n[[servers]]\nguild_id = "2"\ncategory_ids = ["21"]\n', encoding="utf-8")
        return load_config(path)

    def test_pairs_of_categories(self) -> None:
        self.assertEqual(self.load('linked_categories = [["11", "21"]]').linked_categories, (("11", "21"),))
        self.assertEqual(self.load("").linked_categories, ())

    def test_wrong_pairs_are_refused(self) -> None:
        for wrong in ('linked_categories = ["11", "21"]', 'linked_categories = [["11", "21", "12"]]',
                      'linked_categories = [["11", "99"]]', 'linked_categories = [["11", "12"]]',
                      'linked_categories = [["11", "21"], ["12", "21"]]'):
            with self.subTest(wrong=wrong), self.assertRaises(ConfigError):
                self.load(wrong)


if __name__ == "__main__":
    unittest.main()
