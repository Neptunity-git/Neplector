"""知らせで取りこぼした発言・スレッドを数える（ADR 0066 判断1・2）の受け入れのテスト。会話は架空。"""

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.missed_events import (CHANNELS_KEY, CHECKED_SEQ_KEY, EXCLUDED_KEY, LATE, MAX_PLACES, SETTLE, Missed,
                                     describe_missed, find_missed)
from neplector.private_state import get_state


class MissedEventsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        self.add_channel("100")                                   # テキストチャンネル
        self.add_channel("500", kind="forum")                     # フォーラム
        self.add_period("2026-12-07T09:00:00+00:00", "2026-12-07T11:00:00+00:00")

    # --- 架空の記録を作る ---

    def add_channel(self, channel_id: str, kind: str = "text", reading: int = 1) -> None:
        with self.shared:
            self.shared.execute("INSERT INTO channels (channel_id, kind, name, reading) VALUES (?, ?, ?, ?) "
                                "ON CONFLICT(channel_id) DO UPDATE SET reading = excluded.reading",
                                (channel_id, kind, "ch" + channel_id, reading))

    def add_period(self, started_at: str, ended_at: str) -> None:
        with self.shared:
            self.shared.execute("INSERT INTO listening_periods VALUES (?, ?)", (started_at, ended_at))

    def add_message(self, message_id: str, thread_id: str, channel_id: str, created_at: str, at: str, author: str = "u1",
                    kind: str = "message.create") -> None:
        """台帳に発言を足し、変更の記録に1行足す（記録した時刻 at）。"""
        with self.shared:
            self.shared.execute(
                "INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                "VALUES (?, ?, ?, ?, ?, 1, 0, 3)", (message_id, thread_id, channel_id, author, created_at))
            self.shared.execute("INSERT INTO changes (at, kind, message_id, thread_id, channel_id, user_id) VALUES (?, ?, ?, ?, ?, ?)",
                                (at, kind, message_id, thread_id, channel_id, author))

    def add_thread(self, thread_id: str, channel_id: str, created_at: str, at: str, owner: str = "u1") -> None:
        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at) VALUES (?, ?, ?, ?)",
                                (thread_id, channel_id, owner, created_at))
            self.shared.execute("INSERT INTO changes (at, kind, thread_id, channel_id, user_id) VALUES (?, 'thread.create', ?, ?, ?)",
                                (at, thread_id, channel_id, owner))

    def add_change(self, at: str, kind: str, message_id=None, thread_id=None, channel_id=None, user_id=None) -> None:
        with self.shared:
            self.shared.execute("INSERT INTO changes (at, kind, message_id, thread_id, channel_id, user_id) VALUES (?, ?, ?, ?, ?, ?)",
                                (at, kind, message_id, thread_id, channel_id, user_id))

    def baseline(self, excluded=()) -> None:
        """1回目の確認（覚えるだけ）。"""
        self.assertEqual(find_missed(self.private, self.shared, set(excluded)), [])

    # --- 定数 ---

    def test_constants(self) -> None:
        self.assertEqual(LATE, timedelta(minutes=2))
        self.assertEqual(SETTLE, timedelta(minutes=1))
        self.assertEqual(MAX_PLACES, 10)
        self.assertEqual((CHECKED_SEQ_KEY, CHANNELS_KEY, EXCLUDED_KEY), ("missed.checked_seq", "missed.channels", "missed.excluded"))

    # --- 1回目は覚えるだけ ---

    def test_first_check_only_remembers(self) -> None:
        self.add_message("1", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00")   # 遅れている
        self.assertEqual(find_missed(self.private, self.shared, {"u9", "u8"}), [])
        self.assertEqual(get_state(self.private, CHECKED_SEQ_KEY), "1")
        self.assertEqual(json.loads(get_state(self.private, CHANNELS_KEY)), ["100", "500"])
        self.assertEqual(json.loads(get_state(self.private, EXCLUDED_KEY)), ["u8", "u9"])
        self.assertEqual(find_missed(self.private, self.shared, set()), [])   # 覚えたところより前は、もう見ない

    def test_first_check_with_no_changes(self) -> None:
        self.baseline()
        self.assertEqual(get_state(self.private, CHECKED_SEQ_KEY), "0")
        self.add_message("1", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00")
        self.assertEqual(len(find_missed(self.private, self.shared, set())), 1)

    # --- 数えるもの ---

    def test_late_message_is_counted(self) -> None:
        self.baseline()
        self.add_message("1", "600", "500", "2026-12-07T10:00:00.250000+00:00", "2026-12-07T10:30:00.250000+00:00")
        self.assertEqual(find_missed(self.private, self.shared, set()),
                         [Missed("message.create", "500", "600", "1", timedelta(minutes=30))])
        self.assertEqual(get_state(self.private, CHECKED_SEQ_KEY), "1")

    def test_late_thread_is_counted(self) -> None:
        self.baseline()
        self.add_thread("600", "500", "2026-12-07T09:43:02+00:00", "2026-12-07T10:00:00+00:00")
        self.assertEqual(find_missed(self.private, self.shared, set()),
                         [Missed("thread.create", "500", "600", None, timedelta(minutes=16, seconds=58))])

    def test_in_seq_order(self) -> None:
        self.baseline()
        self.add_thread("600", "500", "2026-12-07T09:43:02+00:00", "2026-12-07T10:00:00+00:00")
        self.add_message("2", "600", "500", "2026-12-07T09:43:03+00:00", "2026-12-07T10:00:00+00:00")
        self.add_message("1", "100", "100", "2026-12-07T09:50:00+00:00", "2026-12-07T10:00:00+00:00")
        self.assertEqual([(m.kind, m.message_id) for m in find_missed(self.private, self.shared, set())],
                         [("thread.create", None), ("message.create", "2"), ("message.create", "1")])

    def test_each_change_is_counted_once(self) -> None:
        self.baseline()
        self.add_message("1", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00")
        self.assertEqual(len(find_missed(self.private, self.shared, set())), 1)
        self.assertEqual(find_missed(self.private, self.shared, set()), [])
        self.add_message("2", "100", "100", "2026-12-07T10:01:00+00:00", "2026-12-07T10:30:00+00:00")
        self.assertEqual([m.message_id for m in find_missed(self.private, self.shared, set())], ["2"])

    # --- 条件1：2分以上遅れた ---

    def test_recorded_quickly_is_not_counted(self) -> None:
        self.baseline()
        self.add_message("1", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:00:00.400000+00:00")   # 知らせで記録
        self.add_message("2", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:01:59+00:00")          # 2分より少し前
        self.add_message("3", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:02:00+00:00")          # ちょうど2分は数える
        self.assertEqual([m.message_id for m in find_missed(self.private, self.shared, set())], ["3"])

    # --- 条件2：知らせを受けていた期間の中（始まりから1分は除く） ---

    def test_only_inside_listening_periods(self) -> None:
        self.baseline()
        at = "2026-12-07T12:00:00+00:00"
        self.add_message("1", "100", "100", "2026-12-07T08:59:59+00:00", at)   # 期間の前（止まっていた）
        self.add_message("2", "100", "100", "2026-12-07T09:00:59+00:00", at)   # 始まりから1分のうち
        self.add_message("3", "100", "100", "2026-12-07T09:01:00+00:00", at)   # 始まりから、ちょうど1分
        self.add_message("4", "100", "100", "2026-12-07T11:00:00+00:00", at)   # 終わりちょうど
        self.add_message("5", "100", "100", "2026-12-07T11:00:01+00:00", at)   # 終わったあと
        self.assertEqual([m.message_id for m in find_missed(self.private, self.shared, set())], ["3", "4"])

    def test_any_period_counts(self) -> None:
        self.add_period("2026-12-07T13:00:00+00:00", "2026-12-07T14:00:00+00:00")
        self.baseline()
        self.add_message("1", "100", "100", "2026-12-07T12:00:00+00:00", "2026-12-07T15:00:00+00:00")   # 2つの期間のあいだ
        self.add_message("2", "100", "100", "2026-12-07T13:30:00+00:00", "2026-12-07T15:00:00+00:00")   # 2つめの期間
        self.assertEqual([m.message_id for m in find_missed(self.private, self.shared, set())], ["2"])

    # --- 条件3：前の確認で既に読んでいたチャンネル ---

    def test_newly_read_channel_is_not_counted_until_next_check(self) -> None:
        self.baseline()
        self.add_channel("200")   # 設定に足した。昔の発言がまとめて記録される
        self.add_message("1", "200", "200", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00")
        self.add_message("2", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00")
        self.assertEqual([m.message_id for m in find_missed(self.private, self.shared, set())], ["2"])
        self.assertEqual(json.loads(get_state(self.private, CHANNELS_KEY)), ["100", "200", "500"])
        self.add_message("3", "200", "200", "2026-12-07T10:05:00+00:00", "2026-12-07T11:00:00+00:00")   # 次の確認からは数える
        self.assertEqual([m.message_id for m in find_missed(self.private, self.shared, set())], ["3"])

    def test_channel_not_read_is_not_counted(self) -> None:
        self.add_channel("300", reading=0)
        self.baseline()
        self.add_message("1", "300", "300", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00")
        self.assertEqual(find_missed(self.private, self.shared, set()), [])

    def test_channel_stopped_after_previous_check_still_counts(self) -> None:
        self.baseline()
        self.add_channel("100", reading=0)   # 前の確認のときは読んでいた
        self.add_message("1", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00")
        self.assertEqual([m.message_id for m in find_missed(self.private, self.shared, set())], ["1"])
        self.assertEqual(json.loads(get_state(self.private, CHANNELS_KEY)), ["500"])

    # --- 条件4：前の確認で外していた人（戻った人の昔の発言）は数えない ---

    def test_readmitted_person_is_not_counted(self) -> None:
        self.baseline(excluded={"u9"})
        self.add_message("1", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00", author="u9")
        self.add_thread("600", "500", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00", owner="u9")
        self.add_message("2", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00", author="u1")
        self.assertEqual([m.message_id for m in find_missed(self.private, self.shared, set())], ["2"])
        self.assertEqual(json.loads(get_state(self.private, EXCLUDED_KEY)), [])

    def test_change_without_user_is_counted(self) -> None:
        self.baseline(excluded={"u9"})
        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at) VALUES "
                                "('600', '500', NULL, '2026-12-07T10:00:00+00:00')")
        self.add_change("2026-12-07T10:30:00+00:00", "thread.create", thread_id="600", channel_id="500")
        self.assertEqual([m.thread_id for m in find_missed(self.private, self.shared, set())], ["600"])

    # --- 見ないもの ---

    def test_other_kinds_are_ignored(self) -> None:
        self.baseline()
        self.add_message("1", "100", "100", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00", kind="message.update")
        self.add_change("2026-12-07T10:30:00+00:00", "reaction.add", message_id="1", thread_id="100", channel_id="100", user_id="u2")
        self.add_change("2026-12-07T10:30:00+00:00", "reply.set", message_id="1", thread_id="100", channel_id="100")
        self.assertEqual(find_missed(self.private, self.shared, set()), [])
        self.assertEqual(get_state(self.private, CHECKED_SEQ_KEY), "3")   # 見なかった行も、確かめ終わった

    def test_rows_no_longer_in_the_ledger_are_skipped(self) -> None:
        self.baseline()
        self.add_change("2026-12-07T10:30:00+00:00", "message.create", message_id="404", thread_id="100", channel_id="100", user_id="u1")
        self.add_change("2026-12-07T10:30:00+00:00", "thread.create", thread_id="404", channel_id="500", user_id="u1")
        self.assertEqual(find_missed(self.private, self.shared, set()), [])
        self.assertEqual(get_state(self.private, CHECKED_SEQ_KEY), "2")

    # --- 知らせの文 ---

    def test_describe_nothing(self) -> None:
        self.assertIsNone(describe_missed([]))

    def test_describe(self) -> None:
        missed = [
            Missed("thread.create", "500", "600", None, timedelta(minutes=16, seconds=58)),
            Missed("message.create", "500", "600", "1", timedelta(minutes=16, seconds=57)),
            Missed("message.create", "100", "100", "2", timedelta(minutes=3)),
            Missed("message.create", "500", "600", "3", timedelta(minutes=4)),
            Missed("message.create", "100", "100", "4", timedelta(days=2, minutes=30, seconds=59)),
        ]
        self.assertEqual(describe_missed(missed), (
            "⚠️",
            "知らせで取りこぼした記録がありました（1回の処理で、遅れて記録しました。ADR 0066）：発言 4件・スレッド 1件。"
            "いちばん長い遅れ 2910分。場所：チャンネル 500 のスレッド 600（3件）、チャンネル 100（2件）",
        ))

    def test_describe_limits_places(self) -> None:
        missed = [Missed("message.create", "100", str(1000 + n), str(n), timedelta(minutes=2)) for n in range(MAX_PLACES + 2)]
        icon, text = describe_missed(missed)
        self.assertEqual(icon, "⚠️")
        self.assertIn("発言 12件・スレッド 0件。いちばん長い遅れ 2分。", text)
        self.assertTrue(text.endswith("チャンネル 100 のスレッド 1009（1件）、ほか 2か所"), text)
        self.assertNotIn("1010", text)


if __name__ == "__main__":
    unittest.main()
