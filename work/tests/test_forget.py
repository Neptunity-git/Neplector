"""タスク 0028 の受け入れのテスト（Claude が書いた。実装担当は変えない）。外れた人・消された発言とスレッドを、サービスに「忘れて」と伝える
（ADR 0019 判断4）。架空のデータで確かめる。"""

import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.config import Service
from neplector.cycle import ServiceFailure
from neplector.db import open_private, open_shared
from neplector.forget import deliver_forgets
from neplector.private_state import add_excluded, queue_forget, remove_excluded
from neplector.purge import delete_messages, delete_thread, purge_user

NOW = datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc)
KEEPER = Service("keeper", ("python3", "-m", "keeper", "update"), (10,), 3, ("python3", "-m", "keeper", "forget"))
OTHER = Service("other", ("other", "update"), (22,), 10, ("other", "forget"))
PLAIN = Service("plain", ("plain",), (4,))                       # 忘れるコマンドを置いていない


class FakeRun:
    """subprocess.run の代わり。呼ばれ方を覚え、名前ごとに決めた結果を返す。"""

    def __init__(self, results=None):
        self.calls, self.results = [], results or {}

    def __call__(self, command, *, input, text, timeout):
        self.calls.append({"command": command, "items": json.loads(input)["forget"], "text": text, "timeout": timeout})
        result = self.results.get(command[0], 0)
        if isinstance(result, Exception):
            raise result
        return subprocess.CompletedProcess(command, result)


class ForgetTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES ('t1', 'c1', 'u1', '2026-10-01T00:00:00+00:00', '料理', '[]')")
            for message_id, author in (("m1", "u1"), ("m2", "u2"), ("m3", "u2")):
                self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, "
                                    "has_attachments, length) VALUES (?, 't1', 'c1', ?, '2026-10-01T02:00:00+00:00', NULL, 1, 0, 2)",
                                    (message_id, author))
        with self.private:
            self.shared.execute("INSERT INTO texts VALUES ('m4', 't1', '2026-10-01T02:00:00+00:00', 'テキスト', NULL)")   # 本文だけにある

    def queue(self):
        return [tuple(row) for row in self.private.execute("SELECT kind, target_id FROM forget_queue ORDER BY seq")]

    # 待ち行列に入れる

    def test_a_new_exclusion_is_queued_once(self) -> None:
        self.assertTrue(add_excluded(self.private, "u2", "config", NOW))
        self.assertFalse(add_excluded(self.private, "u2", "config", NOW))       # 毎時の処理で何度も呼ばれる
        self.assertTrue(add_excluded(self.private, "u5", "command", NOW))
        self.assertTrue(remove_excluded(self.private, "u5"))
        self.assertTrue(add_excluded(self.private, "u5", "command", NOW))        # 戻ってから、また外れた
        self.assertEqual(self.queue(), [("user", "u2"), ("user", "u5"), ("user", "u5")])
        self.assertEqual(self.private.execute("SELECT queued_at FROM forget_queue LIMIT 1").fetchone()[0], NOW.isoformat())

    def test_deleted_messages_are_queued_only_if_they_were_recorded(self) -> None:
        delete_messages(self.private, self.shared, ["m1", "m4", "m9"])           # m9 は読んでいないチャンネルの発言
        delete_messages(self.private, self.shared, ["m1"])                       # もう無いので、入れない
        self.assertEqual(self.queue(), [("message", "m1"), ("message", "m4")])

    def test_a_deleted_thread_is_queued_with_its_messages(self) -> None:
        delete_thread(self.private, self.shared, "t1")
        delete_thread(self.private, self.shared, "t9")                           # 台帳に無いスレッド
        queued = self.queue()
        self.assertEqual(sorted(queued[:-1]), [("message", "m1"), ("message", "m2"), ("message", "m3"), ("message", "m4")])
        self.assertEqual(queued[-1], ("thread", "t1"))

    def test_purging_every_hour_does_not_repeat(self) -> None:
        purge_user(self.private, self.shared, "u2")
        purge_user(self.private, self.shared, "u2")                              # 外れた人は、毎時の処理で消し直す
        self.assertEqual(self.queue(), [("message", "m2"), ("message", "m3")])   # 人そのものは、外れたときに入る（add_excluded）

    def test_queue_forget_directly(self) -> None:
        queue_forget(self.private, "thread", ["t7", "t8"], NOW)
        queue_forget(self.private, "message", [], NOW)
        self.assertEqual(self.queue(), [("thread", "t7"), ("thread", "t8")])
        with self.assertRaises(ValueError):
            queue_forget(self.private, "role", ["r1"], NOW)

    # サービスに伝える

    def test_deliver_to_services_with_a_forget_command(self) -> None:
        queue_forget(self.private, "user", ["u2"], NOW)
        queue_forget(self.private, "message", ["m2", "m3"], NOW)
        run = FakeRun()
        self.assertEqual(deliver_forgets(self.private, (KEEPER, PLAIN, OTHER), run), [])
        self.assertEqual([call["command"] for call in run.calls],
                         [["python3", "-m", "keeper", "forget"], ["other", "forget"]])
        self.assertEqual(run.calls[0]["items"], [{"kind": "user", "id": "u2"}, {"kind": "message", "id": "m2"}, {"kind": "message", "id": "m3"}])
        self.assertEqual((run.calls[0]["text"], run.calls[0]["timeout"], run.calls[1]["timeout"]), (True, 180, 600))
        self.assertEqual(self.queue(), [])                                       # 全部のサービスに伝えたら、残さない
        deliver_forgets(self.private, (KEEPER, PLAIN, OTHER), run)
        self.assertEqual(len(run.calls), 2)                                      # 伝えるものが無ければ、呼ばない

    def test_a_failed_service_is_asked_again(self) -> None:
        queue_forget(self.private, "user", ["u2"], NOW)
        run = FakeRun({"other": 1})
        self.assertEqual(deliver_forgets(self.private, (KEEPER, OTHER), run), [ServiceFailure("other", "終了コード 1")])
        self.assertEqual(self.queue(), [("user", "u2")])                         # まだ伝わっていないサービスがある
        queue_forget(self.private, "message", ["m1"], NOW)
        run.results = {}
        self.assertEqual(deliver_forgets(self.private, (KEEPER, OTHER), run), [])
        self.assertEqual([(call["command"][0], [item["id"] for item in call["items"]]) for call in run.calls],
                         [("python3", ["u2"]), ("other", ["u2"]),
                          ("python3", ["m1"]), ("other", ["u2", "m1"])])         # 伝わったものは、もう送らない
        self.assertEqual(self.queue(), [])

    def test_timeouts_and_start_failures(self) -> None:
        queue_forget(self.private, "user", ["u2"], NOW)
        run = FakeRun({"python3": subprocess.TimeoutExpired("python3", 180), "other": FileNotFoundError("other が無い")})
        failures = deliver_forgets(self.private, (KEEPER, OTHER), run)
        self.assertEqual(failures[0], ServiceFailure("keeper", "3分で終わらず止めました"))
        self.assertEqual(failures[1].name, "other")
        self.assertTrue(failures[1].reason.startswith("起動できませんでした（FileNotFoundError"))
        self.assertEqual(self.queue(), [("user", "u2")])

    def test_without_forget_commands_nothing_is_kept(self) -> None:
        queue_forget(self.private, "user", ["u2"], NOW)
        run = FakeRun()
        self.assertEqual(deliver_forgets(self.private, (PLAIN,), run), [])
        self.assertEqual((run.calls, self.queue()), ([], []))

    def test_a_removed_service_does_not_hold_the_queue(self) -> None:
        queue_forget(self.private, "user", ["u2"], NOW)
        deliver_forgets(self.private, (KEEPER, OTHER), FakeRun({"other": 1}))
        deliver_forgets(self.private, (KEEPER,), FakeRun())                     # other を設定から外した
        self.assertEqual(self.queue(), [])

    def test_a_new_service_gets_what_is_still_queued(self) -> None:
        queue_forget(self.private, "user", ["u2"], NOW)
        deliver_forgets(self.private, (KEEPER,), FakeRun())
        queue_forget(self.private, "user", ["u3"], NOW)
        run = FakeRun()
        deliver_forgets(self.private, (KEEPER, OTHER), run)
        self.assertEqual([(call["command"][0], [item["id"] for item in call["items"]]) for call in run.calls],
                         [("python3", ["u3"]), ("other", ["u3"])])

    def test_large_queues_go_in_batches_of_500(self) -> None:
        queue_forget(self.private, "message", [f"x{i}" for i in range(1200)], NOW)
        run = FakeRun()
        for _ in range(4):
            deliver_forgets(self.private, (KEEPER,), run)
        self.assertEqual([len(call["items"]) for call in run.calls], [500, 500, 200])
        self.assertEqual(run.calls[1]["items"][0], {"kind": "message", "id": "x500"})
        self.assertEqual(self.queue(), [])


if __name__ == "__main__":
    unittest.main()
