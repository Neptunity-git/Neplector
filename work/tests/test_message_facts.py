"""タスク 0023 の受け入れのテスト（Claude が書いた。実装担当は変えない）。発言から事実を読み出す（ADR 0014 判断1・ADR 0019 判断3）。架空の発言で確かめる。"""

import unittest
from datetime import datetime, timezone

from neplector.collector import _build_message
from neplector.models import Message, Poll, Reaction, find_links, parse_message

UTC = timezone.utc


def raw_message(**extra):
    raw = {"id": "m1", "type": 0, "content": "こんにちは", "timestamp": "2026-11-02T01:00:00+00:00",
           "author": {"id": "u1", "username": "alice"}, "attachments": [], "reactions": []}
    raw.update(extra)
    return raw


class ParseTests(unittest.TestCase):
    def test_plain_message_has_empty_facts(self) -> None:
        message = parse_message(raw_message())
        self.assertEqual((message.edited_at, message.pinned, message.sticker, message.forwarded), (None, False, False, False))
        self.assertEqual((message.attachment_kinds, message.mentions, message.links, message.poll), ((), (), (), None))

    def test_edited_and_pinned(self) -> None:
        message = parse_message(raw_message(edited_timestamp="2026-11-02T10:30:00.123000+09:00", pinned=True))
        self.assertEqual(message.edited_at, datetime(2026, 11, 2, 1, 30, 0, 123000, tzinfo=UTC))
        self.assertTrue(message.pinned)

    def test_sticker(self) -> None:
        self.assertTrue(parse_message(raw_message(content="", sticker_items=[{"id": "s1", "name": "wave"}])).sticker)
        self.assertFalse(parse_message(raw_message(sticker_items=[])).sticker)

    def test_reply_and_forward(self) -> None:
        reply = parse_message(raw_message(message_reference={"message_id": "m0", "channel_id": "c1"}))   # type が無いのは返信
        self.assertEqual((reply.reply_to_id, reply.forwarded), ("m0", False))
        reply = parse_message(raw_message(message_reference={"type": 0, "message_id": "m0"}))
        self.assertEqual((reply.reply_to_id, reply.forwarded), ("m0", False))
        forward = parse_message(raw_message(content="", message_reference={"type": 1, "message_id": "x9", "channel_id": "c8"},
                                            message_snapshots=[{"message": {"content": "転送された中身"}}]))
        self.assertEqual((forward.reply_to_id, forward.forwarded), (None, True))       # 転送は返信ではない
        self.assertEqual(forward.content, "")                                          # 転送された中身は取り込まない

    def test_attachment_kinds(self) -> None:
        attachments = [{"id": "a1", "filename": "cat.png", "content_type": "image/png"},
                       {"id": "a2", "filename": "clip.mp4", "content_type": "video/mp4"},
                       {"id": "a3", "filename": "voice.ogg", "content_type": "audio/ogg"},
                       {"id": "a4", "filename": "notes.pdf", "content_type": "application/pdf"},
                       {"id": "a5", "filename": "unknown"},
                       {"id": "a6", "filename": "dog.jpg", "content_type": "image/jpeg"}]
        message = parse_message(raw_message(attachments=attachments))
        self.assertEqual(message.attachment_kinds, ("image", "video", "audio", "other", "other", "image"))
        self.assertTrue(message.has_attachments)

    def test_mentions(self) -> None:
        message = parse_message(raw_message(mentions=[{"id": "u2", "username": "bob"}, {"id": 3, "username": "carol"}],
                                            mention_roles=["r1"], mention_everyone=True))
        self.assertEqual(message.mentions, (("user", "u2"), ("user", "3"), ("role", "r1"), ("everyone", "")))

    def test_links(self) -> None:
        message = parse_message(raw_message(content="見て https://example.com/a?b=1 と <https://Docs.example.org/x> と "
                                                    "[資料](https://example.net/y)。もう一度 https://example.com/a?b=1 。"
                                                    "http://old.example.jp/z, 終わり"))
        self.assertEqual(message.links, ("https://example.com/a?b=1", "https://Docs.example.org/x", "https://example.net/y",
                                         "http://old.example.jp/z"))

    def test_poll(self) -> None:
        poll = {"question": {"text": "いつ集まる？"},
                "answers": [{"answer_id": 1, "poll_media": {"text": "土曜 20時"}},
                            {"answer_id": 2, "poll_media": {"text": "日曜 14時", "emoji": {"name": "☀️"}}},
                            {"answer_id": 3, "poll_media": {"emoji": {"name": "🙅"}}}],
                "expiry": "2026-11-03T01:00:00+00:00", "allow_multiselect": True, "layout_type": 1}
        message = parse_message(raw_message(content="", poll=poll))
        self.assertEqual(message.poll, Poll(question="いつ集まる？", answers=((1, "土曜 20時"), (2, "日曜 14時"), (3, "")),
                                            expires_at=datetime(2026, 11, 3, 1, 0, tzinfo=UTC), multiselect=True,
                                             answer_emojis=((2, "☀️"), (3, "🙅"))))
        no_expiry = parse_message(raw_message(poll={"question": {"text": "?"}, "answers": [], "expiry": None}))
        self.assertEqual(no_expiry.poll, Poll(question="?", answers=(), expires_at=None, multiselect=False))


