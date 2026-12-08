"""発言とスレッドの知らせの記録と、変更の記録（ADR 0030 の即時・ADR 0036）。架空の会話で確かめる。"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.changes import prune_changes
from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event
from neplector.ledger import save_threads
from neplector.models import Message, Reaction, Thread, parse_message
from neplector.purge import delete_messages, delete_thread, forget_old_deleted, purge_user
from neplector.reaction_times import settle_pending_reactions

UTC = timezone.utc
T0 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
GUILD, CHANNEL, FORUM, OTHER = "g1", "1000000000000000000", "2000000000000000000", "3000000000000000000"


def raw_message(message_id="m1", channel_id=CHANNEL, author="u1", content="今日の予定は？", guild_id=GUILD, **extra):
    return {"id": message_id, "channel_id": channel_id, "guild_id": guild_id, "author": {"id": author, "username": "架空の人"},
            "content": content, "timestamp": T0.isoformat(), "type": 0, "attachments": [], **extra}


def raw_thread(thread_id="t1", parent_id=FORUM, owner="u1", name="架空の相談", guild_id=GUILD):
    return {"id": thread_id, "parent_id": parent_id, "owner_id": owner, "name": name, "guild_id": guild_id,
            "thread_metadata": {"create_timestamp": T0.isoformat()}}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")

    def send(self, kind, data, at=T0, excluded=frozenset()):
        handle_event(self.private, self.shared, kind, data, at, guild_id=GUILD, tracked=set(), excluded=set(excluded), last_alive=None,
                     event_users=lambda event_id: [], channel_ids=(CHANNEL,), forum_ids=(FORUM,))

    def text(self, message_id="m1"):
        row = self.shared.execute("SELECT content FROM texts WHERE message_id = ?", (message_id,)).fetchone()
        return row[0] if row else None

    def changes(self):
        return self.shared.execute("SELECT kind, message_id, thread_id, user_id, emoji, counted FROM changes ORDER BY seq").fetchall()

    def kinds(self):
        return [row[0] for row in self.changes()]

    def count(self, table):
        return self.shared.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class OnlyChosenChannelsTests(Base):                                 # 知らせは bot が見える全チャンネルから届く。選んだ所のほかは何も残さない
    def assert_nothing_recorded(self):
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM texts").fetchone()[0], 0)
        for table in ("messages", "threads", "changes"):
            self.assertEqual(self.count(table), 0, table)

    def test_a_channel_not_chosen_leaves_nothing(self) -> None:
        self.send("MESSAGE_CREATE", raw_message(channel_id=OTHER))
        self.assert_nothing_recorded()

    def test_a_thread_in_a_channel_not_chosen_leaves_nothing(self) -> None:
        self.send("THREAD_CREATE", raw_thread(thread_id="t9", parent_id=OTHER))
        self.send("MESSAGE_CREATE", raw_message(channel_id="t9"))
        self.send("GUILD_CREATE", {"id": GUILD, "threads": [raw_thread(thread_id="t8", parent_id=OTHER)]})
        self.send("THREAD_LIST_SYNC", {"guild_id": GUILD, "threads": [raw_thread(thread_id="t7", parent_id=OTHER)]})
        self.send("THREAD_UPDATE", raw_thread(thread_id="t6", parent_id=OTHER))
        self.assert_nothing_recorded()

    def test_another_server_and_direct_messages_leave_nothing(self) -> None:
        self.send("MESSAGE_CREATE", raw_message(guild_id="g9"))
        self.send("THREAD_CREATE", raw_thread(guild_id="g9"))
        message = raw_message()
        del message["guild_id"]
        self.send("MESSAGE_CREATE", message)
        self.assert_nothing_recorded()

    def test_a_channel_removed_from_the_settings_stops_recording(self) -> None:
        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, created_at) VALUES ('t5', ?, ?)", (OTHER, T0.isoformat()))
        self.send("MESSAGE_CREATE", raw_message(channel_id="t5"))
        self.assertEqual(self.count("messages"), 0)
        self.assertIsNone(self.text())

    def test_an_unknown_thread_is_left_to_the_next_fetch(self) -> None:
        self.send("MESSAGE_CREATE", raw_message(channel_id="t404"))
        self.assert_nothing_recorded()


class RecordingTests(Base):
    def test_a_new_message_is_recorded_at_once(self) -> None:
        self.send("MESSAGE_CREATE", raw_message(message_reference={"message_id": "m0"}))
        self.assertEqual(self.text(), "今日の予定は？")
        self.assertEqual(self.shared.execute("SELECT thread_id, channel_id, author_id, reply_to_id, counted FROM messages").fetchall(),
                         [(CHANNEL, CHANNEL, "u1", "m0", 1)])
        self.assertEqual(self.changes(), [("thread.create", None, CHANNEL, None, None, None),
                                          ("message.create", "m1", CHANNEL, "u1", None, 1),
                                          ("reply.set", "m1", CHANNEL, "u1", None, None)])

    def test_an_excluded_person_leaves_nothing(self) -> None:
        self.send("MESSAGE_CREATE", raw_message(author="u9"), excluded={"u9"})
        self.assertIsNone(self.text())
        self.assertEqual(self.count("messages"), 0)
        self.assertNotIn("message.create", self.kinds())

    def test_a_webhook_post_is_a_bot_message(self) -> None:         # 写しを人の発言にしない・本文を残さない（ADR 0035 判断7）
        self.send("MESSAGE_CREATE", raw_message(webhook_id="w1", author="w1"))
        self.assertIsNone(self.text())
        self.assertEqual(self.shared.execute("SELECT counted FROM messages").fetchall(), [(0,)])
        self.assertEqual(self.changes()[-1], ("message.create", "m1", CHANNEL, "w1", None, 0))

    def test_a_bot_message_keeps_no_text(self) -> None:
        self.assertTrue(parse_message(raw_message(author="b1") | {"author": {"id": "b1", "bot": True}}).author_is_bot)

    def test_a_forum_post_in_a_new_thread(self) -> None:
        self.send("THREAD_CREATE", raw_thread())
        self.send("MESSAGE_CREATE", raw_message(channel_id="t1"))
        self.assertEqual(self.shared.execute("SELECT thread_id, channel_id, owner_id, title FROM threads").fetchall(),
                         [("t1", FORUM, "u1", "架空の相談")])
        self.assertEqual(self.shared.execute("SELECT thread_id, channel_id FROM messages").fetchall(), [("t1", FORUM)])
        self.assertEqual(self.kinds(), ["thread.create", "message.create"])

    def test_threads_listed_on_connecting_are_learned(self) -> None:
        self.send("GUILD_CREATE", {"id": GUILD, "threads": [raw_thread(thread_id="t2")]})
        self.send("MESSAGE_CREATE", raw_message(channel_id="t2"))
        self.assertEqual(self.shared.execute("SELECT thread_id FROM messages").fetchall(), [("t2",)])

    def test_gateway_events_keep_the_tags_of_a_known_thread(self) -> None:   # 知らせにタグの名前は無い
        thread = Thread("t1", FORUM, "架空の相談", ("質問",), T0, (), "u1")
        save_threads(self.private, self.shared, [thread], set(), T0)
        self.send("GUILD_CREATE", {"id": GUILD, "threads": [raw_thread()]})
        self.send("MESSAGE_CREATE", raw_message(channel_id="t1"))
        self.assertEqual(self.shared.execute("SELECT tags FROM threads").fetchone()[0], '["質問"]')

    def test_a_thread_from_an_excluded_person_keeps_no_title(self) -> None:
        self.send("THREAD_CREATE", raw_thread(owner="u9"), excluded={"u9"})
        self.assertEqual(self.shared.execute("SELECT owner_id, title FROM threads").fetchall(), [(None, None)])


class EditTests(Base):
    def test_an_edit_updates_the_text(self) -> None:
        self.send("MESSAGE_CREATE", raw_message())
        edited = (T0 + timedelta(minutes=1)).isoformat()
        self.send("MESSAGE_UPDATE", raw_message(content="明日の予定は？", edited_timestamp=edited))
        self.assertEqual(self.text(), "明日の予定は？")
        self.assertEqual(self.shared.execute("SELECT edited_at FROM messages").fetchone()[0], edited)
        self.assertEqual(self.kinds()[-1], "message.update")

    def test_a_link_preview_update_is_ignored(self) -> None:        # 中身が欠けた知らせで、本文を消さない
        self.send("MESSAGE_CREATE", raw_message())
        self.send("MESSAGE_UPDATE", {"id": "m1", "channel_id": CHANNEL, "guild_id": GUILD, "embeds": []})
        self.assertEqual(self.text(), "今日の予定は？")
        self.assertEqual(self.kinds().count("message.update"), 0)

    def test_an_edit_of_an_unknown_message_is_left_to_the_fetch(self) -> None:
        self.send("MESSAGE_UPDATE", raw_message(content="古い発言の編集", edited_timestamp=T0.isoformat()))
        self.assertIsNone(self.text())
        self.assertEqual(self.count("messages"), 0)

    def test_an_edit_keeps_reactions_and_votes(self) -> None:       # 知らせには入っていないので、消さない
        self.send("MESSAGE_CREATE", raw_message())
        self.send("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "message_id": "m1", "user_id": "u2", "emoji": {"id": None, "name": "👍"}})
        with self.shared:
            self.shared.execute("INSERT INTO polls VALUES ('m1', '架空の質問', NULL, 0)")
            self.shared.execute("INSERT INTO poll_votes VALUES ('m1', 1, 'u2')")
        self.send("MESSAGE_UPDATE", raw_message(content="直した", edited_timestamp=T0.isoformat()))
        self.assertEqual(self.count("reactions"), 1)
        self.assertEqual(self.count("poll_votes"), 1)

    def test_a_rename_is_a_change(self) -> None:
        self.send("THREAD_CREATE", raw_thread())
        self.send("THREAD_UPDATE", raw_thread(name="新しい題名"))
        self.send("THREAD_UPDATE", raw_thread(name="新しい題名"))    # 変わっていなければ、足さない
        self.assertEqual(self.shared.execute("SELECT title FROM threads").fetchone()[0], "新しい題名")
        self.assertEqual(self.kinds(), ["thread.create", "thread.update"])


class StaleFetchTests(Base):
    """取り込みの答えが届く前に、知らせで変わったもの。処理を分けたので起こる。古い答えで元に戻さない（ADR 0036）。"""

    def fetched(self, content="今日の予定は？", edited_at=None, reactions=(), now=T0, message_id="m1", thread_id=CHANNEL):
        message = Message(message_id, "u1", False, 0, content, T0, None, tuple(reactions), False, edited_at=edited_at)
        save_threads(self.private, self.shared, [Thread(thread_id, CHANNEL, "#架空", (), T0, (message,))], set(), now)

    def test_a_message_deleted_during_the_fetch_does_not_come_back(self) -> None:
        self.send("MESSAGE_CREATE", raw_message())
        self.send("MESSAGE_DELETE", {"guild_id": GUILD, "id": "m1"})
        self.fetched()
        self.assertIsNone(self.text())
        self.assertEqual(self.count("messages"), 0)

    def test_a_message_deleted_before_we_knew_it_does_not_come_back(self) -> None:
        self.send("MESSAGE_DELETE", {"guild_id": GUILD, "id": "m1"})   # 知らせを受ける前の発言が、古い答えに入っている
        self.fetched()
        self.assertIsNone(self.text())
        self.assertEqual(self.count("messages"), 0)

    def test_a_thread_deleted_during_the_fetch_does_not_come_back(self) -> None:
        self.send("THREAD_CREATE", raw_thread())
        self.send("THREAD_DELETE", {"guild_id": GUILD, "id": "t1"})
        message = Message("m2", "u1", False, 0, "消えたスレッドの発言", T0, None, (), False)
        save_threads(self.private, self.shared, [Thread("t1", FORUM, "架空の相談", (), T0, (message,), "u1")], set(), T0)
        self.assertEqual(self.count("threads"), 0)
        self.assertEqual(self.count("messages"), 0)
        self.assertIsNone(self.text("m2"))

    def test_memory_of_deletions_fades(self) -> None:
        self.send("MESSAGE_DELETE", {"guild_id": GUILD, "id": "m1"})
        forget_old_deleted(self.private, datetime.now(UTC) + timedelta(days=3))
        self.assertEqual(self.private.execute("SELECT COUNT(*) FROM recently_deleted").fetchone()[0], 0)

    def test_an_excluded_person_can_come_back(self) -> None:        # 外れた人の削除は覚えない。戻ったあと、取り込み直せる
        self.fetched()
        purge_user(self.private, self.shared, "u1")
        self.fetched()
        self.assertEqual(self.text(), "今日の予定は？")

    def test_an_older_answer_does_not_undo_an_edit(self) -> None:
        self.send("MESSAGE_CREATE", raw_message())
        self.send("MESSAGE_UPDATE", raw_message(content="直した", edited_timestamp=(T0 + timedelta(minutes=5)).isoformat()))
        self.fetched(content="今日の予定は？")                       # 編集の前に取った答え
        self.assertEqual(self.text(), "直した")
        self.fetched(content="もう一度直した", edited_at=T0 + timedelta(minutes=9))
        self.assertEqual(self.text(), "もう一度直した")

    def test_the_same_edit_at_a_coarser_precision_is_not_older(self) -> None:
        # 知らせの編集時刻はマイクロ秒まで、読み直しの答えはミリ秒まで。同じ編集なので、飛ばさない
        edited = T0 + timedelta(minutes=5, microseconds=123456)
        self.send("MESSAGE_CREATE", raw_message())
        self.send("MESSAGE_UPDATE", raw_message(content="直した", edited_timestamp=edited.isoformat()))
        self.fetched(content="直した（読み直し）", edited_at=edited.replace(microsecond=123000))
        self.assertEqual(self.text(), "直した（読み直し）")

    def test_a_reaction_added_during_the_fetch_stays(self) -> None:
        self.send("MESSAGE_CREATE", raw_message())
        during = T0 + timedelta(seconds=20)
        self.send("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "message_id": "m1", "user_id": "u2", "emoji": {"id": None, "name": "👍"}}, at=during)
        self.fetched(now=T0)                                         # T0 に始めた取り込みの答えには、まだ無い
        self.assertEqual(self.count("reactions"), 1)
        self.fetched(now=during + timedelta(minutes=30))             # 次の取り込みにも無ければ、本当に無い
        self.assertEqual(self.count("reactions"), 0)


class ChangeLogTests(Base):
    def test_fetching_the_same_thing_again_adds_nothing(self) -> None:
        reaction = Reaction("👍", 1, ("u2",))
        message = Message("m1", "u1", False, 0, "架空", T0, None, (reaction,), False)
        thread = Thread(CHANNEL, CHANNEL, "#架空", (), T0, (message,))
        save_threads(self.private, self.shared, [thread], set(), T0)
        first = self.count("changes")
        save_threads(self.private, self.shared, [thread], set(), T0 + timedelta(minutes=30))
        self.assertEqual(self.count("changes"), first)

    def test_a_message_seen_by_both_paths_is_one_create(self) -> None:   # 知らせと取り込みの両方で知っても、1回だけ
        self.send("MESSAGE_CREATE", raw_message())
        message = Message("m1", "u1", False, 0, "今日の予定は？", T0, None, (), False)
        save_threads(self.private, self.shared, [Thread(CHANNEL, CHANNEL, "#架空", (), T0, (message,))], set(), T0 + timedelta(minutes=30))
        self.assertEqual(self.kinds().count("message.create"), 1)

    def test_messages_missed_while_stopped_are_in_the_same_log_in_order(self) -> None:   # 後で流せる
        messages = tuple(Message(f"m{n}", "u1", False, 0, "架空", T0 + timedelta(minutes=n), None, (), False) for n in range(3))
        save_threads(self.private, self.shared, [Thread(CHANNEL, CHANNEL, "#架空", (), T0, messages)], set(), T0 + timedelta(days=1))
        self.send("MESSAGE_CREATE", raw_message(message_id="m3"))
        self.assertEqual([row[1] for row in self.changes() if row[0] == "message.create"], ["m0", "m1", "m2", "m3"])

    def test_reactions_from_the_fetch_are_changes(self) -> None:
        self.send("MESSAGE_CREATE", raw_message())
        message = Message("m1", "u1", False, 0, "今日の予定は？", T0, None, (Reaction("👍", 1, ("u2",)),), False)
        save_threads(self.private, self.shared, [Thread(CHANNEL, CHANNEL, "#架空", (), T0, (message,))], set(), T0 + timedelta(minutes=1))
        self.assertEqual(self.changes()[-1], ("reaction.add", "m1", CHANNEL, "u2", "👍", None))

    def test_reaction_events_are_changes_only_when_something_changed(self) -> None:
        self.send("MESSAGE_CREATE", raw_message())
        add = {"guild_id": GUILD, "message_id": "m1", "user_id": "u2", "emoji": {"id": "5", "name": "架空"}}
        self.send("MESSAGE_REACTION_ADD", add)
        self.send("MESSAGE_REACTION_ADD", add)
        self.send("MESSAGE_REACTION_REMOVE", add)
        self.send("MESSAGE_REACTION_REMOVE", add)
        self.send("MESSAGE_REACTION_ADD", add)
        self.send("MESSAGE_REACTION_REMOVE_EMOJI", {"guild_id": GUILD, "message_id": "m1", "emoji": {"id": "5", "name": "架空"}})
        self.send("MESSAGE_REACTION_ADD", add)
        self.send("MESSAGE_REACTION_REMOVE_ALL", {"guild_id": GUILD, "message_id": "m1"})
        self.assertEqual([row[0] for row in self.changes() if row[0].startswith("reaction")],
                         ["reaction.add", "reaction.remove", "reaction.add", "reaction.clear", "reaction.add", "reaction.clear"])
        self.assertEqual(self.changes()[1 + 1][1:5], ("m1", CHANNEL, "u2", "架空:5"))

    def test_a_waiting_reaction_is_a_change_when_it_moves(self) -> None:
        self.send("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "message_id": "m1", "user_id": "u2", "emoji": {"id": None, "name": "👍"}})
        self.assertEqual(self.count("changes"), 0)
        self.send("MESSAGE_CREATE", raw_message())
        settle_pending_reactions(self.private, self.shared, T0, set())
        self.assertEqual(self.kinds()[-1], "reaction.add")

    def test_a_deleted_message_leaves_only_the_deletion(self) -> None:   # 止まっていたサービスが、消えた発言を受け取らない
        self.send("MESSAGE_CREATE", raw_message())
        self.send("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "message_id": "m1", "user_id": "u2", "emoji": {"id": None, "name": "👍"}})
        self.send("MESSAGE_DELETE", {"guild_id": GUILD, "id": "m1"})
        self.assertEqual([row for row in self.changes() if row[1] == "m1"], [("message.delete", "m1", CHANNEL, None, None, None)])

    def test_deleting_an_unknown_message_adds_nothing(self) -> None:
        delete_messages(self.private, self.shared, ["m404"])
        self.assertEqual(self.count("changes"), 0)

    def test_a_deleted_thread_leaves_only_the_deletions(self) -> None:
        self.send("THREAD_CREATE", raw_thread())
        self.send("MESSAGE_CREATE", raw_message(channel_id="t1"))
        delete_thread(self.private, self.shared, "t1")
        self.assertEqual(self.kinds(), ["message.delete", "thread.delete"])

    def test_an_excluded_person_disappears_from_the_log(self) -> None:   # ADR 0004
        self.send("THREAD_CREATE", raw_thread(owner="u9"))
        self.send("MESSAGE_CREATE", raw_message(channel_id="t1", author="u9"))
        self.send("MESSAGE_CREATE", raw_message(message_id="m2", channel_id="t1", author="u1"))
        self.send("MESSAGE_REACTION_ADD", {"guild_id": GUILD, "message_id": "m2", "user_id": "u9", "emoji": {"id": None, "name": "👍"}})
        purge_user(self.private, self.shared, "u9")
        rows = self.changes()
        self.assertFalse([row for row in rows if row[3] == "u9"])
        self.assertIn(("message.delete", "m1", "t1", None, None, None), rows)
        self.assertIn(("reaction.remove", "m2", "t1", None, "👍", None), rows)   # 数を直せるように、誰のものかを書かずに残す
        purge_user(self.private, self.shared, "u9")                  # 毎回の処理で消し直しても、増えない
        self.assertEqual(self.changes(), rows)

    def test_no_text_in_the_log(self) -> None:                      # 本文は入れない
        self.send("MESSAGE_CREATE", raw_message(content="本文のしるし"))
        for row in self.shared.execute("SELECT * FROM changes"):
            self.assertNotIn("本文のしるし", [str(value) for value in row])

    def test_old_rows_are_pruned_and_numbers_are_not_reused(self) -> None:
        self.send("MESSAGE_CREATE", raw_message(), at=T0)
        last = self.shared.execute("SELECT MAX(seq) FROM changes").fetchone()[0]
        self.assertEqual(prune_changes(self.shared, T0 + timedelta(days=31)), 2)
        self.send("MESSAGE_CREATE", raw_message(message_id="m2"), at=T0 + timedelta(days=31))
        self.assertGreater(self.shared.execute("SELECT MIN(seq) FROM changes").fetchone()[0], last)


if __name__ == "__main__":
    unittest.main()
