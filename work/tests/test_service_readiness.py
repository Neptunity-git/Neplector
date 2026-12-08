"""サービスが困らないための事実と守り（ADR 0039）。架空のデータだけを使う。"""

import json
import os
import sqlite3
import stat
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from neplector.api import MAX_WAITING_PER_PERSON, Api
from neplector.api_guard import alerts_path
from neplector import cli
from neplector.api_keys import create_key, keys_path
from neplector.collector import collect_forum_threads, collect_text_channel
from neplector.config import ApiSettings, Config
from neplector.db import open_private, open_shared
from neplector.discord_requests import DiscordError
from neplector.fetch import make_fetch, visible_to_role
from neplector.gateway_events import handle_event
from neplector.ledger import UNKNOWN_USER, hide_mentions, save_threads
from neplector.models import Thread, parse_message, parse_thread
from neplector.polls import refresh_open_polls
from neplector.private_state import get_state
from neplector.purge import purge_user
from neplector.serve import BACKFILL_NO_REREAD_KEY, Worker
from neplector.server_facts import record_server_facts

NOW = datetime(2026, 11, 10, 3, 0, tzinfo=timezone.utc)
GONE = DiscordError(404, {"code": 10003, "message": "Unknown Channel"})
NO_ACCESS = DiscordError(403, {"code": 50001, "message": "Missing Access"})


def raw_message(message_id="1", **extra):
    return {"id": message_id, "channel_id": "10", "guild_id": "1", "author": {"id": "u1", "username": "架空"},
            "type": 0, "content": "架空の発言", "timestamp": "2026-11-09T00:00:00+00:00", "attachments": [], **extra}


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        self.private = open_private(self.data / "private.db")
        self.shared = open_shared(self.data / "shared.db")
        self.addCleanup(self.private.close)
        self.addCleanup(self.shared.close)

    def event(self, kind, data, excluded=frozenset()):
        handle_event(self.private, self.shared, kind, {"guild_id": "1", **data}, NOW, guild_id="1", tracked={"70"}, excluded=set(excluded),
                     last_alive=None, event_users=lambda event_id: [], channel_ids=("10",), forum_ids=("20",))

    def rows(self, sql, *args):
        return self.shared.execute(sql, args).fetchall()

    def changes(self, kind):
        return self.rows("SELECT message_id, user_id, emoji, burst, answer_id, event_id, channel_id FROM changes WHERE kind = ?", kind)


class PrivateThreadTests(Base):
    """招かれた人だけが見えるスレッドは、bot が招かれても記録しない。"""

    def thread(self, kind):
        return {"id": "30", "parent_id": "10", "name": "架空", "type": kind, "owner_id": "u1"}

    def test_a_private_thread_is_not_recorded_from_the_gateway(self):
        self.event("THREAD_CREATE", self.thread(12))
        self.assertEqual(self.rows("SELECT thread_id FROM threads"), [])
        self.event("MESSAGE_CREATE", raw_message(channel_id="30"))
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [])

    def test_a_public_thread_still_is(self):
        self.event("THREAD_CREATE", self.thread(11))
        self.assertEqual(self.rows("SELECT thread_id FROM threads"), [("30",)])

    def test_the_list_on_connecting_also_skips_them(self):
        self.event("THREAD_LIST_SYNC", {"threads": [self.thread(12)]})
        self.assertEqual(self.rows("SELECT thread_id FROM threads"), [])

    def test_fetch_skips_them(self):
        class Client:
            def get_channel(self, channel_id): return {"name": "架空"}
            def iter_messages(self, channel_id): return []
            def get_forum_tags(self, forum_id): return {}
            def list_active_threads(self, guild_id):
                return [{"id": "30", "parent_id": "10", "type": 12}, {"id": "31", "parent_id": "10", "type": 11, "name": "公開"},
                        {"id": "32", "parent_id": "20", "type": 12}]
            def list_archived_threads(self, channel_id): return []
        listed = set()
        threads = collect_text_channel(Client(), "1", "10", listed=listed)
        self.assertEqual({thread.id for thread in threads}, {"10", "31"})
        self.assertEqual(listed, {"31"})
        self.assertEqual(collect_forum_threads(Client(), "1", "20"), [])


class ReactionClient:
    def __init__(self, normal, burst):
        self.normal, self.burst, self.asked = normal, burst, []

    def iter_reactors(self, channel_id, message_id, emoji, burst=False):
        self.asked.append(burst)
        return [{"id": user} for user in (self.burst if burst else self.normal)]


