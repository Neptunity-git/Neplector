"""タスク 0012・0018・0020 の受け入れのテスト（Claude が書いた。実装担当は変えない）。
サービスの部分は ADR 0013、読み取りは ADR 0015（会話が落ち着いたら読む）で書き直した。"""

import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from neplector.config import Config, Service
from neplector.cycle import CycleResult, ServiceFailure, run_cycle, run_service
from neplector.db import open_private, open_shared
from neplector.llm import Usage

UTC = timezone.utc
NOW = datetime(2026, 10, 1, 13, 5, tzinfo=UTC)

READ_REPLY = json.dumps({
    "labels": [{"message": "m1", "label": "question"}, {"message": "m2", "label": "answer", "target_message": "m1"}],
    "topics": [{"name": "料理", "evidence": ["m1", "m2"]}],
}, ensure_ascii=False)


def add_message(private, shared, message_id, author_id, created_at, text, thread_id="t1"):
    with shared:
        shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES (?, ?, 'c1', ?, ?, NULL, 1, 0, 2)", (message_id, thread_id, author_id, created_at))
    with private:
        shared.execute("INSERT INTO texts VALUES (?, ?, ?, ?, NULL)", (message_id, thread_id, created_at, text))


class Fakes:
    def __init__(self, read_reply=READ_REPLY, fetch_error=None, command_outcomes=None, extra=()):
        self.read_prompts, self.names_prompts, self.commands, self.fetch_calls = [], [], [], []
        self.read_reply, self.fetch_error = read_reply, fetch_error
        self.command_outcomes = command_outcomes or {}   # コマンドの最初の語 → 終了コード、または出す例外
        self.extra = extra                                # 1回目の取り込みで足す発言（add_message の引数）

    def fetch(self, private, shared, excluded):
        self.fetch_calls.append(set(excluded))
        if self.fetch_error:
            raise self.fetch_error
        if len(self.fetch_calls) == 1:
            add_message(private, shared, "a1", "u1", "2026-10-01T02:00:00+00:00", "カレーの作り方は？")
            add_message(private, shared, "a2", "u2", "2026-10-01T03:00:00+00:00", "玉ねぎを炒めるよ")
            add_message(private, shared, "x1", "u9", "2026-10-01T04:00:00+00:00", "外れた人の発言")
            for args in self.extra:
                add_message(private, shared, *args)

    def read_llm(self, prompt):
        self.read_prompts.append(prompt)
        return self.read_reply

    def names_llm(self, prompt):
        self.names_prompts.append(prompt)
        return '{"groups": []}'

    def run_command(self, command, timeout):
        self.commands.append((command, timeout))
        outcome = self.command_outcomes.get(command[0], 0)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(returncode=outcome)


