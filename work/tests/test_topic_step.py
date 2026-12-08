"""タスク 0011 の受け入れのテスト（Claude が書いた。実装担当は変えない）。"""

import json
import tempfile
import unittest
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.topic_step import refresh_topic_names


def add_mentions(shared, reading_id, mentions):
    """読み取りを1つ足し、(話題の名前, 発言 ID) の並びを、1つのまとまりの話題として入れる。"""
    with shared:
        shared.execute("INSERT INTO readings VALUES (?, 'a', 'b', 'm', '1', 'c')", (reading_id,))
        segment_id = shared.execute("INSERT INTO segments (reading_id, mood) VALUES (?, NULL)", (reading_id,)).lastrowid
        for message_id in dict.fromkeys(m for _, m in mentions):
            shared.execute("INSERT INTO segment_messages VALUES (?, ?)", (segment_id, message_id))
        for name, message_id in mentions:
            shared.execute("INSERT INTO topic_mentions VALUES (?, ?, ?)", (segment_id, name, message_id))


class FakeLLM:
    def __init__(self, reply: str) -> None:
        self.reply, self.prompts = reply, []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.reply


class RefreshTopicNamesTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        add_mentions(self.shared, 1, [("料理作り", "m1"), ("料理", "m2"), ("料理", "m3"), ("映画", "m4"), ("日常のこと", "m5")])

    def names(self) -> list:
        return self.shared.execute("SELECT raw_name, name FROM topic_names ORDER BY raw_name").fetchall()

    def checked(self) -> list:
        return sorted(row[0] for row in self.private.execute("SELECT name FROM topic_checked"))

    def aliases(self):
        row = self.private.execute("SELECT value FROM state WHERE key = 'topic_aliases'").fetchone()
        return json.loads(row[0]) if row else None

    def test_first_run_asks_the_ai_and_writes_the_names(self) -> None:
        llm = FakeLLM('{"groups": [{"name": "料理", "members": ["料理作り", "料理"]}]}')
        self.assertTrue(refresh_topic_names(self.private, self.shared, llm))
        self.assertEqual(len(llm.prompts), 1)
        self.assertIn("料理作り（1件）", llm.prompts[0])            # 名前と件数だけを渡す
        self.assertIn("日常の雑談（1件）", llm.prompts[0])          # 「日常」の名前は、まとめてから渡す
        self.assertEqual(self.aliases(), {"料理作り": "料理"})
        self.assertEqual(self.checked(), ["料理", "日常の雑談", "映画"])   # まとめた後の名前
        self.assertEqual(self.names(), [("料理", "料理"), ("料理作り", "料理"), ("日常のこと", "日常の雑談"), ("映画", "映画")])

    def test_no_new_names_means_no_ai_call(self) -> None:
        refresh_topic_names(self.private, self.shared, FakeLLM('{"groups": [{"name": "料理", "members": ["料理作り", "料理"]}]}'))
        add_mentions(self.shared, 2, [("料理作り", "m6")])           # 前に見た名前だけ
        llm = FakeLLM("呼ばれないはず")
        self.assertFalse(refresh_topic_names(self.private, self.shared, llm))
        self.assertEqual(llm.prompts, [])
        self.assertEqual(self.aliases(), {"料理作り": "料理"})

    def test_a_new_name_asks_again_and_keeps_old_aliases(self) -> None:
        refresh_topic_names(self.private, self.shared, FakeLLM('{"groups": [{"name": "料理", "members": ["料理作り", "料理"]}]}'))
        add_mentions(self.shared, 2, [("映画鑑賞", "m6")])
        llm = FakeLLM('{"groups": [{"name": "映画", "members": ["映画鑑賞", "映画"]}]}')
        self.assertTrue(refresh_topic_names(self.private, self.shared, llm))
        self.assertEqual(self.aliases(), {"料理作り": "料理", "映画鑑賞": "映画"})
        self.assertEqual(self.checked(), ["料理", "日常の雑談", "映画"])
        self.assertIn(("映画鑑賞", "映画"), self.names())

    def test_a_broken_reply_keeps_the_old_table(self) -> None:
        self.assertTrue(refresh_topic_names(self.private, self.shared, FakeLLM("壊れた返事")))
        self.assertEqual(self.aliases(), {})
        self.assertEqual(self.names(), [("料理", "料理"), ("料理作り", "料理作り"), ("日常のこと", "日常の雑談"), ("映画", "映画")])

    def test_only_one_name_needs_no_ai(self) -> None:
        directory = Path(tempfile.mkdtemp())
        private, shared = open_private(directory / "p.db"), open_shared(directory / "s.db")
        add_mentions(shared, 1, [("料理", "m1")])
        llm = FakeLLM("呼ばれないはず")
        self.assertFalse(refresh_topic_names(private, shared, llm))
        self.assertEqual(shared.execute("SELECT * FROM topic_names").fetchall(), [("料理", "料理")])


if __name__ == "__main__":
    unittest.main()