class SuperReactionTests(Base):
    def save(self, reactions):
        from neplector.collector import _build_message
        client = ReactionClient(*reactions)
        message = _build_message(client, "10", raw_message(reactions=[
            {"emoji": {"name": "👍"}, "count": len(reactions[0]) + len(reactions[1]), "count_details": {"normal": len(reactions[0]), "burst": len(reactions[1])}}]))
        save_threads(self.private, self.shared, [Thread("10", "10", "#架空", (), NOW, (message,))], set(), NOW)
        return client

    def test_fetch_asks_for_both_kinds_only_when_needed(self):
        self.assertEqual(self.save((["u2"], [])).asked, [False])
        self.assertEqual(self.save((["u2"], ["u3"])).asked, [False, True])
        self.assertEqual(self.save(([], ["u3"])).asked, [True])

    def test_a_super_reaction_survives_the_next_fetch(self):            # 前は、次の取り込みで消えていた
        self.save((["u2"], []))
        self.event("MESSAGE_REACTION_ADD", {"message_id": "1", "channel_id": "10", "user_id": "u3", "emoji": {"name": "👍"}, "burst": True})
        self.assertEqual(self.rows("SELECT user_id, burst FROM reactions ORDER BY user_id"), [("u2", 0), ("u3", 1)])
        self.save((["u2"], ["u3"]))
        self.assertEqual(self.rows("SELECT user_id, burst FROM reactions ORDER BY user_id"), [("u2", 0), ("u3", 1)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM changes WHERE kind = 'reaction.remove'"), [(0,)])
        self.assertEqual(self.changes("reaction.add")[-1][1:4], ("u3", "👍", 1))

    def test_fetch_tells_the_kind_of_a_reaction_it_finds(self):
        self.save(([], ["u3"]))
        self.assertEqual(self.rows("SELECT user_id, burst FROM reactions"), [("u3", 1)])

    # スーパーリアクションの人を聞くこと（type）は、tests/test_discord_requests.py の test_reactors_by_emoji_and_kind_with_one_fetch


class Fetching(Base):
    def client(self, broken):
        class Client:
            asked = []
            def get_channel(self, channel_id):
                if channel_id in broken:
                    raise broken[channel_id]
                return {"name": f"架空{channel_id}", "parent_id": "90" if channel_id != "90" else None, "position": 3}
            def get_forum_tags(self, forum_id): return {}
            def iter_messages(self, channel_id):
                Client.asked.append(channel_id)
                return []
            def list_active_threads(self, guild_id): return []
            def list_archived_threads(self, channel_id): return []
        return Client()

    def fetch(self, broken, told=None, config=None):
        config = config or Config(guild_id="1", channel_ids=("10", "11"))
        client = self.client(broken)
        make_fetch(client, config, NOW, log=lambda text: None, tell=(told.append if told is not None else None))(self.private, self.shared, set())
        return client


class TroubleTests(Fetching):
    """1つのチャンネルが読めなくても、ほかと、そのあとの処理（外れた人の記録を消す・本文の期限）を止めない。"""

    def seed(self):
        save_threads(self.private, self.shared, [Thread("10", "10", "#架空", (), NOW, (parse_message(raw_message()),))], set(), NOW)
        with self.shared:
            self.shared.execute("INSERT INTO channels (channel_id, kind, name) VALUES ('10', 'text', '架空')")

    def test_a_deleted_channel_is_erased_and_the_rest_goes_on(self):
        self.seed()
        told = []
        client = self.fetch({"10": GONE}, told)
        self.assertIn("11", client.asked)
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [])
        self.assertEqual(self.rows("SELECT message_id FROM texts"), [])
        self.assertEqual(self.rows("SELECT channel_id FROM channels WHERE channel_id = '10'"), [])
        self.assertEqual(len(self.changes("channel.delete")), 1)
        self.assertEqual(len(told), 1)

    def test_no_permission_keeps_the_records_and_goes_on(self):
        self.seed()
        told = []
        client = self.fetch({"10": NO_ACCESS}, told)
        self.assertIn("11", client.asked)
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [("1",)])
        self.assertIn("権限", told[0])

    def test_the_operator_is_told_once_until_it_is_fixed(self):
        told = []
        self.fetch({"10": NO_ACCESS}, told)
        self.fetch({"10": NO_ACCESS}, told)
        self.assertEqual(len(told), 1)
        self.fetch({}, told)
        self.fetch({"10": NO_ACCESS}, told)
        self.assertEqual(len(told), 2)

    def test_other_errors_still_fail_the_cycle(self):                    # Discord の一時的な不調は、次の回に全部やり直す
        with self.assertRaises(DiscordError):
            self.fetch({"10": DiscordError(500, "架空")})

    def test_a_404_that_is_not_about_the_channel_erases_nothing(self):
        self.seed()
        self.fetch({"10": DiscordError(404, {"code": 10004, "message": "Unknown Guild"})}, [])
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [("1",)])

    def test_a_deleted_channel_event_erases_it(self):
        self.seed()
        self.event("CHANNEL_DELETE", {"id": "10", "type": 0})
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [])
        self.assertEqual(self.private.execute("SELECT kind, target_id FROM forget_queue WHERE kind = 'thread'").fetchall(), [("thread", "10")])

    def test_a_channel_we_do_not_read_is_ignored(self):
        self.seed()
        self.event("CHANNEL_DELETE", {"id": "99", "type": 0})
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [("1",)])


class VanishedThreadTests(Fetching):
    def seed_thread(self):
        save_threads(self.private, self.shared, [Thread("30", "10", "架空", (), NOW, (parse_message(raw_message(channel_id="30")),), "u1")], set(), NOW)

    def test_a_thread_deleted_while_stopped_is_erased(self):
        self.seed_thread()
        self.fetch({"30": GONE})
        self.assertEqual(self.rows("SELECT thread_id FROM threads WHERE thread_id = '30'"), [])
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [])

    def test_missing_from_the_list_alone_erases_nothing(self):           # 一覧の取りこぼしで消さない
        self.seed_thread()
        self.fetch({})
        self.assertEqual(self.rows("SELECT thread_id FROM threads WHERE thread_id = '30'"), [("30",)])

    def test_no_permission_erases_nothing(self):
        self.seed_thread()
        self.fetch({"30": NO_ACCESS})
        self.assertEqual(self.rows("SELECT thread_id FROM threads WHERE thread_id = '30'"), [("30",)])


