import unittest
from dataclasses import replace
from datetime import datetime, timezone

from neplector.models import Thread, Message, Reaction
from neplector.preprocess import (
    OPTED_OUT_AUTHOR,
    filter_thread,
    assign_pseudonyms,
    clean_content,
)


def make_msg(
    id: str = "m1",
    author_id: str = "u1",
    author_is_bot: bool = False,
    type: int = 0,
    content: str = "hello",
    created_at: datetime | None = None,
    reply_to_id: str | None = None,
    reactions: tuple[Reaction, ...] = (),
    has_attachments: bool = False,
) -> Message:
    if created_at is None:
        created_at = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    return Message(
        id=id,
        author_id=author_id,
        author_is_bot=author_is_bot,
        type=type,
        content=content,
        created_at=created_at,
        reply_to_id=reply_to_id,
        reactions=reactions,
        has_attachments=has_attachments,
    )


def make_thread(messages: tuple[Message, ...] = ()) -> Thread:
    return Thread(
        id="t1",
        parent_id="p1",
        title="test thread",
        tags=("tag1",),
        created_at=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        messages=messages,
    )


class TestFilterThread(unittest.TestCase):
    def test_removes_bot_messages(self):
        bot_msg = make_msg(id="m1", author_id="bot1", author_is_bot=True, content="bot says hi")
        normal_msg = make_msg(id="m2", author_id="u1", content="normal")
        thread = make_thread((bot_msg, normal_msg))
        result = filter_thread(thread, frozenset())
        self.assertEqual(len(result.messages), 1)
        self.assertEqual(result.messages[0].id, "m2")

    def test_removes_non_zero_non_19_types(self):
        system_msg = make_msg(id="m1", author_id="u1", type=1, content="system msg")
        normal_msg = make_msg(id="m2", author_id="u1", type=0, content="normal")
        reply_msg = make_msg(id="m3", author_id="u1", type=19, content="reply")
        thread = make_thread((system_msg, normal_msg, reply_msg))
        result = filter_thread(thread, frozenset())
        ids = [m.id for m in result.messages]
        self.assertEqual(ids, ["m2", "m3"])

    def test_removes_whitespace_only_content(self):
        ws_msg = make_msg(id="m1", author_id="u1", content="   \n  ")
        normal_msg = make_msg(id="m2", author_id="u1", content="real content")
        thread = make_thread((ws_msg, normal_msg))
        result = filter_thread(thread, frozenset())
        self.assertEqual(len(result.messages), 1)
        self.assertEqual(result.messages[0].id, "m2")

    def test_opted_out_author_replaced(self):
        msg = replace(make_msg(id="m1", author_id="u1", content="secret"), author_name="Alice")
        thread = make_thread((msg,))
        result = filter_thread(thread, frozenset({"u1"}))
        self.assertEqual(len(result.messages), 1)
        m = result.messages[0]
        self.assertEqual(m.author_id, OPTED_OUT_AUTHOR)
        self.assertEqual(m.author_name, "")
        self.assertEqual(m.content, "[除外]")
        self.assertEqual(m.reactions, ())

    def test_reactions_filtered_for_opted_out(self):
        r = Reaction(emoji="👍", count=3, user_ids=("u1", "u2", "u3"))
        msg = make_msg(id="m1", author_id="u2", content="hi", reactions=(r,))
        thread = make_thread((msg,))
        result = filter_thread(thread, frozenset({"u1"}))
        m = result.messages[0]
        self.assertEqual(len(m.reactions), 1)
        self.assertEqual(m.reactions[0].user_ids, ("u2", "u3"))
        self.assertEqual(m.reactions[0].count, 2)

    def test_reactions_empty_user_ids_count_unchanged(self):
        r = Reaction(emoji="👍", count=5, user_ids=())
        msg = make_msg(id="m1", author_id="u1", content="hi", reactions=(r,))
        thread = make_thread((msg,))
        result = filter_thread(thread, frozenset())
        m = result.messages[0]
        self.assertEqual(m.reactions[0].user_ids, ())
        self.assertEqual(m.reactions[0].count, 5)

    def test_original_thread_not_modified(self):
        r = Reaction(emoji="👍", count=2, user_ids=("u1", "u2"))
        msg = make_msg(id="m1", author_id="u1", content="hi", reactions=(r,))
        thread = make_thread((msg,))
        original_msgs = thread.messages
        original_reactions = original_msgs[0].reactions
        result = filter_thread(thread, frozenset({"u1"}))
        # original should be unchanged
        self.assertEqual(thread.messages, original_msgs)
        self.assertEqual(thread.messages[0].reactions, original_reactions)
        self.assertEqual(thread.messages[0].author_id, "u1")
        self.assertEqual(thread.messages[0].content, "hi")


class TestAssignPseudonyms(unittest.TestCase):
    def test_basic_order(self):
        result = assign_pseudonyms(["u1", "u2", "u3"])
        self.assertEqual(result, {"u1": "メンバーA", "u2": "メンバーB", "u3": "メンバーC"})

    def test_duplicates_ignored(self):
        result = assign_pseudonyms(["u1", "u2", "u1", "u3"])
        self.assertEqual(result, {"u1": "メンバーA", "u2": "メンバーB", "u3": "メンバーC"})

    def test_27th_and_28th(self):
        ids = [f"u{i}" for i in range(28)]
        result = assign_pseudonyms(ids)
        self.assertEqual(result["u26"], "メンバーAA")
        self.assertEqual(result["u27"], "メンバーAB")

    def test_opted_out_not_included(self):
        result = assign_pseudonyms(["u1", OPTED_OUT_AUTHOR, "u2"])
        self.assertNotIn(OPTED_OUT_AUTHOR, result)
        self.assertEqual(result, {"u1": "メンバーA", "u2": "メンバーB"})


class TestCleanContent(unittest.TestCase):
    def test_mention_with_pseudonym(self):
        pseudonyms = {"123": "メンバーA"}
        result = clean_content("hello <@123> world", pseudonyms)
        self.assertEqual(result, "hello @メンバーA world")

    def test_mention_without_pseudonym(self):
        result = clean_content("hello <@123> world", {})
        self.assertEqual(result, "hello @(不明) world")

    def test_mention_with_bang(self):
        pseudonyms = {"123": "メンバーB"}
        result = clean_content("hi <@!123>", pseudonyms)
        self.assertEqual(result, "hi @メンバーB")

    def test_custom_emoji(self):
        result = clean_content("party <:party:456> end", {})
        self.assertEqual(result, "party :party: end")

    def test_animated_custom_emoji(self):
        result = clean_content("dance <a:dance:789> end", {})
        self.assertEqual(result, "dance :dance: end")

    def test_url_replaced(self):
        result = clean_content("see https://example.com/a?b=1 ok", {})
        self.assertEqual(result, "see <URL> ok")

    def test_http_url_replaced(self):
        result = clean_content("see http://example.com ok", {})
        self.assertEqual(result, "see <URL> ok")

    def test_whitespace_stripped(self):
        result = clean_content("  hello world  ", {})
        self.assertEqual(result, "hello world")

    def test_combined(self):
        pseudonyms = {"111": "メンバーA"}
        content = "  <@111> check https://x.com and <:ok:999>  "
        result = clean_content(content, pseudonyms)
        self.assertEqual(result, "@メンバーA check <URL> and :ok:")


if __name__ == "__main__":
    unittest.main()