class FindLinksTests(unittest.TestCase):
    def test_trailing_punctuation_and_brackets(self) -> None:
        self.assertEqual(find_links("(https://a.example/p) と https://b.example/q! と https://c.example/r'"),
                         ("https://a.example/p", "https://b.example/q", "https://c.example/r"))
        self.assertEqual(find_links("リンクなし ftp://x.example"), ())


class FakeClient:
    def iter_reactors(self, channel_id, message_id, emoji):
        return [{"id": "u7"}, {"id": "u8"}]


class CollectorTests(unittest.TestCase):
    def test_reactors_keep_the_new_facts(self) -> None:          # リアクションの人を足しても、ほかの事実が消えない
        raw = raw_message(pinned=True, mentions=[{"id": "u2"}], content="https://example.com",
                          reactions=[{"emoji": {"id": None, "name": "👍"}, "count": 2}])
        message = _build_message(FakeClient(), "c1", raw)
        self.assertEqual(message.reactions, (Reaction(emoji="👍", count=2, user_ids=("u7", "u8")),))
        self.assertTrue(message.pinned)
        self.assertEqual((message.mentions, message.links), ((("user", "u2"),), ("https://example.com",)))

    def test_poll_voters_are_asked_per_answer(self) -> None:      # 票は発言には入っていないので、選択肢ごとに問い合わせる
        class PollClient:
            def __init__(self):
                self.asked = []

            def iter_poll_voters(self, channel_id, message_id, answer_id):
                self.asked.append((channel_id, message_id, answer_id))
                return {1: [{"id": "u2"}, {"id": "b1", "bot": True}], 2: [{"id": "u2"}, {"id": "u3"}]}[answer_id]

        client = PollClient()
        raw = raw_message(content="", poll={"question": {"text": "どっち？"}, "allow_multiselect": True,
                                            "answers": [{"answer_id": 1, "poll_media": {"text": "A"}},
                                                        {"answer_id": 2, "poll_media": {"text": "B"}}]})
        message = _build_message(client, "c1", raw)
        self.assertEqual(client.asked, [("c1", "m1", 1), ("c1", "m1", 2)])
        self.assertEqual(message.poll.votes, ((1, "u2"), (2, "u2"), (2, "u3")))      # bot の票は入れない
        self.assertEqual(message.poll.answers, ((1, "A"), (2, "B")))

    def test_old_constructor_still_works(self) -> None:          # 既存のテストやコードの作り方（新しい欄を渡さない）
        message = Message(id="m1", author_id="u1", author_is_bot=False, type=0, content="x",
                          created_at=datetime(2026, 11, 2, tzinfo=UTC), reply_to_id=None, reactions=(), has_attachments=False)
        self.assertEqual((message.links, message.poll, message.forwarded), ((), None, False))


if __name__ == "__main__":
    unittest.main()