class CategoryTests(Fetching):
    def test_the_category_of_a_read_channel_is_recorded(self):
        self.fetch({})
        self.assertEqual(self.rows("SELECT category_id, guild_id, name, position FROM categories"), [("90", "1", "架空90", 3)])
        self.assertEqual(self.rows("SELECT category_id FROM channels WHERE channel_id = '10'"), [("90",)])

    def test_a_category_rename_is_followed_but_others_are_not_added(self):
        self.fetch({})
        self.event("CHANNEL_UPDATE", {"id": "90", "type": 4, "name": "新しい名前", "position": 1})
        self.event("CHANNEL_UPDATE", {"id": "91", "type": 4, "name": "読まないカテゴリ", "position": 2})
        self.assertEqual(self.rows("SELECT category_id, name FROM categories"), [("90", "新しい名前")])


class VisibilityTests(unittest.TestCase):
    VIEW = 1 << 10
    ROLES = [{"id": "1", "name": "@everyone", "permissions": str(1 << 10)}, {"id": "2", "name": "member", "permissions": "0"}]

    def check(self, overwrites, roles=None):
        return visible_to_role({"permission_overwrites": overwrites}, "1", roles or self.ROLES, "member")

    def test_open_channel(self):
        self.assertTrue(self.check([]))

    def test_hidden_from_everyone(self):
        self.assertFalse(self.check([{"id": "1", "deny": str(self.VIEW), "allow": "0"}]))

    def test_hidden_from_everyone_but_allowed_to_the_role(self):
        self.assertTrue(self.check([{"id": "1", "deny": str(self.VIEW), "allow": "0"}, {"id": "2", "deny": "0", "allow": str(self.VIEW)}]))

    def test_denied_to_the_role(self):
        self.assertFalse(self.check([{"id": "2", "deny": str(self.VIEW), "allow": "0"}]))

    def test_no_such_role_on_the_server_is_unknown(self):
        self.assertIsNone(self.check([], [self.ROLES[0]]))


class HiddenChannelFetchTests(Fetching):
    def test_a_channel_hidden_from_the_role_is_told_about(self):
        told = []
        base = self.client({})

        class Client(type(base)):
            def get_channel(self, channel_id):
                return {"name": "架空", "permission_overwrites": [{"id": "1", "deny": str(1 << 10), "allow": "0"}] if channel_id == "10" else []}
            def list_roles(self, guild_id):
                return [{"id": "1", "name": "@everyone", "permissions": str(1 << 10)}, {"id": "2", "name": "member", "permissions": "0"}]
        config = Config(guild_id="1", channel_ids=("10", "11"), api=ApiSettings(role="member"))
        make_fetch(Client(), config, NOW, log=lambda text: None, tell=told.append)(self.private, self.shared, set())
        self.assertEqual(len(told), 1)
        self.assertIn("10", told[0])

    def test_a_channel_known_to_be_hidden_is_neither_logged_nor_told(self):   # ADR 0064 判断4
        told, logged = [], []
        base = self.client({})

        class Client(type(base)):
            def get_channel(self, channel_id):
                return {"name": "架空", "permission_overwrites": [{"id": "1", "deny": str(1 << 10), "allow": "0"}]}
            def list_roles(self, guild_id):
                return [{"id": "1", "name": "@everyone", "permissions": str(1 << 10)}, {"id": "2", "name": "member", "permissions": "0"}]
        config = Config(guild_id="1", channel_ids=("10", "11"), api=ApiSettings(role="member"), hidden_ok_channel_ids=("10",))
        make_fetch(Client(), config, NOW, log=logged.append, tell=told.append)(self.private, self.shared, set())
        self.assertEqual(len(told), 1)                       # 書いていない 11 は、今までどおり知らせる
        self.assertIn("11", told[0])
        self.assertFalse(any("10" in text and "見えません" in text for text in logged))

    def test_the_list_must_name_channels_that_are_read(self):
        import tempfile
        from neplector.config import ConfigError, load_config
        with tempfile.TemporaryDirectory() as folder:
            path = f"{folder}/neplector.toml"
            with open(path, "w", encoding="utf-8") as file:
                file.write('guild_id = "1"\nchannel_ids = ["10"]\nhidden_ok_channel_ids = ["10"]\n')
            self.assertEqual(load_config(path).hidden_ok_channel_ids, ("10",))
            with open(path, "w", encoding="utf-8") as file:
                file.write('guild_id = "1"\nchannel_ids = ["10"]\nhidden_ok_channel_ids = ["99"]\n')
            with self.assertRaises(ConfigError):
                load_config(path)


