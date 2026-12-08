"""タスク 0016 の受け入れのテスト（Claude が書いた。実装担当は変えない）。会話が落ち着いたら読む（ADR 0015 判断2）。"""

import unittest
from datetime import datetime, timedelta, timezone

from neplector.conversations import pick_conversations
from neplector.models import Message

T0 = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)


def msg(message_id: str, minutes: float) -> Message:
    return Message(id=message_id, author_id="u1", author_is_bot=False, type=0, content="x",
                   created_at=T0 + timedelta(minutes=minutes), reply_to_id=None, reactions=(), has_attachments=False)


def ids(conversations):
    return [[m.id for m in c] for c in conversations]


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


class PickConversationsTests(unittest.TestCase):
    def test_nothing_unread(self) -> None:
        self.assertEqual(pick_conversations([], at(0)), [])

    def test_a_conversation_is_read_after_two_quiet_hours(self) -> None:
        messages = [msg("a", 0), msg("b", 10), msg("c", 30)]
        self.assertEqual(ids(pick_conversations(messages, at(30 + 119))), [])                 # まだ落ち着いていない
        self.assertEqual(ids(pick_conversations(messages, at(30 + 120))), [["a", "b", "c"]])   # ちょうど2時間で読む

    def test_a_two_hour_gap_splits_conversations(self) -> None:
        messages = [msg("a", 0), msg("b", 60), msg("c", 60 + 120), msg("d", 60 + 130)]   # b と c のあいだがちょうど2時間
        self.assertEqual(ids(pick_conversations(messages, at(200))), [["a", "b"]])          # 後ろの会話は、まだ続いている
        self.assertEqual(ids(pick_conversations(messages, at(60 + 130 + 120))), [["a", "b"], ["c", "d"]])

    def test_a_conversation_that_never_settles_is_read_after_24_hours(self) -> None:
        messages = [msg(f"m{i}", i * 60) for i in range(26)]                                # 1時間おきに26件（0〜25時間）
        picked = pick_conversations(messages, at(25 * 60 + 1))
        self.assertEqual(ids(picked), [[f"m{i}" for i in range(24)]])                       # 最初から24時間未満の発言まで
        self.assertEqual(ids(pick_conversations(messages[:23], at(23 * 60))), [])            # 23時間目：まだ読まない
        self.assertEqual(ids(pick_conversations(messages[:23], at(24 * 60))), [[f"m{i}" for i in range(23)]])   # 最初から24時間たった

    def test_a_long_burst_is_read_100_at_a_time(self) -> None:
        messages = [msg(f"m{i}", i * 0.5) for i in range(250)]                               # 30秒おきに250件
        picked = pick_conversations(messages, at(250 * 0.5))
        self.assertEqual([len(c) for c in picked], [100, 100])                               # 残りの50件は、まだ続いている
        self.assertEqual(picked[0][0].id, "m0")
        self.assertEqual(picked[1][0].id, "m100")
        self.assertEqual([len(c) for c in pick_conversations(messages[:100], at(50))], [100])   # ちょうど100件なら読む

    def test_settings_can_be_changed(self) -> None:
        messages = [msg("a", 0), msg("b", 40), msg("c", 50)]
        self.assertEqual(ids(pick_conversations(messages, at(80), gap=timedelta(minutes=30))), [["a"], ["b", "c"]])
        self.assertEqual(ids(pick_conversations(messages, at(55), span=timedelta(minutes=45))), [["a", "b"]])
        self.assertEqual(ids(pick_conversations(messages, at(55), max_messages=2)), [["a", "b"]])

    def test_input_order_does_not_matter(self) -> None:
        messages = [msg("b", 10), msg("a", 0)]
        self.assertEqual(ids(pick_conversations(messages, at(200))), [["a", "b"]])


if __name__ == "__main__":
    unittest.main()