class RunCycleTests(unittest.TestCase):
    def setUp(self, **config) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        self.config = Config(guild_id="1", channel_ids=("3",), excluded_ids=("u9",),
                             services=(Service("svc-a", ("a-cmd", "run"), (10,)), Service("svc-b", ("b-cmd",), (10,), 30)), **config)

    def run_once(self, fakes, usages=()):
        return run_cycle(self.private, self.shared, self.config, NOW, fakes.fetch, fakes.read_llm, fakes.names_llm, usages)

    def rows(self, sql):
        return self.shared.execute(sql).fetchall()

    def read_through(self):
        return self.shared.execute("SELECT value FROM meta WHERE key = 'read_through'").fetchone()

    def test_one_cycle(self) -> None:
        fakes = Fakes()
        usage = Usage(calls=3, input_tokens=1_000_000, output_tokens=0)
        result = self.run_once(fakes, [(usage, "claude-sonnet-5-5")])
        self.assertEqual(result, CycleResult(
            run_id=1, status="ok", error=None, conversations=1, transcripts=1, failed=0, topics_refreshed=False,
            read_through=NOW))
        self.assertEqual(fakes.commands, [])                                # サービスは serve が時刻に動かす（ADR 0024 判断4）
        self.assertEqual(fakes.fetch_calls, [{"u9"}])                       # 設定で外した人を、取り込みの前に一覧に入れる
        self.assertEqual(self.private.execute("SELECT user_id, source FROM excluded").fetchall(), [("u9", "config")])
        self.assertEqual(self.rows("SELECT message_id FROM messages ORDER BY message_id"), [("a1",), ("a2",)])   # x1 は消える
        self.assertNotIn("外れた人の発言", fakes.read_prompts[0])
        # 読み取りは会話ごと：window_start・window_end は会話の最初と最後の発言の時刻
        self.assertEqual(self.rows("SELECT window_start, window_end, prompt_version FROM readings"),
                         [("2026-10-01T02:00:00+00:00", "2026-10-01T03:00:00+00:00", "2")])
        self.assertEqual(self.rows("SELECT message_id, label FROM labels ORDER BY rowid"), [("a1", "question"), ("a2", "answer")])
        self.assertEqual(self.rows("SELECT * FROM topic_names"), [("料理", "料理")])   # 名前が1つなので AI は呼ばない
        self.assertEqual(fakes.names_prompts, [])
        self.assertEqual(self.rows("SELECT day, user_id, messages FROM daily_stats ORDER BY user_id"),
                         [("2026-10-01", "u1", 1), ("2026-10-01", "u2", 1)])
        self.assertEqual(self.rows("SELECT day, user_id, label, count FROM daily_labels ORDER BY user_id"),
                         [("2026-10-01", "u1", "question", 1), ("2026-10-01", "u2", "answer", 1)])
        self.assertEqual(self.rows("SELECT * FROM runs"),
                         [(1, "2026-10-01T13:05:00+00:00", "2026-10-01T13:05:00+00:00", "ok", 1, 3, 2.0)])
        self.assertEqual(self.read_through(), ("2026-10-01T13:05:00+00:00",))   # まだ読んでいない発言が無いので、今の時刻まで
        self.assertEqual(self.private.execute("SELECT * FROM read_cursors").fetchall(), [("t1", "2026-10-01T03:00:00+00:00")])

    def test_a_conversation_still_going_is_not_read_yet(self) -> None:
        fakes = Fakes(extra=[("b1", "u1", "2026-10-01T12:00:00+00:00", "映画みた？", "t2")])   # 1時間5分前
        result = self.run_once(fakes)
        self.assertEqual((result.conversations, result.read_through), (1, datetime(2026, 10, 1, 12, 0, tzinfo=UTC)))
        self.assertEqual(self.read_through(), ("2026-10-01T12:00:00+00:00",))   # ここより前は、全部読み終わっている
        self.assertEqual(len(fakes.read_prompts), 1)

    def test_settings_change_when_a_conversation_has_settled(self) -> None:
        self.setUp(settle_hours=1)
        fakes = Fakes(extra=[("b1", "u1", "2026-10-01T12:00:00+00:00", "映画みた？", "t2")])
        result = self.run_once(fakes)
        # 1時間で区切るので、t1 の a1（2時）と a2（3時）も別の会話になる。t2 の b1 も読む
        self.assertEqual((result.conversations, result.read_through), (3, NOW))

    def test_known_topics_are_passed_to_the_reading(self) -> None:
        with self.shared:
            self.shared.execute("INSERT INTO readings VALUES (99, 'a', 'b', 'm', '1', 'c')")
            self.shared.execute("INSERT INTO segments VALUES (99, 99, NULL)")
            self.shared.executemany("INSERT INTO segment_messages VALUES (99, ?)", [("old1",), ("old2",)])
            self.shared.executemany("INSERT INTO topic_mentions VALUES (99, ?, ?)", [("映画", "old1"), ("映画", "old2"), ("大学", "old1")])
        fakes = Fakes()
        self.run_once(fakes)
        self.assertIn("すでにある話題：映画、大学。", fakes.read_prompts[0])   # 多い順

    def test_second_cycle_has_nothing_to_read(self) -> None:
        fakes = Fakes()
        self.run_once(fakes)
        fakes.read_prompts.clear()
        result = self.run_once(fakes)                                           # 2回目の取り込みでは、新しい発言は無い
        self.assertEqual((result.run_id, result.status, result.conversations, result.transcripts), (2, "ok", 0, 0))
        self.assertEqual(fakes.read_prompts, [])
        self.assertEqual(self.rows("SELECT run_id, status, conversations_read, ai_calls, cost_usd FROM runs WHERE run_id = 2"),
                         [(2, "ok", 0, 0, None)])

    def test_a_failure_stops_the_cycle(self) -> None:
        fakes = Fakes(fetch_error=OSError("ネットワークなし"))
        result = self.run_once(fakes)
        self.assertEqual((result.status, result.read_through), ("error", None))
        self.assertIn("ネットワークなし", result.error)
        self.assertEqual(fakes.read_prompts, [])
        self.assertEqual(self.rows("SELECT status, finished_at FROM runs"), [("error", "2026-10-01T13:05:00+00:00")])
        self.assertIsNone(self.read_through())                                  # 失敗したときは書かない

    def test_a_service_failure_is_returned_not_raised(self) -> None:
        cases = {
            "exit code": (1, "終了コード 1"),
            "not found": (FileNotFoundError(2, "No such file or directory"), "起動できませんでした（FileNotFoundError: "),
            "timeout": (subprocess.TimeoutExpired(["a-cmd"], 600), "10分で終わらず止めました"),
            "other": (OSError("起動の失敗"), "起動できませんでした（OSError: 起動の失敗）"),
        }
        service = self.config.services[0]
        for case, (outcome, reason) in cases.items():
            with self.subTest(case=case):
                fakes = Fakes(command_outcomes={"a-cmd": outcome})
                failure = run_service(service, fakes.run_command)
                self.assertEqual(fakes.commands, [(["a-cmd", "run"], 600)])
                self.assertEqual(failure.name, "svc-a")
                self.assertTrue(failure.reason.startswith(reason), failure.reason)
        self.assertIsNone(run_service(service, Fakes().run_command))
        self.assertEqual(run_service(self.config.services[1], Fakes(command_outcomes={"b-cmd": 2}).run_command),
                         ServiceFailure("svc-b", "終了コード 2"))

    def test_unreadable_replies_are_not_read_again(self) -> None:
        fakes = Fakes(read_reply="だめ")
        result = self.run_once(fakes)
        self.assertEqual((result.status, result.conversations, result.transcripts, result.failed), ("ok", 1, 1, 1))
        self.assertEqual(self.rows("SELECT * FROM readings"), [])
        self.assertEqual(self.private.execute("SELECT * FROM read_cursors").fetchall(), [("t1", "2026-10-01T03:00:00+00:00")])
        self.assertEqual(self.read_through(), ("2026-10-01T13:05:00+00:00",))   # 読めなかった会話は読み直さない（失敗の数で知らせる）


if __name__ == "__main__":
    unittest.main()