class PollTests(Base):
    POLL = {"question": {"text": "架空の問い"}, "allow_multiselect": True, "expiry": "2026-12-01T00:00:00+00:00",
            "answers": [{"answer_id": 1, "poll_media": {"text": "はい", "emoji": {"name": "👍"}}},
                        {"answer_id": 2, "poll_media": {"text": "いいえ", "emoji": {"id": "55", "name": "架空"}}}]}

    def seed(self):
        self.event("MESSAGE_CREATE", raw_message(content="", poll=self.POLL))

    def test_a_poll_counts_as_a_message_and_keeps_answer_emoji(self):
        self.seed()
        self.assertEqual(self.rows("SELECT counted, length FROM messages"), [(1, 0)])
        self.assertEqual(self.rows("SELECT answer_id, text, emoji FROM poll_answers ORDER BY answer_id"), [(1, "はい", "👍"), (2, "いいえ", "架空:55")])

    def test_votes_arrive_instantly_and_are_logged(self):
        self.seed()
        vote = {"message_id": "1", "channel_id": "10", "user_id": "u2", "answer_id": 1}
        self.event("MESSAGE_POLL_VOTE_ADD", vote)
        self.event("MESSAGE_POLL_VOTE_ADD", vote)                         # 同じ知らせが2回来ても1回
        self.assertEqual(self.rows("SELECT answer_id, user_id FROM poll_votes"), [(1, "u2")])
        self.assertEqual([row[:2] + (row[4],) for row in self.changes("poll.vote.add")], [("1", "u2", 1)])
        self.event("MESSAGE_POLL_VOTE_REMOVE", vote)
        self.assertEqual(self.rows("SELECT * FROM poll_votes"), [])
        self.assertEqual(len(self.changes("poll.vote.remove")), 1)

    def test_an_excluded_vote_leaves_nothing(self):
        self.seed()
        self.event("MESSAGE_POLL_VOTE_ADD", {"message_id": "1", "channel_id": "10", "user_id": "u9", "answer_id": 1}, excluded={"u9"})
        self.assertEqual(self.rows("SELECT * FROM poll_votes"), [])
        self.assertEqual(self.changes("poll.vote.add"), [])

    def test_a_vote_on_an_unknown_poll_is_left_to_fetching(self):
        self.event("MESSAGE_POLL_VOTE_ADD", {"message_id": "404", "channel_id": "10", "user_id": "u2", "answer_id": 1})
        self.assertEqual(self.rows("SELECT * FROM poll_votes"), [])

    def test_fetching_logs_votes_it_missed(self):
        message = parse_message(raw_message(content="", poll=self.POLL))
        from dataclasses import replace
        first = replace(message, poll=replace(message.poll, votes=((1, "u2"),)))
        save_threads(self.private, self.shared, [Thread("10", "10", "#架空", (), NOW, (first,))], set(), NOW)
        second = replace(message, poll=replace(message.poll, votes=((2, "u2"), (1, "u3"))))
        save_threads(self.private, self.shared, [Thread("10", "10", "#架空", (), NOW, (second,))], set(), NOW)
        self.assertEqual(sorted((row[1], row[4]) for row in self.changes("poll.vote.add")), [("u2", 1), ("u2", 2), ("u3", 1)])
        self.assertEqual([(row[1], row[4]) for row in self.changes("poll.vote.remove")], [("u2", 1)])

    def test_an_old_open_poll_is_asked_again(self):                       # 投票は最長32日。取り込みの範囲は最長7日
        self.seed()
        with self.shared:
            self.shared.execute("UPDATE messages SET created_at = '2026-10-20T00:00:00+00:00'")

        class Client:
            def iter_poll_voters(self, channel_id, message_id, answer_id):
                return [{"id": "u2"}, {"id": "u9"}, {"id": "b", "bot": True}] if answer_id == 1 else []
        refresh_open_polls(Client(), self.shared, {"u9"}, NOW, NOW - timedelta(days=7))
        self.assertEqual(self.rows("SELECT answer_id, user_id FROM poll_votes"), [(1, "u2")])

    def test_a_closed_poll_is_left_alone(self):
        self.seed()
        with self.shared:
            self.shared.execute("UPDATE messages SET created_at = '2026-10-01T00:00:00+00:00'")
            self.shared.execute("UPDATE polls SET expires_at = '2026-10-02T00:00:00+00:00'")

        class Client:
            def iter_poll_voters(self, *args):
                raise AssertionError("閉じた投票は聞かない")
        refresh_open_polls(Client(), self.shared, set(), NOW, NOW - timedelta(days=7))

    def test_an_unreadable_poll_does_not_stop_the_rest(self):
        self.seed()
        with self.shared:
            self.shared.execute("UPDATE messages SET created_at = '2026-10-20T00:00:00+00:00'")

        class Client:
            def iter_poll_voters(self, *args):
                raise NO_ACCESS
        refresh_open_polls(Client(), self.shared, set(), NOW, NOW - timedelta(days=7))


class MessageFactTests(Base):
    def test_flags_webhook_stickers_and_spoilers_are_kept(self):
        self.event("MESSAGE_CREATE", raw_message(
            flags=4096, webhook_id="w1",
            sticker_items=[{"id": "s1", "name": "架空", "format_type": 1}],
            attachments=[{"id": "a1", "filename": "SPOILER_写真.png", "content_type": "image/png", "size": 10, "url": "https://x/a1", "width": 4, "height": 3},
                         {"id": "a2", "filename": "声.ogg", "content_type": "audio/ogg", "size": 10, "url": "https://x/a2", "duration_secs": 1.5, "flags": 8},
                         {"id": "a3", "filename": "普通.png", "content_type": "image/png", "size": 10, "url": "https://x/a3"}]))
        self.assertEqual(self.rows("SELECT flags, webhook_id, sticker FROM messages"), [(4096, "w1", 1)])
        self.assertEqual(self.rows("SELECT sticker_id, name, format_type FROM message_stickers"), [("s1", "架空", 1)])
        self.assertEqual(self.rows("SELECT attachment_id, spoiler, width, height, duration_secs FROM attachment_files ORDER BY attachment_id"),
                         [("a1", 1, 4, 3, None), ("a2", 1, None, None, 1.5), ("a3", 0, None, None, None)])
        self.assertNotIn("SPOILER_", str(self.rows("SELECT * FROM attachment_files")))     # ファイル名は残さない

    def test_a_forward_keeps_where_it_came_from(self):
        self.event("MESSAGE_CREATE", raw_message(content="", message_reference={"type": 1, "message_id": "m9", "channel_id": "c9", "guild_id": "g9"}))
        self.assertEqual(self.rows("SELECT forwarded, reply_to_id, counted FROM messages"), [(1, None, 1)])
        self.assertEqual(self.rows("SELECT source_message_id, source_channel_id, source_guild_id FROM forwards"), [("m9", "c9", "g9")])

    def test_deleting_a_message_takes_the_new_tables_too(self):
        self.event("MESSAGE_CREATE", raw_message(content="", sticker_items=[{"id": "s1"}], message_reference={"type": 1, "message_id": "m9"}))
        self.event("MESSAGE_DELETE", {"id": "1", "channel_id": "10"})
        self.assertEqual(self.rows("SELECT * FROM message_stickers") + self.rows("SELECT * FROM forwards"), [])

    def test_changing_only_the_flags_is_an_update(self):
        self.event("MESSAGE_CREATE", raw_message())
        self.event("MESSAGE_UPDATE", raw_message(flags=4))
        self.assertEqual(len(self.changes("message.update")), 1)


