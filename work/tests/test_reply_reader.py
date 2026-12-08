"""応答先の読み取り（ADR 0030）：返信ボタン・速報・確定。AI は偽物、会話は架空のもの。"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.config import Config, ConfigError, load_config
from neplector.cycle import run_cycle
from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event
from neplector.ledger import save_threads
from neplector.models import Message, Thread
from neplector.private_state import get_state
from neplector.purge import delete_messages, purge_user
from neplector.reply_links import save_ai_reply
from neplector.reply_reader import (QUICK_SINCE_KEY, QuickReader, build_reply_prompt, due_threads, parse_answers,
                                    pending_messages, read_replies, read_settled_replies)
from neplector.serve import Worker

UTC = timezone.utc
T0 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
TIMES, OTHER = "1000000000000000000", "2000000000000000000"


def answer(*items):
    return json.dumps({"messages": [{"message": local, "type": kind, "to": to} for local, kind, to in items]})


def message(message_id, minute=0, author="u1", text="架空の発言", reply_to=None):
    return Message(message_id, author, False, 19 if reply_to else 0, text, T0 + timedelta(minutes=minute), reply_to, (), False)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.directory = directory
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        self.prompts, self.replies = [], []

    def llm(self, prompt):
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def save(self, *messages, thread="t1", channel=TIMES):
        save_threads(self.private, self.shared, [Thread(thread, channel, "架空の題名", (), T0, tuple(messages), "u1")], set(), T0)

    def links(self):
        return self.shared.execute("SELECT message_id, kind, parent_id, source FROM reply_links ORDER BY message_id").fetchall()

    def config(self, **values):
        return Config(guild_id="g1", forum_ids=(TIMES,), channel_ids=(OTHER,), quick_channel_ids=(TIMES,), **values)


class ParseTests(unittest.TestCase):
    def test_kinds_and_parents(self) -> None:
        self.assertEqual(parse_answers(answer(("m1", "new", []), ("m2", "continuation", ["m1"]), ("m3", "reply", ["m2"]))),
                         {"m1": ("new", None), "m2": ("continuation", "m1"), "m3": ("reply", "m2")})

    def test_the_latest_of_several_parents_is_kept(self) -> None:   # 機械の確かめ（ADR 0030）
        self.assertEqual(parse_answers(answer(("m5", "reply", ["m1", "m3", "m2"])))["m5"], ("reply", "m3"))

    def test_parents_must_be_earlier(self) -> None:
        self.assertEqual(parse_answers(answer(("m2", "reply", ["m2", "m3"])))["m2"], ("reply", None))
        self.assertEqual(parse_answers(answer(("m2", "reply", ["m1", "m9"])))["m2"], ("reply", "m1"))

    def test_new_never_has_a_parent(self) -> None:
        self.assertEqual(parse_answers(answer(("m2", "new", ["m1"])))["m2"], ("new", None))

    def test_a_strange_kind_is_unknown(self) -> None:
        self.assertEqual(parse_answers(answer(("m2", "maybe", ["m1"])))["m2"], ("unknown", None))

    def test_text_around_the_json_is_ignored(self) -> None:
        self.assertEqual(parse_answers("はい\n" + answer(("m1", "new", [])) + "\n以上")["m1"], ("new", None))

    def test_unreadable_answers_are_errors(self) -> None:
        for text in ("読めません", "{壊れた}", '{"other": []}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_answers(text)

    def test_prompt_names_where_to_start_and_no_service(self) -> None:   # ADR 0001
        prompt = build_reply_prompt("m1 メンバーA 10:00: 架空", "m1")
        self.assertIn("m1 から後の発言だけ", prompt)
        for word in ("times", "町", "表彰", "Neptopia", "同期"):
            self.assertNotIn(word, prompt)


class ButtonTests(Base):
    def test_a_button_decides_the_parent_at_once(self) -> None:
        self.save(message("m1"), message("m2", 1, reply_to="m1"))
        self.assertEqual(self.links(), [("m2", "reply", "m1", "button")])

    def test_saved_only_once_and_the_change_is_told(self) -> None:
        self.save(message("m1"), message("m2", 1, reply_to="m1"))
        self.save(message("m1"), message("m2", 1, reply_to="m1"))
        self.assertEqual(self.shared.execute("SELECT message_id, user_id FROM changes WHERE kind = 'reply.set'").fetchall(), [("m2", "u1")])

    def test_a_bot_reply_is_not_recorded(self) -> None:
        bot = Message("m2", "b1", True, 19, "bot", T0, "m1", (), False)
        self.save(message("m1"), bot)
        self.assertEqual(self.links(), [])

    def test_from_the_gateway_too(self) -> None:
        handle_event(self.private, self.shared, "MESSAGE_CREATE",
                     {"id": "m2", "channel_id": OTHER, "guild_id": "g1", "author": {"id": "u1"}, "content": "架空", "type": 19,
                      "timestamp": T0.isoformat(), "message_reference": {"message_id": "m1"}}, T0,
                     guild_id="g1", tracked=set(), excluded=set(), last_alive=None, event_users=lambda e: [], channel_ids=(OTHER,), forum_ids=())
        self.assertEqual(self.links(), [("m2", "reply", "m1", "button")])


class DeleteTests(Base):
    def test_a_deleted_message_loses_its_row_and_children_lose_the_parent(self) -> None:   # ADR 0030 判断4
        self.save(message("m1"), message("m2", 1, reply_to="m1"), message("m3", 2))
        save_ai_reply(self.shared, "m3", "reply", "m2", T0, "model", "1")
        delete_messages(self.private, self.shared, ["m2"])
        self.assertEqual(self.links(), [("m3", "reply", None, "ai")])

    def test_an_excluded_person_leaves_no_row(self) -> None:
        self.save(message("m1", author="u9"), message("m2", 1, reply_to="m1"))
        purge_user(self.private, self.shared, "u9")
        self.assertEqual(self.links(), [("m2", "reply", None, "button")])

    def test_a_message_deleted_while_waiting_for_the_ai_is_not_written(self) -> None:
        self.assertFalse(save_ai_reply(self.shared, "m404", "new", None, T0, "model", "1"))
        self.save(message("m1"))
        save_ai_reply(self.shared, "m1", "reply", "m404", T0, "model", "1")
        self.assertEqual(self.links(), [("m1", "reply", None, "ai")])


class PendingTests(Base):
    def test_only_new_readable_messages_without_a_button(self) -> None:
        since = (T0 + timedelta(minutes=1)).isoformat()
        attachment = Message("m4", "u1", False, 0, "", T0 + timedelta(minutes=3), None, (), True)
        self.save(message("m0", 0), message("m1", 1), message("m2", 2, reply_to="m1"), attachment, message("m5", 4))
        self.save(message("x1", 2), thread="c1", channel=OTHER)
        save_ai_reply(self.shared, "m5", "new", None, T0, "model", "1")
        self.assertEqual({thread: [row[0] for row in rows] for thread, rows in pending_messages(self.shared, (TIMES,), since).items()},
                         {"t1": ["m1"]})

    def test_a_service_webhook_message_is_not_read(self) -> None:   # 前後の発言としては残る（ADR 0061 の追記）
        since = T0.isoformat()
        self.save(message("m1", 0), message("m2", 1, author="u2"), message("m3", 2))
        self.shared.execute("UPDATE messages SET webhook_id = 'w1' WHERE message_id = 'm2'")
        self.shared.execute("UPDATE messages SET webhook_id = 'w9' WHERE message_id = 'm3'")   # 登録していない Webhook
        self.assertEqual([row[0] for row in pending_messages(self.shared, (TIMES,), since, service_webhooks=("w1",))["t1"]], ["m1", "m3"])
        self.assertEqual([row[0] for row in pending_messages(self.shared, (TIMES,), since)["t1"]], ["m1", "m2", "m3"])

    def test_waiting_for_a_quiet_moment(self) -> None:
        pending = {"t1": [("m1", T0), ("m2", T0 + timedelta(minutes=1))]}
        quiet, longest = timedelta(minutes=2), timedelta(minutes=5)
        self.assertEqual(due_threads(pending, T0 + timedelta(minutes=2), quiet, longest), {})
        self.assertIn("t1", due_threads(pending, T0 + timedelta(minutes=3), quiet, longest))

    def test_a_long_burst_is_read_after_the_longest_wait(self) -> None:
        pending = {"t1": [("m1", T0), ("m2", T0 + timedelta(minutes=5))]}
        self.assertIn("t1", due_threads(pending, T0 + timedelta(minutes=5), timedelta(minutes=2), timedelta(minutes=5)))


class ReadTests(Base):
    def read(self, ids, excluded=frozenset()):
        rows = self.shared.execute("SELECT thread_id, message_id, created_at FROM messages ORDER BY created_at").fetchall()
        targets = {}
        for thread_id, message_id, created_at in rows:
            if message_id in ids:
                targets.setdefault(thread_id, []).append((message_id, datetime.fromisoformat(created_at)))
        return read_replies(self.private, self.shared, self.llm, "model", T0 + timedelta(hours=1), set(excluded), targets)

    def test_answers_are_saved_as_message_ids(self) -> None:
        self.save(message("a"), message("b", 1), message("c", 2, author="u2"))
        self.replies = [answer(("m2", "continuation", ["m1"]), ("m3", "reply", ["m1", "m2"]))]
        result = self.read({"b", "c"})
        self.assertEqual(result.decided, 2)
        self.assertEqual(self.links(), [("b", "continuation", "a", "ai"), ("c", "reply", "b", "ai")])
        self.assertIn("m2 から後の発言だけ", self.prompts[0])
        self.assertEqual(self.shared.execute("SELECT model, prompt_version FROM reply_links LIMIT 1").fetchone(), ("model", "1"))
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM changes WHERE kind = 'reply.set'").fetchone()[0], 2)

    def test_real_names_never_reach_the_ai(self) -> None:
        self.save(message("a", author="123456789", text="<@987654321> 架空"), message("b", 1, author="987654321"))
        self.replies = [answer(("m1", "new", []), ("m2", "reply", ["m1"]))]
        self.read({"a", "b"})
        self.assertNotIn("123456789", self.prompts[0])
        self.assertNotIn("987654321", self.prompts[0])

    def test_answers_for_context_or_unknown_numbers_are_ignored(self) -> None:
        self.save(message("a"), message("b", 1))
        self.replies = [answer(("m1", "reply", []), ("m2", "reply", ["m9"]), ("m7", "new", []))]
        self.read({"b"})
        self.assertEqual(self.links(), [("b", "reply", None, "ai")])

    def test_a_message_the_ai_skipped_is_closed_not_read_forever(self) -> None:
        self.save(message("a"), message("b", 1))
        self.replies = [answer(("m1", "new", []))]
        self.read({"a", "b"})
        self.assertEqual(self.links(), [("a", "new", None, "ai"), ("b", "unknown", None, "ai")])

    def test_an_unreadable_answer_is_asked_once_more_then_closed(self) -> None:
        self.save(message("a"))
        self.replies = ["読めません", "まだ読めません"]
        result = self.read({"a"})
        self.assertEqual((len(self.prompts), result.failed), (2, 1))
        self.assertEqual(self.links(), [("a", "unknown", None, "ai")])

    def test_a_retry_can_succeed(self) -> None:
        self.save(message("a"))
        self.replies = ["読めません", answer(("m1", "new", []))]
        self.read({"a"})
        self.assertEqual(self.links(), [("a", "new", None, "ai")])

    def test_a_message_without_text_is_closed_without_the_ai(self) -> None:
        self.save(message("a"))
        with self.private:
            self.shared.execute("DELETE FROM texts")
        self.read({"a"})
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.links(), [("a", "unknown", None, "ai")])

    def test_only_twenty_messages_of_context_and_the_first_one(self) -> None:
        self.save(*[message(f"a{n:02}", n) for n in range(30)])
        self.replies = [answer(("m22", "new", []))]
        self.read({"a29"})
        lines = [line for line in self.prompts[0].split("以下が会話の記録です。\n")[1].split("\n") if line.startswith("m")]
        self.assertEqual(len(lines), 22)                             # 最初の発言 ＋ 直前の20件 ＋ 読む発言


class QuickReaderTests(Base):
    def reader(self, logs=None):
        return QuickReader(self.private, self.shared, self.llm, self.config(), lambda: set(), log=(logs if logs is not None else []).append)

    def test_old_messages_are_not_read_on_the_first_run(self) -> None:   # 過去の分をまとめて読まない（費用）
        self.save(message("old"))
        self.reader().run(T0 + timedelta(hours=1))
        self.assertEqual(self.prompts, [])
        self.assertEqual(get_state(self.private, QUICK_SINCE_KEY), (T0 + timedelta(hours=1)).isoformat())

    def test_reads_after_a_quiet_moment_and_only_once(self) -> None:
        reader = self.reader()
        reader.run(T0 - timedelta(minutes=1))                        # 読み始める
        self.save(message("a", 0), message("b", 1))
        self.replies = [answer(("m1", "new", []), ("m2", "continuation", ["m1"]))]
        reader.run(T0 + timedelta(minutes=2))                        # まだ静かになっていない
        self.assertEqual(self.prompts, [])
        reader.run(T0 + timedelta(minutes=3))
        self.assertEqual(len(self.prompts), 1)
        reader.run(T0 + timedelta(minutes=4))                        # もう決まったので、AI を呼ばない
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.links(), [("a", "new", None, "ai"), ("b", "continuation", "a", "ai")])

    def test_other_channels_wait_for_the_settled_reading(self) -> None:
        reader = self.reader()
        reader.run(T0 - timedelta(minutes=1))
        self.save(message("x"), thread="c1", channel=OTHER)
        reader.run(T0 + timedelta(minutes=30))
        self.assertEqual(self.prompts, [])

    def test_a_network_failure_waits_ten_minutes_then_reads_again(self) -> None:   # 毎分失敗して費用を増やさない
        logs, reader = [], None
        reader = self.reader(logs)
        reader.run(T0 - timedelta(minutes=1))
        self.save(message("a"))
        self.replies = [OSError("つながらない"), answer(("m1", "new", []))]
        reader.run(T0 + timedelta(minutes=3))
        self.assertEqual(self.links(), [])
        reader.run(T0 + timedelta(minutes=4))
        self.assertEqual(len(self.prompts), 1)
        reader.run(T0 + timedelta(minutes=13))
        self.assertEqual(self.links(), [("a", "new", None, "ai")])
        self.assertEqual(len([line for line in logs if "失敗" in line]), 1)

    def test_messages_written_while_stopped_are_read_together(self) -> None:   # ADR 0030 判断2
        reader = self.reader()
        reader.run(T0 - timedelta(minutes=1))
        self.save(message("a", 0), message("b", 60))
        self.replies = [answer(("m1", "new", []), ("m2", "new", []))]
        reader.run(T0 + timedelta(hours=5))
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(len(self.links()), 2)


class WorkerTests(Base):
    def test_every_minute_and_failures_do_not_stop_the_cycle(self) -> None:
        calls, cycles, logs = [], [], []

        def quick(now):
            calls.append(now)
            raise RuntimeError("壊れた")

        worker = Worker(self.private, self.shared, self.config(cycle_minutes=(40,)), self.directory,
                        run_cycle_job=lambda cfg, now, days: cycles.append(now), roster_job=lambda excluded, now: None,
                        event_users=lambda event_id: [], log=logs.append, quick_job=quick)
        worker.tick(T0)
        worker.tick(T0 + timedelta(minutes=1))
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(cycles), 1)
        self.assertEqual(len([line for line in logs if "速報に失敗" in line]), 2)


class SettledTests(Base):
    def test_other_channels_are_read_after_they_settle_and_quick_ones_are_not(self) -> None:
        config = self.config()
        read_settled_replies(self.private, self.shared, self.llm, config, T0 - timedelta(minutes=1), set())   # 読み始める
        self.save(message("x", 0), thread="c1", channel=OTHER)
        self.save(message("t", 0), thread="t1", channel=TIMES)
        read_settled_replies(self.private, self.shared, self.llm, config, T0 + timedelta(hours=1), set())   # まだ落ち着いていない
        self.assertEqual(self.prompts, [])
        self.replies = [answer(("m1", "new", []))]
        read_settled_replies(self.private, self.shared, self.llm, config, T0 + timedelta(hours=3), set())
        self.assertEqual(self.links(), [("x", "new", None, "ai")])

    def test_the_cycle_reads_them_after_the_labels(self) -> None:
        config = self.config()
        calls = []

        def fetch(private, shared, excluded):
            calls.append("fetch")

        def llm(prompt):
            calls.append("reply" if "どの発言を受けて" in prompt else "other")
            return answer(("m1", "new", []))

        run_cycle(self.private, self.shared, config, T0 - timedelta(minutes=1), fetch, llm, llm)
        self.save(message("x", 0), thread="c1", channel=OTHER)
        run_cycle(self.private, self.shared, config, T0 + timedelta(hours=3), fetch, llm, llm)
        self.assertIn("reply", calls)
        self.assertEqual(self.links(), [("x", "new", None, "ai")])


class ConfigTests(unittest.TestCase):
    def load(self, text):
        path = Path(tempfile.mkdtemp()) / "neplector.toml"
        path.write_text('guild_id = "1"\nforum_ids = ["2"]\nchannel_ids = ["3"]\n' + text, encoding="utf-8")
        return load_config(path)

    def test_defaults(self) -> None:
        config = self.load("")
        self.assertEqual((config.quick_channel_ids, config.quick_quiet_seconds, config.quick_max_wait_seconds), ((), 120, 300))

    def test_values(self) -> None:
        config = self.load('quick_channel_ids = ["2"]\nquick_quiet_seconds = 60\nquick_max_wait_seconds = 240\n')
        self.assertEqual((config.quick_channel_ids, config.quick_quiet_seconds, config.quick_max_wait_seconds), (("2",), 60, 240))

    def test_a_channel_not_read_cannot_be_quick(self) -> None:      # 読んでいないチャンネルを AI に渡さない
        with self.assertRaises(ConfigError):
            self.load('quick_channel_ids = ["9"]\n')

    def test_a_channel_read_by_category_can_be_quick(self) -> None:   # カテゴリで読むチャンネルは、設定に ID が無い
        config = self.load('quick_channel_ids = ["9"]\n[[servers]]\nguild_id = "4"\ncategory_ids = ["8"]\n')
        self.assertEqual(config.quick_channel_ids, ("9",))


if __name__ == "__main__":
    unittest.main()
