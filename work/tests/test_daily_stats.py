"""日ごとの集計。タスク 0014 で、印の数を daily_labels に分けた（Claude が書き直した受け入れのテスト。実装担当は変えない）。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path

from neplector.db import open_shared
from neplector.daily_stats import rebuild_daily_stats

JST = timezone(timedelta(hours=9))


def add_message(s, message_id, author_id, created_at, reply_to_id=None, counted=1):
    s.execute(
        "INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, "
        "reply_to_id, counted, has_attachments, length) VALUES (?,?,?,?,?,?,?,?,?)",
        (message_id, "t1", "c1", author_id, created_at, reply_to_id, counted, 0, 10))


def add_reaction(s, message_id, emoji, user_id):
    s.execute("INSERT INTO reactions (message_id, emoji, user_id) VALUES (?,?,?)",
              (message_id, emoji, user_id))


def add_reading(s, reading_id, window_start, window_end, model, prompt_version, read_at):
    s.execute(
        "INSERT INTO readings (reading_id, window_start, window_end, model, prompt_version, read_at) "
        "VALUES (?,?,?,?,?,?)",
        (reading_id, window_start, window_end, model, prompt_version, read_at))


def add_segment(s, segment_id, reading_id, mood):
    s.execute("INSERT INTO segments (segment_id, reading_id, mood) VALUES (?,?,?)",
              (segment_id, reading_id, mood))


def add_segment_message(s, segment_id, message_id):
    s.execute("INSERT INTO segment_messages (segment_id, message_id) VALUES (?,?)",
              (segment_id, message_id))


def add_label(s, reading_id, message_id, label):
    s.execute(
        "INSERT INTO labels (reading_id, message_id, label, target_user_id, target_message_id, reason) "
        "VALUES (?,?,?,?,?,?)",
        (reading_id, message_id, label, None, None, ""))


def stats_rows(s):
    return s.execute(
        "SELECT day, user_id, messages, replies_sent, replies_received, reactions_given, "
        "reactions_received FROM daily_stats ORDER BY day, user_id").fetchall()


def label_rows(s):
    return s.execute("SELECT day, user_id, label, count FROM daily_labels ORDER BY day, user_id, label").fetchall()


class TestRebuildDailyStats(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.shared = open_shared(Path(self._tmp.name) / "shared.db")
        self.addCleanup(self.shared.close)

    def test_full_rebuild(self):
        s = self.shared
        add_message(s, "a1", "u1", "2026-10-01T14:30:00+00:00")
        add_message(s, "a2", "u2", "2026-10-01T15:30:00+00:00", reply_to_id="a1")
        add_message(s, "a3", "u1", "2026-10-01T16:00:00+00:00", reply_to_id="a1")
        add_message(s, "a4", "b1", "2026-10-01T16:10:00+00:00", counted=0)
        add_message(s, "a5", "u2", "2026-10-01T16:20:00+00:00", reply_to_id="a4")
        add_reaction(s, "a1", "👍", "u2")
        add_reaction(s, "a1", "👍", "u1")
        add_reaction(s, "a4", "🎉", "u1")
        add_reaction(s, "a2", "😂", "u1")
        add_reading(s, 1, "2026-10-01T00:00:00+00:00", "2026-10-01T01:00:00+00:00",
                    "m", "1", "2026-10-01T01:00:00+00:00")
        add_segment(s, 10, 1, "calm")
        add_segment_message(s, 10, "a1")
        add_segment_message(s, 10, "a2")
        add_label(s, 1, "a1", "question")
        add_label(s, 1, "a2", "answer")
        add_label(s, 1, "a2", "gratitude")

        add_label(s, 1, "a2", "new_kind")          # どんな印の名前でも数える（印の種類は表の形に関係しない）

        rebuild_daily_stats(s, JST)

        self.assertEqual(stats_rows(s), [
            ("2026-10-01", "u1", 1, 0, 0, 0, 1),
            ("2026-10-01", "u2", 0, 0, 0, 1, 0),
            ("2026-10-02", "u1", 1, 0, 1, 2, 0),
            ("2026-10-02", "u2", 2, 1, 0, 0, 1),
        ])
        self.assertEqual(label_rows(s), [
            ("2026-10-01", "u1", "question", 1),
            ("2026-10-02", "u2", "answer", 1),
            ("2026-10-02", "u2", "gratitude", 1),
            ("2026-10-02", "u2", "new_kind", 1),
        ])

    def test_counts_add_up(self):
        s = self.shared
        add_message(s, "a1", "u1", "2026-10-01T01:00:00+00:00")
        add_message(s, "a2", "u1", "2026-10-01T02:00:00+00:00")
        add_reading(s, 1, "2026-10-01T00:00:00+00:00", "2026-10-01T03:00:00+00:00",
                    "m", "2", "2026-10-01T03:00:00+00:00")
        add_segment(s, 10, 1, None)
        add_segment_message(s, 10, "a1")
        add_segment_message(s, 10, "a2")
        add_label(s, 1, "a1", "humor")
        add_label(s, 1, "a2", "humor")
        rebuild_daily_stats(s, JST)
        self.assertEqual(label_rows(s), [("2026-10-01", "u1", "humor", 2)])

    def test_reread_counts_only_last_reading(self):
        s = self.shared
        add_message(s, "a1", "u1", "2026-10-01T14:30:00+00:00")
        add_message(s, "a2", "u2", "2026-10-01T15:30:00+00:00", reply_to_id="a1")
        add_message(s, "a3", "u1", "2026-10-01T16:00:00+00:00", reply_to_id="a1")
        add_message(s, "a4", "b1", "2026-10-01T16:10:00+00:00", counted=0)
        add_message(s, "a5", "u2", "2026-10-01T16:20:00+00:00", reply_to_id="a4")
        add_reaction(s, "a1", "👍", "u2")
        add_reaction(s, "a1", "👍", "u1")
        add_reaction(s, "a4", "🎉", "u1")
        add_reaction(s, "a2", "😂", "u1")
        add_reading(s, 1, "2026-10-01T00:00:00+00:00", "2026-10-01T01:00:00+00:00",
                    "m", "1", "2026-10-01T01:00:00+00:00")
        add_segment(s, 10, 1, "calm")
        add_segment_message(s, 10, "a1")
        add_segment_message(s, 10, "a2")
        add_label(s, 1, "a1", "question")
        add_label(s, 1, "a2", "answer")
        add_label(s, 1, "a2", "gratitude")

        # 同じ発言 a2 を、新しい読み取り（reading 2 / segment 20）で読み直す
        add_reading(s, 2, "2026-10-01T00:00:00+00:00", "2026-10-01T01:00:00+00:00",
                    "m", "2", "2026-10-01T02:00:00+00:00")
        add_segment(s, 20, 2, "lively")
        add_segment_message(s, 20, "a2")
        add_label(s, 2, "a2", "humor")

        rebuild_daily_stats(s, JST)

        # a2 の印は最後の読み取り（humor）だけ。answer・gratitude は消える
        self.assertEqual(label_rows(s), [
            ("2026-10-01", "u1", "question", 1),
            ("2026-10-02", "u2", "humor", 1),
        ])

    def test_days_only_rebuilds_given_days(self):
        s = self.shared
        add_message(s, "a1", "u1", "2026-10-01T14:30:00+00:00")
        add_message(s, "a2", "u2", "2026-10-01T15:30:00+00:00", reply_to_id="a1")
        add_message(s, "a3", "u1", "2026-10-01T16:00:00+00:00", reply_to_id="a1")
        add_message(s, "a4", "b1", "2026-10-01T16:10:00+00:00", counted=0)
        add_message(s, "a5", "u2", "2026-10-01T16:20:00+00:00", reply_to_id="a4")
        add_reaction(s, "a1", "👍", "u2")
        add_reaction(s, "a1", "👍", "u1")
        add_reaction(s, "a4", "🎉", "u1")
        add_reaction(s, "a2", "😂", "u1")
        add_reading(s, 1, "2026-10-01T00:00:00+00:00", "2026-10-01T01:00:00+00:00",
                    "m", "1", "2026-10-01T01:00:00+00:00")
        add_segment(s, 10, 1, "calm")
        add_segment_message(s, 10, "a1")
        add_segment_message(s, 10, "a2")
        add_label(s, 1, "a1", "question")
        add_label(s, 1, "a2", "answer")
        add_label(s, 1, "a2", "gratitude")

        rebuild_daily_stats(s, JST)

        # 全部を作り直したあと、10/01 に手動の行を入れる
        s.execute(
            "INSERT INTO daily_stats (day, user_id, messages) VALUES ('2026-10-01', 'u9', 5)")
        s.execute("INSERT INTO daily_labels (day, user_id, label, count) VALUES ('2026-10-01', 'u9', 'humor', 3)")
        # a2 の gratitude を消す（10/02 の u2 の gratitude の行が無くなる）
        s.execute("DELETE FROM labels WHERE message_id = 'a2' AND label = 'gratitude'")
        # a5 を消す（10/02 の u2 の messages が 2 → 1 になる）
        s.execute("DELETE FROM messages WHERE message_id = 'a5'")

        # 10/02 だけ作り直す
        rebuild_daily_stats(s, JST, days=["2026-10-02"])

        # 10/01 の行（u1・u2・u9）はそのまま、10/02 は作り直される
        self.assertEqual(stats_rows(s), [
            ("2026-10-01", "u1", 1, 0, 0, 0, 1),
            ("2026-10-01", "u2", 0, 0, 0, 1, 0),
            ("2026-10-01", "u9", 5, 0, 0, 0, 0),
            ("2026-10-02", "u1", 1, 0, 1, 2, 0),
            ("2026-10-02", "u2", 1, 1, 0, 0, 1),
        ])
        self.assertEqual(label_rows(s), [
            ("2026-10-01", "u1", "question", 1),
            ("2026-10-01", "u9", "humor", 3),
            ("2026-10-02", "u2", "answer", 1),
        ])


if __name__ == "__main__":
    unittest.main()