class HideMentionTests(Base):
    def test_the_function(self):
        self.assertEqual(hide_mentions("<@9>と<@!9>と<@8>と<@&9>", {"9"}), f"{UNKNOWN_USER}と{UNKNOWN_USER}と<@8>と<@&9>")

    def test_a_new_message_does_not_carry_the_excluded_id(self):
        self.event("MESSAGE_CREATE", raw_message(content="<@9> 架空"), excluded={"9"})
        self.assertEqual(self.rows("SELECT content FROM texts"), [(f"{UNKNOWN_USER} 架空",)])
        self.assertEqual(self.rows("SELECT length FROM messages"), [(len("<@9> 架空"),)])

    def test_fetching_again_does_not_mark_it_as_edited(self):
        message = parse_message(raw_message(content="<@9> 架空"))
        for _ in range(2):
            save_threads(self.private, self.shared, [Thread("10", "10", "#架空", (), NOW, (message,))], {"9"}, NOW)
        self.assertEqual(self.rows("SELECT edited_at FROM texts"), [(None,)])

    def test_opting_out_rewrites_what_others_wrote_without_marking_an_edit(self):
        self.event("MESSAGE_CREATE", raw_message(content="<@9> と <@!9> と <@8>"))
        purge_user(self.private, self.shared, "9")
        self.assertEqual(self.rows("SELECT content, edited_at FROM texts"), [(f"{UNKNOWN_USER} と {UNKNOWN_USER} と <@8>", None)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM changes WHERE kind = 'message.update'"), [(0,)])

    def test_a_longer_id_is_not_touched(self):
        self.event("MESSAGE_CREATE", raw_message(content="<@99>"))
        purge_user(self.private, self.shared, "9")
        self.assertEqual(self.rows("SELECT content FROM texts"), [("<@99>",)])


class MemberSeenTests(Base):
    def post(self, excluded=frozenset(), **extra):
        self.event("MESSAGE_CREATE", raw_message(member={"nick": "架空の名前", "joined_at": "2026-11-09T00:00:00+00:00"}, **extra), excluded=excluded)

    def test_someone_who_just_joined_has_a_name_right_away(self):
        self.post()
        self.assertEqual(self.rows("SELECT guild_id, user_id, display_name FROM member_servers"), [("1", "u1", "架空の名前")])
        self.assertEqual(self.rows("SELECT user_id, is_bot FROM members"), [("u1", 0)])

    def test_a_new_name_replaces_the_old_one_for_that_server(self):
        self.post()
        self.event("MESSAGE_CREATE", raw_message("2", member={"nick": "新しい名前"}))
        self.assertEqual(self.rows("SELECT display_name, joined_at FROM member_servers"), [("新しい名前", "2026-11-09T00:00:00+00:00")])

    def test_bots_webhooks_and_excluded_people_are_not_added(self):
        self.post(webhook_id="w1")
        self.post(excluded={"u1"})
        self.event("MESSAGE_CREATE", raw_message(author={"id": "b1", "bot": True}, member={"nick": "bot"}))
        self.assertEqual(self.rows("SELECT * FROM member_servers"), [])

    def test_a_channel_we_do_not_read_adds_nobody(self):
        self.post(channel_id="99")
        self.assertEqual(self.rows("SELECT * FROM member_servers"), [])


class ThreadChangeTests(Base):
    def seed(self):
        with self.shared:
            self.shared.execute("INSERT INTO forum_tags VALUES ('20', '100', '架空タグ', NULL)")
        self.event("THREAD_CREATE", {"id": "30", "parent_id": "20", "name": "架空", "type": 11, "owner_id": "u1"})

    def update(self, **extra):
        self.event("THREAD_UPDATE", {"id": "30", "parent_id": "20", "name": "架空", "type": 11, "owner_id": "u1", **extra})

    def test_archiving_locking_and_tags_are_followed(self):
        self.seed()
        self.update(thread_metadata={"archived": True, "locked": True}, applied_tags=["100"])
        self.assertEqual(self.rows("SELECT archived, locked, tags FROM threads"), [(1, 1, json.dumps(["架空タグ"], ensure_ascii=False))])
        self.assertEqual(len(self.rows("SELECT 1 FROM changes WHERE kind = 'thread.update'")), 1)

    def test_nothing_new_logs_nothing(self):
        self.seed()
        self.update(thread_metadata={"archived": False, "locked": False})
        self.assertEqual(self.rows("SELECT 1 FROM changes WHERE kind = 'thread.update'"), [])

    def test_tags_are_kept_when_the_list_is_unknown(self):
        self.event("THREAD_CREATE", {"id": "30", "parent_id": "20", "name": "架空", "type": 11})
        with self.shared:
            self.shared.execute("UPDATE threads SET tags = '[\"前のタグ\"]'")
        self.update(applied_tags=["100"])
        self.assertEqual(self.rows("SELECT tags FROM threads"), [('["前のタグ"]',)])

    def test_fetching_reads_the_state_too(self):
        thread = parse_thread({"id": "30", "parent_id": "20", "name": "架空", "thread_metadata": {"archived": True, "locked": False}}, {})
        save_threads(self.private, self.shared, [thread], set(), NOW)
        self.assertEqual(self.rows("SELECT archived, locked FROM threads"), [(1, 0)])
        thread = parse_thread({"id": "30", "parent_id": "20", "name": "架空", "thread_metadata": {"archived": False, "locked": False}}, {})
        save_threads(self.private, self.shared, [thread], set(), NOW)
        self.assertEqual(self.rows("SELECT archived FROM threads"), [(0,)])
        self.assertEqual(len(self.rows("SELECT 1 FROM changes WHERE kind = 'thread.update'")), 1)


class ChannelChangeTests(Base):
    def seed(self):
        with self.shared:
            self.shared.execute("INSERT INTO channels (channel_id, kind, name, category_id) VALUES ('20', 'forum', '架空', '90')")

    def test_a_rename_and_a_move_are_followed(self):
        self.seed()
        self.event("CHANNEL_UPDATE", {"id": "20", "type": 15, "name": "新しい名前", "parent_id": None})
        self.assertEqual(self.rows("SELECT name, category_id FROM channels"), [("新しい名前", None)])
        self.assertEqual(len(self.changes("channel.update")), 1)

    def test_a_new_tag_list_is_followed(self):
        self.seed()
        self.event("CHANNEL_UPDATE", {"id": "20", "type": 15, "name": "架空", "parent_id": "90", "available_tags": [{"id": "100", "name": "タグ", "emoji_name": "🧪"}]})
        self.assertEqual(self.rows("SELECT tag_id, name, emoji FROM forum_tags"), [("100", "タグ", "🧪")])
        self.assertEqual(len(self.changes("channel.update")), 1)

    def test_nothing_new_logs_nothing(self):
        self.seed()
        self.event("CHANNEL_UPDATE", {"id": "20", "type": 15, "name": "架空", "parent_id": "90"})
        self.assertEqual(self.changes("channel.update"), [])

    def test_other_channels_are_ignored(self):
        self.event("CHANNEL_UPDATE", {"id": "99", "type": 0, "name": "読まないチャンネル"})
        self.assertEqual(self.rows("SELECT * FROM channels"), [])


class LogKindTests(Base):
    EVENT = {"id": "e1", "channel_id": None, "creator_id": "u1", "name": "架空", "scheduled_start_time": "2026-12-01T00:00:00+00:00", "status": 1}

    def test_events_are_logged_only_when_they_change(self):
        self.event("GUILD_SCHEDULED_EVENT_CREATE", self.EVENT)
        self.event("GUILD_SCHEDULED_EVENT_UPDATE", self.EVENT)
        self.assertEqual([row[5] for row in self.changes("event.create")], ["e1"])
        self.assertEqual(self.changes("event.update"), [])
        self.event("GUILD_SCHEDULED_EVENT_UPDATE", {**self.EVENT, "status": 2})
        self.assertEqual(len(self.changes("event.update")), 1)

    def test_voice_is_logged(self):
        self.event("VOICE_STATE_UPDATE", {"user_id": "u1", "channel_id": "70"})
        self.event("VOICE_STATE_UPDATE", {"user_id": "u1", "channel_id": None})
        self.assertEqual([(row[1], row[6]) for row in self.changes("voice.join")], [("u1", "70")])
        self.assertEqual([(row[1], row[6]) for row in self.changes("voice.leave")], [("u1", "70")])

    def test_an_excluded_persons_voice_is_not_logged(self):
        self.event("VOICE_STATE_UPDATE", {"user_id": "u9", "channel_id": "70"}, excluded={"u9"})
        self.assertEqual(self.changes("voice.join"), [])


class ServerFactTests(Base):
    class Client:
        emojis = [{"id": "55", "name": "架空", "animated": True, "available": True}, {"id": "56", "name": "別", "available": False}]

        def get_guild(self, guild_id): return {"name": "架空のサーバー", "icon_url": "https://cdn.example/icons/1/abc.png"}
        def list_emojis(self, guild_id): return self.emojis

    def test_the_server_and_its_emoji_are_recorded(self):
        record_server_facts(self.Client(), self.shared, "1")
        self.assertEqual(self.rows("SELECT guild_id, name, icon_url FROM servers"), [("1", "架空のサーバー", "https://cdn.example/icons/1/abc.png")])
        self.assertEqual(self.rows("SELECT emoji_id, name, animated, available FROM emojis ORDER BY emoji_id"), [("55", "架空", 1, 1), ("56", "別", 0, 0)])

    def test_a_removed_emoji_goes_away_but_other_servers_stay(self):
        record_server_facts(self.Client(), self.shared, "1")
        record_server_facts(self.Client(), self.shared, "2")
        client = self.Client()
        client.emojis = []
        record_server_facts(client, self.shared, "1")
        self.assertEqual(self.rows("SELECT DISTINCT guild_id FROM emojis"), [("2",)])

    def test_a_failure_keeps_the_last_record(self):
        record_server_facts(self.Client(), self.shared, "1")

        class Broken(self.Client):
            def list_emojis(self, guild_id):
                raise NO_ACCESS
        record_server_facts(Broken(), self.shared, "1")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM emojis"), [(2,)])


class MessagesEndpointTests(Base):
    def setUp(self):
        super().setUp()
        with self.shared:
            self.shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            self.shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', 'k1', 'r1')")
        self.event("MESSAGE_CREATE", raw_message(content="架空の本文 https://example.com/a", message_reference={"message_id": "0"},
                                                 mention_roles=["r1"], sticker_items=[{"id": "s1", "name": "架空"}],
                                                 attachments=[{"id": "a1", "filename": "写真.png", "content_type": "image/png", "size": 1, "url": "https://x/a1"}],
                                                 poll=PollTests.POLL))
        self.event("MESSAGE_POLL_VOTE_ADD", {"message_id": "1", "channel_id": "10", "user_id": "u2", "answer_id": 2})
        self.event("MESSAGE_REACTION_ADD", {"message_id": "1", "channel_id": "10", "user_id": "u2", "emoji": {"name": "👍"}, "burst": True})
        self.key, _ = create_key(keys_path(self.data), "k1", "架空")

    def api(self, opened=True, rows=1000, texts=1000, **options):
        settings = ApiSettings(role="member", bodies_from=date(2026, 1, 1) if opened else None, hourly_row_alert=rows, hourly_text_alert=texts)
        return Api(Config(guild_id="1", channel_ids=("10",), api=settings), self.data, **options)

    def get(self, api, path):
        return api.handle(path, f"Bearer {self.key}", NOW)

    def test_one_call_gives_everything_about_a_message(self):
        status, body = self.get(self.api(), "/v1/messages?ids=1,404")
        self.assertEqual(status, 200)
        self.assertTrue(body["bodies_open"])
        self.assertEqual(len(body["messages"]), 1)
        item = body["messages"][0]
        self.assertEqual(item["content"], "架空の本文 https://example.com/a")
        self.assertEqual(item["reply_to_id"], "0")
        self.assertEqual(item["attachments"][0]["url"], "https://x/a1")
        self.assertEqual(item["links"][0]["domain"], "example.com")
        self.assertEqual(item["mentions"], [{"kind": "role", "target_id": "r1"}])
        self.assertEqual(item["stickers"][0]["sticker_id"], "s1")
        self.assertEqual(item["reactions"], [{"emoji": "👍", "user_id": "u2", "burst": 1}])
        self.assertEqual(item["poll"]["votes"], [{"answer_id": 2, "user_id": "u2"}])
        self.assertEqual(item["poll"]["answers"][1]["emoji"], "架空:55")

    def test_text_stays_closed_until_the_date(self):
        status, body = self.get(self.api(opened=False), "/v1/messages?ids=1")
        self.assertEqual(status, 200)
        self.assertFalse(body["bodies_open"])
        self.assertIsNone(body["messages"][0]["content"])
        self.assertNotIn("架空の本文", str(body))

    def test_a_message_gone_from_the_ledger_is_not_returned_even_if_text_remains(self):
        with self.shared:
            self.shared.execute("DELETE FROM messages")
        self.assertEqual(self.get(self.api(), "/v1/messages?ids=1")[1]["messages"], [])

    def alert_count(self):
        path = alerts_path(self.data)
        return len(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else 0

    def test_counted_as_text_and_told_about(self):
        api = self.api(texts=1)
        self.assertEqual(self.get(api, "/v1/messages?ids=1")[0], 200)
        self.assertEqual(self.alert_count(), 0)
        self.assertEqual(self.get(api, "/v1/messages?ids=1")[0], 200)   # 知らせるだけで、止めない（ADR 0041）
        self.assertEqual(self.alert_count(), 1)

    def test_closed_text_is_not_counted_as_text(self):
        api = self.api(opened=False, texts=1)
        for _ in range(3):
            self.assertEqual(self.get(api, "/v1/messages?ids=1")[0], 200)
        self.assertEqual(self.alert_count(), 0)

    def test_restarting_keeps_the_count(self):
        self.get(self.api(texts=1), "/v1/messages?ids=1")
        self.get(self.api(texts=1), "/v1/messages?ids=1")
        self.assertEqual(self.alert_count(), 1)

    def test_bad_requests(self):
        api = self.api()
        self.assertEqual(self.get(api, "/v1/messages")[0], 400)
        self.assertEqual(self.get(api, "/v1/messages?id=1")[0], 400)
        self.assertEqual(self.get(api, "/v1/messages?ids=" + ",".join(map(str, range(101))))[0], 400)

    def test_new_tables_are_visible_but_text_is_not(self):
        names = self.get(self.api(), "/v1/meta")[1]["tables"]
        for table in ("servers", "categories", "forum_tags", "emojis", "message_stickers", "forwards"):
            self.assertIn(table, names)
        self.assertNotIn("texts", names)

    def test_changes_carry_the_new_columns(self):
        rows = self.get(self.api(), "/v1/changes?after=0")[1]["changes"]
        self.assertEqual([row["answer_id"] for row in rows if row["kind"] == "poll.vote.add"], [2])
        self.assertEqual([row["burst"] for row in rows if row["kind"] == "reaction.add"], [1])

    def test_too_many_waits_from_one_person_are_refused(self):
        api = self.api()
        api._waiting["k1"] = MAX_WAITING_PER_PERSON
        status, _ = self.get(api, "/v1/changes?after=99999&wait=5")
        self.assertEqual(status, 429)
        self.assertEqual(self.get(api, "/v1/changes?after=99999")[0], 200)   # 待たないなら入れる
        self.assertEqual(self.get(api, "/v1/meta")[0], 200)                  # 止めるわけではない

    def test_a_database_that_cannot_be_read_is_a_503_not_a_crash(self):   # 本体が止まって -wal が消えたとき（Linux で確かめた）
        api = self.api()

        def broken():
            raise sqlite3.OperationalError("attempt to write a readonly database")
        api._shared = broken
        status, body = self.get(api, "/v1/meta")
        self.assertEqual(status, 503)
        self.assertNotIn("readonly", str(body))

    def test_the_count_goes_back_down(self):
        ticks = iter(range(100))
        api = self.api(sleep=lambda seconds: None, clock=lambda: next(ticks))
        self.assertEqual(self.get(api, "/v1/changes?after=99999&wait=2")[0], 200)
        self.assertEqual(api._waiting["k1"], 0)


class FilePermissionTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "Linux の権限の話")
    def test_private_db_is_only_for_the_owner_even_with_a_group_umask(self):
        folder = Path(tempfile.mkdtemp())
        before = os.umask(0o027)
        self.addCleanup(os.umask, before)
        private = open_private(folder / "private.db")
        self.addCleanup(private.close)
        with private:
            private.execute("INSERT INTO state VALUES ('a', 'b')")
        for name in ("private.db", "private.db-wal", "private.db-shm"):
            self.assertEqual(stat.S_IMODE((folder / name).stat().st_mode), 0o600, name)
        shared = open_shared(folder / "shared.db")
        self.addCleanup(shared.close)
        self.assertEqual(stat.S_IMODE((folder / "shared.db").stat().st_mode), 0o640)   # API が読む

    @unittest.skipUnless(os.name == "posix", "Linux の権限の話")
    def test_a_wide_private_db_is_narrowed_when_opened(self):
        path = Path(tempfile.mkdtemp()) / "private.db"
        path.touch(mode=0o644)
        private = open_private(path)
        self.addCleanup(private.close)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


class BackfillTests(Base):
    def worker(self):
        self.days = []

        def run(config, now, days):
            self.days.append(days)
        config = Config(guild_id="1", channel_ids=("10",), cycle_minutes=(40,))
        return Worker(self.private, self.shared, config, self.data, run_cycle_job=run, roster_job=lambda excluded, now: None,
                      event_users=lambda event_id: [], log=lambda text: None)

    def request(self, *extra):
        (self.data / "neplector.toml").write_text('guild_id = "1"\nchannel_ids = ["10"]\n', encoding="utf-8")
        self.assertEqual(cli.main(["--data", str(self.data), "backfill", "--since", "2026-03-01", *extra]), 0)
        with self.private:
            self.private.execute("INSERT OR REPLACE INTO read_cursors VALUES ('t1', '2026-11-09T00:00:00+00:00')")

    def cursor(self):
        return self.private.execute("SELECT read_until FROM read_cursors").fetchone()[0]

    def test_no_reread_keeps_what_was_read(self):                        # AI の費用をかけずに、新しい列を埋める
        self.request("--no-reread")
        self.worker().tick(NOW)
        self.assertGreater(self.days[0], 200)
        self.assertEqual(self.cursor(), "2026-11-09T00:00:00+00:00")
        self.assertEqual(get_state(self.private, BACKFILL_NO_REREAD_KEY), "")

    def test_the_normal_one_still_reads_again(self):
        self.request()
        self.worker().tick(NOW)
        self.assertLess(self.cursor(), "2026-03-02")


class MigrationTests(unittest.TestCase):
    def test_an_old_file_gets_the_new_columns_and_keeps_its_rows(self):
        path = Path(tempfile.mkdtemp()) / "shared.db"
        old = sqlite3.connect(path)
        old.executescript("""
            CREATE TABLE reactions (message_id TEXT, emoji TEXT, user_id TEXT, PRIMARY KEY (message_id, emoji, user_id));
            INSERT INTO reactions VALUES ('m1', '👍', 'u1');
            CREATE TABLE changes (seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, kind TEXT, message_id TEXT, thread_id TEXT, channel_id TEXT, user_id TEXT, emoji TEXT, counted INTEGER);
            INSERT INTO changes (at, kind) VALUES ('2026-11-09T00:00:00+00:00', 'message.create');
            INSERT INTO sqlite_sequence SELECT 'x', 0 WHERE 0;
        """)
        old.close()
        shared = open_shared(path)
        self.addCleanup(shared.close)
        self.assertEqual(shared.execute("SELECT message_id, burst FROM reactions").fetchall(), [("m1", 0)])
        self.assertEqual(shared.execute("SELECT kind, burst, answer_id, event_id FROM changes").fetchall(), [("message.create", None, None, None)])
        shared.close()
        shared = open_shared(path)   # 2回開いても壊れない
        self.assertEqual(shared.execute("SELECT COUNT(*) FROM reactions").fetchone(), (1,))

    def test_the_schema_version_follows_the_code(self):
        path = Path(tempfile.mkdtemp()) / "shared.db"
        shared = open_shared(path)
        with shared:
            shared.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")
        shared.close()
        shared = open_shared(path)
        self.addCleanup(shared.close)
        from neplector.db import SCHEMA_VERSION
        self.assertEqual(shared.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone(), (str(SCHEMA_VERSION),))


if __name__ == "__main__":
    unittest.main()
