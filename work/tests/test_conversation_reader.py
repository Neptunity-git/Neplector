"""タスク 0017 の受け入れのテスト（Claude が書いた。実装担当は変えない）。会話が落ち着いたら読む（ADR 0015 判断2）。"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.conversation_reader import ReadResult, read_conversations
from neplector.db import open_private, open_shared

UTC = timezone.utc
NOW = datetime(2026, 10, 1, 6, 0, tzinfo=UTC)


def add(private, shared, message_id, thread_id, author_id, hhmm, text, counted=1):
    created = f"2026-10-01T{hhmm}:00+00:00"
    with shared:
        shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES (?, ?, 'c1', ?, ?, NULL, ?, 0, 2)", (message_id, thread_id, author_id, created, counted))
    with private:
        shared.execute("INSERT INTO texts VALUES (?, ?, ?, ?, NULL)", (message_id, thread_id, created, text))


def reply(labels, topics=()):
    return json.dumps({"labels": labels, "topics": list(topics)}, ensure_ascii=False)


class FakeLLM:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.replies.pop(0)


class ReadConversationsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        p, s = self.private, self.shared
        # t1：00:00〜00:10 の会話と、3時間あとの 03:10〜03:20 の会話。どちらも落ち着いている
        add(p, s, "a1", "t1", "u1", "00:00", "カレーの作り方は？")
        add(p, s, "a2", "t1", "u2", "00:10", "玉ねぎを炒めるよ")
        add(p, s, "a3", "t1", "u1", "03:10", "ありがとう、できた")
        add(p, s, "a4", "t1", "u2", "03:20", "よかった")
        add(p, s, "x1", "t1", "bot", "03:30", "bot の知らせ", counted=0)     # 数えない発言は読まない
        # t2：04:30 の発言。まだ2時間たっていない
        add(p, s, "b1", "t2", "u3", "04:30", "映画みた？")

    def read(self, llm, now=NOW, **settings):
        return read_conversations(self.private, self.shared, llm, "model-x", now, set(), ("映画",), **settings)

    def rows(self, sql):
        return self.shared.execute(sql).fetchall()

    def cursors(self):
        return self.private.execute("SELECT thread_id, read_until FROM read_cursors ORDER BY thread_id").fetchall()

    def test_settled_conversations_are_read_one_by_one(self) -> None:
        llm = FakeLLM([
            reply([{"message": "m1", "label": "question"}, {"message": "m2", "label": "answer", "target_message": "m1"}],
                  [{"name": "料理", "evidence": ["m1", "m2"]}]),
            reply([{"message": "m1", "label": "question"},                                    # 文脈の発言の印は残らない
                   {"message": "m3", "label": "gratitude", "target_member": "メンバーB"}],
                  [{"name": "料理", "evidence": ["m1", "m3"]}]),
        ])
        result = self.read(llm)
        self.assertEqual(result, ReadResult(conversations=2, transcripts=2, failed=0, labels=3,
                                            oldest_unread=datetime(2026, 10, 1, 4, 30, tzinfo=UTC)))
        # 1つ目の会話：文脈なし。2つ目の会話：前の会話を文脈として渡し、m3 から後に印を付けてもらう
        self.assertIn("m1 から後の発言だけ", llm.prompts[0])
        self.assertNotIn("ありがとう、できた", llm.prompts[0])
        self.assertIn("m3 から後の発言だけ", llm.prompts[1])
        self.assertIn("カレーの作り方は？", llm.prompts[1])
        self.assertNotIn("bot の知らせ", llm.prompts[1])
        self.assertIn("すでにある話題：映画。", llm.prompts[0])
        self.assertIn("すでにある話題：映画、料理。", llm.prompts[1])                         # 新しい話題は次の会話に渡す
        # 読み取りは会話ごとに1つ。window_start・window_end は、その会話の最初と最後の発言の時刻。版は 2
        self.assertEqual(self.rows("SELECT reading_id, window_start, window_end, model, prompt_version, read_at FROM readings"), [
            (1, "2026-10-01T00:00:00+00:00", "2026-10-01T00:10:00+00:00", "model-x", "2", "2026-10-01T06:00:00+00:00"),
            (2, "2026-10-01T03:10:00+00:00", "2026-10-01T03:20:00+00:00", "model-x", "2", "2026-10-01T06:00:00+00:00"),
        ])
        self.assertEqual(self.rows("SELECT reading_id, message_id, label, target_user_id, target_message_id FROM labels ORDER BY reading_id, message_id"), [
            (1, "a1", "question", None, None), (1, "a2", "answer", None, "a1"), (2, "a3", "gratitude", "u2", None),
        ])
        self.assertEqual(self.rows("SELECT s.reading_id, sm.message_id FROM segment_messages sm JOIN segments s USING (segment_id) "
                                   "ORDER BY s.reading_id, sm.message_id"), [(1, "a1"), (1, "a2"), (2, "a3"), (2, "a4")])
        self.assertEqual(self.rows("SELECT message_id FROM topic_mentions ORDER BY message_id"), [("a1",), ("a2",), ("a3",)])
        self.assertEqual(self.cursors(), [("t1", "2026-10-01T03:20:00+00:00")])           # t2 はまだ読んでいない

    def test_nothing_new_means_no_ai_call(self) -> None:
        self.read(FakeLLM([reply([]), reply([])]))
        llm = FakeLLM([])
        result = self.read(llm, NOW + timedelta(minutes=20))            # t2 は 04:30 から1時間50分
        self.assertEqual(result, ReadResult(0, 0, 0, 0, datetime(2026, 10, 1, 4, 30, tzinfo=UTC)))
        self.assertEqual(llm.prompts, [])

    def test_later_messages_continue_from_the_cursor(self) -> None:
        self.read(FakeLLM([reply([]), reply([])]))
        add(self.private, self.shared, "a5", "t1", "u1", "06:10", "また作る")
        llm = FakeLLM([reply([{"message": "m5", "label": "wish"}]), reply([])])
        result = self.read(llm, datetime(2026, 10, 1, 8, 30, tzinfo=UTC))
        self.assertEqual((result.conversations, result.labels, result.oldest_unread), (2, 1, None))   # 全部読み終わった
        self.assertIn("m5 から後の発言だけ", llm.prompts[0])                                  # スレッドの ID の順（t1 → t2）
        self.assertIn("映画みた？", llm.prompts[1])
        self.assertEqual(self.cursors(), [("t1", "2026-10-01T06:10:00+00:00"), ("t2", "2026-10-01T04:30:00+00:00")])

    def test_unreadable_replies_are_counted_and_not_read_again(self) -> None:
        llm = FakeLLM(["だめ", "だめ", reply([])])
        result = self.read(llm)
        self.assertEqual((result.conversations, result.transcripts, result.failed), (2, 2, 1))
        self.assertEqual(self.rows("SELECT window_start FROM readings"), [("2026-10-01T03:10:00+00:00",)])   # 読めた会話だけ
        self.assertEqual(self.cursors(), [("t1", "2026-10-01T03:20:00+00:00")])           # 読めなかった会話も、読み直さない

    def test_settings_are_passed_through(self) -> None:
        llm = FakeLLM([reply([]), reply([]), reply([])])
        result = self.read(llm, gap=timedelta(hours=1))                                    # 1時間で落ち着いたとみなす：t2 も読む
        self.assertEqual((result.conversations, result.oldest_unread), (3, None))

    def test_context_is_limited(self) -> None:
        llm = FakeLLM([reply([]), reply([])])
        self.read(llm, context_messages=0)
        # 2つ目の会話の文脈は、スレッドの最初の発言（a1）だけ
        self.assertIn("カレーの作り方は？", llm.prompts[1])
        self.assertNotIn("玉ねぎを炒めるよ", llm.prompts[1])
        self.assertIn("m2 から後の発言だけ", llm.prompts[1])


if __name__ == "__main__":
    unittest.main()
