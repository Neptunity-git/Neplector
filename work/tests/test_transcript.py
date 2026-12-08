import unittest
from datetime import datetime, timezone

from neplector.models import Message, Reaction, Thread
from neplector.preprocess import OPTED_OUT_AUTHOR
from neplector.transcript import render_transcripts

UTC = timezone.utc


def make_message(
    id: str,
    author_id: str,
    content: str,
    created_at: datetime,
    reply_to_id: str | None = None,
    reactions: tuple[Reaction, ...] = (),
    author_is_bot: bool = False,
    type: int = 0,
) -> Message:
    return Message(
        id=id,
        author_id=author_id,
        author_is_bot=author_is_bot,
        type=type,
        content=content,
        created_at=created_at,
        reply_to_id=reply_to_id,
        reactions=reactions,
        has_attachments=False,
    )


class TestRenderTranscripts(unittest.TestCase):
    def test_empty_thread(self):
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(),
        )
        result = render_transcripts(thread, {})
        self.assertEqual(result, [])

    def test_header_and_message_format(self):
        # JST 10:03 = UTC 01:03
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="こんにちは",
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テストスレッド",
            tags=("質問", "ヘルプ"),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1,),
        )
        pseudonyms = {"u1": "メンバーA"}
        result = render_transcripts(thread, pseudonyms)
        self.assertEqual(len(result), 1)
        t = result[0]
        lines = t.text.split("\n")
        self.assertEqual(lines[0], "【スレッド】タイトル：テストスレッド／タグ：質問, ヘルプ")
        self.assertEqual(lines[1], "m1 メンバーA 10:03: こんにちは")
        self.assertEqual(t.local_to_message, {"m1": "100"})
        self.assertEqual(t.local_to_author, {"m1": "u1"})
        self.assertEqual(t.pseudonym_to_user, {"メンバーA": "u1"})

    def test_header_no_tags(self):
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="こんにちは",
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=(),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1,),
        )
        pseudonyms = {"u1": "メンバーA"}
        result = render_transcripts(thread, pseudonyms)
        self.assertEqual(len(result), 1)
        lines = result[0].text.split("\n")
        self.assertEqual(lines[0], "【スレッド】タイトル：テスト／タグ：なし")

    def test_reply_and_reactions(self):
        # JST 10:03, 10:05
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="質問です",
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        msg2 = make_message(
            id="101",
            author_id="u2",
            content="答えです",
            created_at=datetime(2026, 9, 30, 1, 5, tzinfo=UTC),
            reply_to_id="100",
            reactions=(
                Reaction(emoji="👍", count=2, user_ids=("u1", "u3")),
                Reaction(emoji="🎉", count=1, user_ids=("u1",)),
            ),
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1, msg2),
        )
        pseudonyms = {"u1": "メンバーA", "u2": "メンバーB"}
        result = render_transcripts(thread, pseudonyms)
        self.assertEqual(len(result), 1)
        lines = result[0].text.split("\n")
        self.assertEqual(lines[1], "m1 メンバーA 10:03: 質問です")
        self.assertEqual(lines[2], "m2 メンバーB 10:05 ↩m1 [👍2 🎉1]: 答えです")

    def test_reply_to_previous_section(self):
        # 2つのメッセージ、2番目が1番目に返信
        # max_chars を小さくして2つの Transcript に分割
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="質問です",
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        msg2 = make_message(
            id="101",
            author_id="u2",
            content="答えです",
            created_at=datetime(2026, 9, 30, 1, 5, tzinfo=UTC),
            reply_to_id="100",
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1, msg2),
        )
        pseudonyms = {"u1": "メンバーA", "u2": "メンバーB"}
        # max_chars を小さくして分割
        result = render_transcripts(thread, pseudonyms, max_chars=50)
        self.assertEqual(len(result), 2)
        # 2番目の Transcript で、返信先が前の区切りにある
        lines2 = result[1].text.split("\n")
        self.assertIn("↩(前)", lines2[1])

    def test_opted_out_message(self):
        # JST 10:03, 10:05, 10:07
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="質問です",
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        msg2 = make_message(
            id="101",
            author_id="u2",
            content="答えです",
            created_at=datetime(2026, 9, 30, 1, 5, tzinfo=UTC),
            reply_to_id="100",
        )
        msg3 = make_message(
            id="102",
            author_id=OPTED_OUT_AUTHOR,
            content="[除外]",
            created_at=datetime(2026, 9, 30, 1, 7, tzinfo=UTC),
            reply_to_id="101",
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1, msg2, msg3),
        )
        pseudonyms = {"u1": "メンバーA", "u2": "メンバーB"}
        result = render_transcripts(thread, pseudonyms)
        self.assertEqual(len(result), 1)
        lines = result[0].text.split("\n")
        self.assertEqual(lines[3], "m3 [除外] 10:07 ↩m2: [除外]")
        self.assertEqual(result[0].local_to_author, {"m1": "u1", "m2": "u2", "m3": OPTED_OUT_AUTHOR})
        # 除外された人は pseudonym_to_user に入らない
        self.assertEqual(result[0].pseudonym_to_user, {"メンバーA": "u1", "メンバーB": "u2"})

    def test_date_separator(self):
        # JST 9/30 23:50, 10/1 00:10
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="夜です",
            created_at=datetime(2026, 9, 30, 14, 50, tzinfo=UTC),  # JST 9/30 23:50
        )
        msg2 = make_message(
            id="101",
            author_id="u2",
            content="朝です",
            created_at=datetime(2026, 9, 30, 15, 10, tzinfo=UTC),  # JST 10/1 00:10
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1, msg2),
        )
        pseudonyms = {"u1": "メンバーA", "u2": "メンバーB"}
        result = render_transcripts(thread, pseudonyms)
        self.assertEqual(len(result), 1)
        lines = result[0].text.split("\n")
        self.assertEqual(lines[1], "m1 メンバーA 23:50: 夜です")
        self.assertEqual(lines[2], "--- 2026-10-01 ---")
        self.assertEqual(lines[3], "m2 メンバーB 00:10: 朝です")

    def test_newline_replacement_and_truncation(self):
        # 501文字以上の本文
        long_content = "あ" * 501
        msg1 = make_message(
            id="100",
            author_id="u1",
            content=long_content,
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1,),
        )
        pseudonyms = {"u1": "メンバーA"}
        result = render_transcripts(thread, pseudonyms)
        self.assertEqual(len(result), 1)
        lines = result[0].text.split("\n")
        # 本文は 500文字 + "…"
        expected_content = "あ" * 500 + "…"
        self.assertEqual(lines[1], f"m1 メンバーA 10:03: {expected_content}")

    def test_newline_replacement(self):
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="行1\n行2",
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1,),
        )
        pseudonyms = {"u1": "メンバーA"}
        result = render_transcripts(thread, pseudonyms)
        self.assertEqual(len(result), 1)
        lines = result[0].text.split("\n")
        self.assertEqual(lines[1], "m1 メンバーA 10:03: 行1⏎行2")

    def test_max_chars_splitting(self):
        # 3つのメッセージ、max_chars を小さくして分割
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="短い1",
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        msg2 = make_message(
            id="101",
            author_id="u2",
            content="短い2",
            created_at=datetime(2026, 9, 30, 1, 5, tzinfo=UTC),
        )
        msg3 = make_message(
            id="102",
            author_id="u3",
            content="短い3",
            created_at=datetime(2026, 9, 30, 1, 7, tzinfo=UTC),
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1, msg2, msg3),
        )
        pseudonyms = {"u1": "メンバーA", "u2": "メンバーB", "u3": "メンバーC"}
        # max_chars を小さくして分割
        result = render_transcripts(thread, pseudonyms, max_chars=60)
        self.assertGreater(len(result), 1)
        # 各 Transcript に見出し行がある
        for t in result:
            self.assertTrue(t.text.startswith("【スレッド】"))
        # ローカル番号が通し番号
        all_local_ids = []
        for t in result:
            for local_id in t.local_to_message:
                all_local_ids.append(local_id)
        self.assertEqual(all_local_ids, ["m1", "m2", "m3"])

    def test_single_long_message(self):
        # 1メッセージが max_chars を超える
        long_content = "あ" * 1000
        msg1 = make_message(
            id="100",
            author_id="u1",
            content=long_content,
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1,),
        )
        pseudonyms = {"u1": "メンバーA"}
        # max_chars を小さく
        result = render_transcripts(thread, pseudonyms, max_chars=100)
        self.assertEqual(len(result), 1)
        # そのメッセージだけで1区切り
        self.assertIn("m1", result[0].local_to_message)

    def test_pseudonym_to_user_only_in_segment(self):
        # 2つのメッセージ、2つの Transcript に分割
        msg1 = make_message(
            id="100",
            author_id="u1",
            content="短い1",
            created_at=datetime(2026, 9, 30, 1, 3, tzinfo=UTC),
        )
        msg2 = make_message(
            id="101",
            author_id="u2",
            content="短い2",
            created_at=datetime(2026, 9, 30, 1, 5, tzinfo=UTC),
        )
        thread = Thread(
            id="t1",
            parent_id="p1",
            title="テスト",
            tags=("tag1",),
            created_at=datetime(2026, 9, 30, 1, 0, tzinfo=UTC),
            messages=(msg1, msg2),
        )
        pseudonyms = {"u1": "メンバーA", "u2": "メンバーB"}
        result = render_transcripts(thread, pseudonyms, max_chars=50)
        self.assertEqual(len(result), 2)
        # 1番目の Transcript にはメンバーAだけ
        self.assertEqual(result[0].pseudonym_to_user, {"メンバーA": "u1"})
        # 2番目の Transcript にはメンバーBだけ
        self.assertEqual(result[1].pseudonym_to_user, {"メンバーB": "u2"})


if __name__ == "__main__":
    unittest.main()
