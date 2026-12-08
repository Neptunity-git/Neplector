"""常駐（serve.py）の仕事のスレッド：時刻の仕事・知らせの受け渡し・鍵・除外の一覧のファイル（design/serve.md）。架空のデータで確かめる。"""

import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.bot import DISCONNECTED, RESUMED
from neplector.config import Config, Service
from neplector.cycle import ServiceFailure
from neplector.db import open_private, open_shared
from neplector.ledger import save_threads
from neplector.models import Message, Thread
from neplector.private_state import add_excluded, get_state, read_excluded_file, set_state
from neplector.serve import ALIVE_KEY, BACKFILL_KEY, INTENTS, KINDS, AlreadyRunning, Worker, hold_lock, run_forever

UTC = timezone.utc
JST = timezone(timedelta(hours=9))


def jst(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=JST)


class ExcludedFileTests(unittest.TestCase):
    def write(self, data) -> Path:
        path = Path(tempfile.mkdtemp()) / "excluded.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return path

    def test_shapes(self) -> None:
        self.assertEqual(read_excluded_file(self.write(["1", 2])), {"1", "2"})
        self.assertEqual(read_excluded_file(self.write({"users": ["3"]})), {"3"})
        self.assertEqual(read_excluded_file(self.write({"users": []})), set())

    def test_unreadable_files_are_errors(self) -> None:          # 黙って空にすると、外れた人を取りこぼす
        for data in ("{壊れた", {"people": ["1"]}, [["1"]]):
            with self.subTest(data=data), self.assertRaises(ValueError):
                read_excluded_file(self.write(data))
        with self.assertRaises(OSError):
            read_excluded_file(Path(tempfile.mkdtemp()) / "none.json")


class LockTests(unittest.TestCase):
    def test_only_one_holder(self) -> None:
        path = Path(tempfile.mkdtemp()) / "serve.lock"
        first = hold_lock(path)
        with self.assertRaises(AlreadyRunning):
            hold_lock(path)
        first.close()
        hold_lock(path).close()                                      # 外れたら、また持てる


class WorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        self.private = open_private(self.directory / "private.db")
        self.shared = open_shared(self.directory / "shared.db")
        self.cycles, self.rosters = [], []

    def worker(self, **config) -> Worker:
        config = Config(guild_id="g1", channel_ids=("3",), voice_channel_ids=("v1",), recheck_hour=4, **{"cycle_minutes": (40,), **config})
        return Worker(self.private, self.shared, config, self.directory,
                      run_cycle_job=lambda cfg, now, days: self.cycles.append((now, days, cfg.excluded_ids)),
                      roster_job=lambda excluded, now: self.rosters.append((now, excluded)),
                      event_users=lambda event_id: [], log=lambda text: None)

    def test_schedule(self) -> None:
        worker = self.worker()
        worker.tick(jst(1, 10, 5))                                   # 初めて：すぐ動かし、7日分を取り込み直す
        worker.tick(jst(1, 10, 6))
        worker.tick(jst(1, 10, 40))                                  # 毎時40分：1日分
        worker.tick(jst(1, 11, 39))
        worker.tick(jst(2, 4, 40))                                   # 止まっていた分は1回だけ追いつく。4時40分なので7日分
        self.assertEqual([(now, days) for now, days, _ in self.cycles],
                         [(jst(1, 10, 5), 7), (jst(1, 10, 40), 1), (jst(2, 4, 40), 7)])
        self.assertEqual([now for now, _ in self.rosters], [jst(1, 10, 5), jst(1, 10, 40), jst(2, 4, 40)])
        self.assertEqual(get_state(self.private, ALIVE_KEY), jst(2, 4, 40).isoformat())

    def test_every_thirty_minutes_and_the_full_recheck_only_once(self) -> None:   # ADR 0029
        worker = self.worker(cycle_minutes=(0, 30))
        worker.tick(jst(1, 10, 5))                                   # 初めて：すぐ動かし、7日分
        for minute in (6, 29, 30, 31, 59):
            worker.tick(jst(1, 10, minute))
        worker.tick(jst(1, 11, 0))
        worker.tick(jst(2, 4, 0))                                    # 4時0分：7日分
        worker.tick(jst(2, 4, 30))                                   # 4時30分：1日分（取り込み直しは4時の最初の回だけ）
        self.assertEqual([(now, days) for now, days, _ in self.cycles],
                         [(jst(1, 10, 5), 7), (jst(1, 10, 30), 1), (jst(1, 11, 0), 1), (jst(2, 4, 0), 7), (jst(2, 4, 30), 1)])

    def test_pending_reactions_move_after_the_cycle(self) -> None:
        worker = self.worker()
        worker.handle("MESSAGE_REACTION_ADD", {"guild_id": "g1", "channel_id": "t1", "message_id": "m1", "user_id": "u2",
                                               "emoji": {"id": None, "name": "👍"}}, jst(1, 10, 1))
        with self.shared:                                            # 1回の処理の取り込みで、発言が台帳に入った
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES ('m1', 't1', '3', 'u1', '2026-11-01T01:00:00+00:00', NULL, 1, 0, 2)")
        worker.tick(jst(1, 10, 5))
        self.assertEqual(self.shared.execute("SELECT user_id, reacted_at FROM reaction_times").fetchall(),
                         [("u2", "2026-11-01T01:01:00+00:00")])

    def test_schedule_survives_a_restart(self) -> None:
        self.worker().tick(jst(1, 10, 5))
        self.worker().tick(jst(1, 10, 30))                           # 起動し直しても、10時40分までは動かさない
        self.assertEqual(len(self.cycles), 1)

    def test_people_in_the_excluded_file_are_excluded(self) -> None:
        (self.directory / "other").mkdir()
        (self.directory / "other" / "excluded.json").write_text('{"users": ["u7"]}', encoding="utf-8")
        worker = self.worker(excluded_ids=("u8",), excluded_ids_file="other/excluded.json")
        worker.tick(jst(1, 10, 5))
        self.assertEqual(self.cycles[0][2], ("u7", "u8"))           # 1回の処理には、設定で外した人として渡す
        self.assertEqual(self.rosters[0][1], {"u7", "u8"})
        self.assertEqual(worker.excluded(), {"u7", "u8"})

    def test_an_unreadable_excluded_file_stops_the_cycle(self) -> None:
        worker = self.worker(excluded_ids_file="none.json")
        with self.assertRaises(OSError):
            worker.tick(jst(1, 10, 5))
        self.assertEqual(self.cycles, [])

    def test_backfill_runs_at_the_next_minute_until_it_succeeds(self) -> None:
        statuses, cycles, logs = ["ok", "error", "ok"], [], []

        def cycle(cfg, now, days):
            cycles.append((now, days))
            return type("Result", (), {"status": statuses.pop(0) if statuses else "ok"})()

        worker = Worker(self.private, self.shared, Config(guild_id="g1", channel_ids=("3",), cycle_minutes=(40,)), self.directory,
                        run_cycle_job=cycle, roster_job=lambda excluded, now: None, event_users=lambda event_id: [], log=logs.append)
        worker.tick(jst(1, 10, 40))                                  # ふつうの1回の処理
        set_state(self.private, BACKFILL_KEY, datetime(2026, 10, 1, tzinfo=JST).isoformat())   # 10月1日（日本）から
        worker.tick(jst(1, 10, 50))                                  # 時刻でなくても、すぐ始める。失敗したら、頼みは残す
        worker.tick(jst(1, 10, 51))                                  # 失敗のあとは、毎分くり返さない
        worker.tick(jst(1, 11, 40))                                  # ふつうの時刻に、また試す
        worker.tick(jst(1, 11, 41))                                  # 終わったら、ふつうに戻る
        self.assertEqual(cycles, [(jst(1, 10, 40), 7), (jst(1, 10, 50), 32), (jst(1, 11, 40), 32)])
        self.assertIn("過去の取り込みが終わりました", logs)

    def test_backfill_rewinds_the_read_cursors(self) -> None:      # 古い発言が「もう読んだ」と見なされないように
        with self.private:
            self.private.execute("INSERT INTO read_cursors VALUES ('t1', '2026-10-31T00:00:00+00:00')")
            self.private.execute("INSERT INTO read_cursors VALUES ('t2', '2026-09-01T00:00:00+00:00')")
        set_state(self.private, BACKFILL_KEY, datetime(2026, 10, 1, tzinfo=JST).isoformat())
        self.worker().tick(jst(1, 10, 50))
        self.assertEqual(self.private.execute("SELECT thread_id, read_until FROM read_cursors ORDER BY thread_id").fetchall(),
                         [("t1", "2026-09-30T15:00:00+00:00"), ("t2", "2026-09-01T00:00:00+00:00")])

    def test_backup_once_a_day_after_the_full_recheck(self) -> None:   # ADR 0021
        backups = []
        worker = Worker(self.private, self.shared, Config(guild_id="g1", channel_ids=("3",), recheck_hour=4, cycle_minutes=(40,)), self.directory,
                        run_cycle_job=lambda cfg, now, days: None, roster_job=lambda excluded, now: None,
                        event_users=lambda event_id: [], log=lambda text: None, backup_job=backups.append)
        worker.tick(jst(1, 10, 5))                                   # 初めて：7日分を取り込み直すので、写しも取る
        worker.tick(jst(1, 10, 40))
        worker.tick(jst(2, 4, 40))
        worker.tick(jst(2, 5, 40))
        self.assertEqual(backups, [jst(1, 10, 5), jst(2, 4, 40)])

    def local_backup_worker(self, job, logs=None, told=None) -> Worker:
        return Worker(self.private, self.shared, Config(guild_id="g1", channel_ids=("3",), recheck_hour=4, cycle_minutes=(0, 30)), self.directory,
                      run_cycle_job=lambda cfg, now, days: self.cycles.append(now), roster_job=lambda excluded, now: None,
                      event_users=lambda event_id: [], log=(logs if logs is not None else []).append, local_backup_job=job,
                      notify=(lambda icon, text: told.append(text)) if told is not None else None)

    def test_local_backup_every_hour_after_the_cycle(self) -> None:   # ADR 0053
        backups = []
        worker = self.local_backup_worker(lambda now: backups.append((now, len(self.cycles))))
        worker.tick(jst(1, 10, 5))                                   # 初めて：すぐ取る
        worker.tick(jst(1, 10, 6))
        worker.tick(jst(1, 10, 30))                                  # 30分の処理では取らない
        worker.tick(jst(1, 11, 0))
        worker.tick(jst(1, 11, 1))
        worker.tick(jst(1, 14, 20))                                  # 止まっていた分は1回だけ追いつく
        self.assertEqual([now for now, _ in backups], [jst(1, 10, 5), jst(1, 11, 0), jst(1, 14, 20)])
        self.assertEqual([cycles for _, cycles in backups], [1, 3, 4])   # その時刻の1回の処理が済んでから取る

    def test_local_backup_right_after_someone_opts_out(self) -> None:   # ADR 0053 判断2：戻した写しで「外れていない」ことにならないように
        backups = []
        worker = self.local_backup_worker(backups.append)
        worker.tick(jst(1, 10, 0))
        worker.tick(jst(1, 10, 1))
        add_excluded(self.private, "u9", "command", jst(1, 10, 1))
        worker.tick(jst(1, 10, 2))                                   # 外れた次の分
        worker.tick(jst(1, 10, 3))
        with self.private:                                           # 戻った人がいたときも、一覧が変わったので取る
            self.private.execute("DELETE FROM excluded WHERE user_id = 'u9'")
        worker.tick(jst(1, 10, 4))
        self.assertEqual(backups, [jst(1, 10, 0), jst(1, 10, 2), jst(1, 10, 4)])

    def test_a_failing_local_backup_does_not_stop_the_work_and_is_told_once(self) -> None:   # ディスクが壊れても、本体は止めない
        logs, told, working, backups = [], [], [], []

        def job(now):
            if not working:
                raise OSError("書けません")
            backups.append(now)
        worker = self.local_backup_worker(job, logs, told)
        worker.tick(jst(1, 10, 0))
        worker.tick(jst(1, 10, 1))                                   # 毎分はやり直さない
        worker.tick(jst(1, 11, 0))                                   # 次の毎時に、また試す。同じ理由は知らせ直さない
        self.assertEqual(self.cycles, [jst(1, 10, 0), jst(1, 11, 0)])
        self.assertEqual(told, ["2か所目の写しを取れませんでした（OSError: 書けません）。毎時、また試します"])
        working.append(True)
        worker.tick(jst(1, 12, 0))
        self.assertEqual(backups, [jst(1, 12, 0)])
        self.assertEqual([text for text in logs if "2か所目" in text],
                         ["⚠️ 2か所目の写しを取れませんでした（OSError: 書けません）。毎時、また試します", "2か所目の写しを取れるようになりました"])

    def test_forget_is_delivered_every_minute_and_failures_are_logged_once(self) -> None:   # ADR 0022
        results, logs = [[], [ServiceFailure("a", "終了コード 1")], [ServiceFailure("a", "終了コード 1")], [], RuntimeError("壊れた")], []
        worker = Worker(self.private, self.shared, Config(guild_id="g1", channel_ids=("3",)), self.directory,
                        run_cycle_job=lambda cfg, now, days: None, roster_job=lambda excluded, now: None,
                        event_users=lambda event_id: [], log=logs.append, forget_job=lambda: self.raise_or_return(results.pop(0)))
        for minute in range(5):
            worker.tick(jst(1, 10, minute + 50))                     # 1回の処理の時刻でなくても、毎分伝える
        self.assertEqual(results, [])
        self.assertEqual([line for line in logs if "忘れて" in line],
                         ["サービス a に「忘れて」を伝えられませんでした（終了コード 1）。1分ごとに送り直します",
                          "サービス a に「忘れて」を伝えられるようになりました",
                          "サービス （全部） に「忘れて」を伝えられませんでした（RuntimeError: 壊れた）。1分ごとに送り直します"])

    @staticmethod
    def raise_or_return(value):
        if isinstance(value, Exception):
            raise value
        return value

    def test_listening_periods(self) -> None:                     # ADR 0020：知らせを受けていた期間
        worker = self.worker()
        worker.tick(jst(1, 10, 5))                                   # まだつながっていない：期間は無い
        self.assertEqual(self.shared.execute("SELECT * FROM listening_periods").fetchall(), [])
        worker.handle("GUILD_CREATE", {"id": "g1", "voice_states": []}, jst(1, 10, 6))
        worker.tick(jst(1, 10, 7))
        worker.tick(jst(1, 10, 8))
        worker.handle(DISCONNECTED, {}, jst(1, 10, 8))
        worker.tick(jst(1, 10, 9))                                   # 切れているあいだは進まない
        worker.handle("GUILD_CREATE", {"id": "g1", "voice_states": []}, jst(1, 10, 10))
        worker.tick(jst(1, 10, 11))
        worker.handle("GUILD_CREATE", {"id": "g9"}, jst(1, 10, 12))   # ほかのサーバーは関係ない
        worker.tick(jst(1, 10, 13))
        self.assertEqual(self.shared.execute("SELECT * FROM listening_periods ORDER BY started_at").fetchall(),
                         [(jst(1, 10, 6).isoformat(), jst(1, 10, 8).isoformat()),
                          (jst(1, 10, 10).isoformat(), jst(1, 10, 13).isoformat())])
        self.worker().tick(jst(1, 10, 20))                           # 起動し直しても、前の期間は最後に確かめた時刻のまま
        self.assertEqual(self.shared.execute("SELECT max(ended_at) FROM listening_periods").fetchone()[0], jst(1, 10, 13).isoformat())

    def test_a_resumed_connection_keeps_the_period(self) -> None:   # ADR 0046 判断4：切れていたあいだの知らせも届く
        worker = self.worker()
        worker.handle("GUILD_CREATE", {"id": "g1", "voice_states": []}, jst(1, 10, 6))
        worker.tick(jst(1, 10, 7))
        worker.handle(DISCONNECTED, {}, jst(1, 10, 8))
        worker.tick(jst(1, 10, 9))                                   # 切れているあいだは進まない
        self.assertEqual(self.shared.execute("SELECT * FROM listening_periods").fetchall(),
                         [(jst(1, 10, 6).isoformat(), jst(1, 10, 8).isoformat())])
        worker.handle(RESUMED, {}, jst(1, 10, 10))                   # 途中から再開：同じ期間が続く
        worker.tick(jst(1, 10, 11))
        self.assertEqual(self.shared.execute("SELECT * FROM listening_periods").fetchall(),
                         [(jst(1, 10, 6).isoformat(), jst(1, 10, 11).isoformat())])
        worker.handle(RESUMED, {}, jst(1, 10, 12))                   # 切れていないときの再開の知らせは、何も変えない
        self.assertEqual(self.shared.execute("SELECT count(*) FROM listening_periods").fetchone()[0], 1)

    def test_resumed_after_a_new_connection_does_not_reopen_the_old_period(self) -> None:
        worker = self.worker()
        worker.handle("GUILD_CREATE", {"id": "g1", "voice_states": []}, jst(1, 10, 6))
        worker.handle(DISCONNECTED, {}, jst(1, 10, 8))
        worker.handle("GUILD_CREATE", {"id": "g1", "voice_states": []}, jst(1, 10, 10))   # 再開できず、新しくつないだ
        worker.handle(DISCONNECTED, {}, jst(1, 10, 12))
        worker.handle(RESUMED, {}, jst(1, 10, 13))
        self.assertEqual(self.shared.execute("SELECT * FROM listening_periods ORDER BY started_at").fetchall(),
                         [(jst(1, 10, 6).isoformat(), jst(1, 10, 8).isoformat()),
                          (jst(1, 10, 10).isoformat(), jst(1, 10, 13).isoformat())])

    def test_first_connection_closes_voice_at_the_last_alive_time(self) -> None:
        set_state(self.private, ALIVE_KEY, jst(1, 9, 0).isoformat())
        with self.shared:
            self.shared.execute("INSERT INTO voice_sessions VALUES ('u1', 'v1', '2026-10-31T23:00:00+00:00', NULL, 0)")
            self.shared.execute("INSERT INTO voice_sessions VALUES ('u2', 'v1', '2026-10-31T23:00:00+00:00', NULL, 0)")
        worker = self.worker()
        worker.tick(jst(1, 10, 5))                                   # 生きている印は、起動した後に書き換わる
        worker.handle("GUILD_CREATE", {"id": "g1", "voice_states": [{"user_id": "u2", "channel_id": "v1"}]}, jst(1, 10, 6))
        worker.handle("VOICE_STATE_UPDATE", {"guild_id": "g1", "user_id": "u3", "channel_id": "v1"}, jst(1, 10, 7))
        worker.handle("GUILD_CREATE", {"id": "g1", "voice_states": []}, jst(1, 10, 30))   # つなぎ直し：今の時刻で閉じる
        rows = self.shared.execute("SELECT user_id, ended_at, cut FROM voice_sessions ORDER BY user_id").fetchall()
        self.assertEqual(rows, [("u1", "2026-11-01T00:00:00+00:00", 1),       # 9時（日本）＝ 0時（UTC）
                                ("u2", "2026-11-01T01:30:00+00:00", 1),
                                ("u3", "2026-11-01T01:30:00+00:00", 1)])


class ServiceTimeTests(unittest.TestCase):                          # ADR 0024 判断4
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        self.private = open_private(self.directory / "private.db")
        self.shared = open_shared(self.directory / "shared.db")
        self.ran, self.logs, self.told, self.failing = [], [], [], {}
        set_state(self.private, "serve.last_cycle", jst(1, 0).isoformat())    # 1回の処理は、ここでは動かさない
        set_state(self.private, "serve.last_recheck", jst(1, 0).isoformat())

    def worker(self, services, notify=True) -> Worker:
        config = Config(guild_id="g1", channel_ids=("3",), cycle_minutes=(40,), services=services)
        return Worker(self.private, self.shared, config, self.directory,
                      run_cycle_job=lambda cfg, now, days: set_state(self.private, "serve.last_cycle", now.isoformat()),
                      roster_job=lambda excluded, now: None, event_users=lambda event_id: [], log=self.logs.append,
                      service_job=self.run_service, notify=(lambda icon, text: self.told.append((icon, text))) if notify else None)

    def run_service(self, service):
        self.ran.append(service.name)
        reason = self.failing.get(service.name)
        return ServiceFailure(service.name, reason) if reason else None

    def test_each_service_runs_at_minute_zero_of_its_hours(self) -> None:
        worker = self.worker((Service("town", ("t",), (10, 22)), Service("book", ("b",), (22,))))
        set_state(self.private, "serve.service.town", jst(1, 0).isoformat())
        set_state(self.private, "serve.service.book", jst(1, 0).isoformat())
        for minute in range(55, 60):
            worker.tick(jst(1, 9, minute))
        self.assertEqual(self.ran, [])
        worker.tick(jst(1, 10, 0))
        worker.tick(jst(1, 10, 1))
        self.assertEqual(self.ran, ["town"])                         # 1つの時刻に1回だけ
        worker.tick(jst(1, 22, 0))
        self.assertEqual(self.ran, ["town", "town", "book"])         # 設定の順に
        self.assertEqual(get_state(self.private, "serve.service.book"), jst(1, 22, 0).isoformat())
        self.assertIn("サービス town を動かしました", self.logs)

    def test_a_missed_time_is_caught_up_once(self) -> None:
        worker = self.worker((Service("town", ("t",), (10, 22)),))
        set_state(self.private, "serve.service.town", jst(1, 10).isoformat())
        worker.tick(jst(2, 15, 30))                                  # 1日の22時・2日の10時に止まっていた
        worker.tick(jst(2, 15, 31))
        self.assertEqual(self.ran, ["town"])

    def test_a_new_service_runs_at_once(self) -> None:              # 足したことをすぐ確かめられる
        self.worker((Service("town", ("t",), (10,)),)).tick(jst(1, 15, 3))
        self.assertEqual(self.ran, ["town"])

    def test_failures_are_logged_and_told_and_the_rest_still_run(self) -> None:
        self.failing = {"town": "終了コード 1"}
        self.worker((Service("town", ("t",), (10,)), Service("book", ("b",), (10,)))).tick(jst(1, 10, 0))
        self.assertEqual(self.ran, ["town", "book"])
        self.assertIn("⚠️ サービス town が失敗しました（終了コード 1）", self.logs)
        self.assertEqual(self.told, [("⚠️", "サービス town が失敗しました（終了コード 1）")])
        self.assertEqual(get_state(self.private, "serve.service.town"), jst(1, 10, 0).isoformat())   # 毎分くり返さない

    def test_without_notify_failures_are_only_logged(self) -> None:
        self.failing = {"town": "終了コード 1"}
        self.worker((Service("town", ("t",), (10,)),), notify=False).tick(jst(1, 10, 0))
        self.assertIn("⚠️ サービス town が失敗しました（終了コード 1）", self.logs)

    def test_excluded_people_are_purged_again_before_services_run(self) -> None:
        with self.shared:
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, "
                                "has_attachments, length) VALUES ('m1', 't1', 'c1', 'u9', '2026-11-01T00:00:00+00:00', NULL, 1, 0, 2)")
        add_excluded(self.private, "u9", "command", jst(1, 0))      # 外れる前に始まった1回の処理が、書き戻した発言
        worker = self.worker((Service("town", ("t",), (10,)),))
        set_state(self.private, "serve.service.town", jst(1, 10).isoformat())
        worker.tick(jst(1, 11, 0))                                   # 動かすサービスが無いときは、消さない
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 1)
        worker.tick(jst(2, 10, 0))
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)
        self.assertEqual(self.ran, ["town"])

    def test_the_cycle_comes_first_when_both_are_due(self) -> None:
        order = []
        config = Config(guild_id="g1", channel_ids=("3",), cycle_minutes=(0, 30), services=(Service("town", ("t",), (10,)),))
        worker = Worker(self.private, self.shared, config, self.directory,
                        run_cycle_job=lambda cfg, now, days: order.append("cycle"), roster_job=lambda excluded, now: None,
                        event_users=lambda event_id: [], log=lambda text: None,
                        service_job=lambda service: order.append(service.name))
        worker.tick(jst(1, 10, 0))
        self.assertEqual(order, ["cycle", "town"])                   # 読み終わったものをサービスに渡す


class FakeWorker:
    def __init__(self):
        self.jobs, self.beats, self.handled = [], [], []
        self.job_started, self.release_job = threading.Event(), threading.Event()
        self.release_job.set()

    def start_event_thread(self):
        self.event_thread = threading.current_thread().name

    def heartbeat(self, now):
        self.beats.append(now)

    def run_jobs(self, now):
        self.jobs.append(now)
        self.job_started.set()
        self.release_job.wait(5)
        raise RuntimeError("1回の失敗で止めない")

    def handle(self, kind, data, received_at):
        self.handled.append(kind)
        if kind == "THREAD_DELETE":
            raise RuntimeError("1回の失敗で止めない")


class RunForeverTests(unittest.TestCase):
    def test_events_are_handled_until_a_fatal_gateway_error(self) -> None:
        worker, logs = FakeWorker(), []

        def start_gateway(on_dispatch, on_fatal):
            on_dispatch("TYPING_START", {})                          # 使わない知らせは、行列に入れない
            on_dispatch("MESSAGE_CREATE", {"id": "m1"})
            on_dispatch("THREAD_DELETE", {"id": "t1"})
            on_dispatch("VOICE_STATE_UPDATE", {"user_id": "u1"})
            on_fatal("bot の token が正しくありません")

        self.assertEqual(run_forever(worker, start_gateway, clock=lambda: jst(1, 10, 5, ), log=logs.append), 1)
        self.assertEqual(worker.jobs, [jst(1, 10, 5)])
        self.assertEqual(worker.beats, [jst(1, 10, 5)])
        self.assertEqual(worker.handled, ["MESSAGE_CREATE", "THREAD_DELETE", "VOICE_STATE_UPDATE"])
        self.assertEqual(worker.event_thread, "events")
        self.assertEqual(len(logs), 3)                               # 時刻の仕事の失敗・知らせの失敗・つなげない

    def test_the_process_ends_if_the_event_thread_cannot_start(self) -> None:   # 記録だけが黙って止まらない
        worker, logs = FakeWorker(), []

        def broken():
            raise OSError("開けない")

        worker.start_event_thread = broken
        self.assertEqual(run_forever(worker, lambda on_dispatch, on_fatal: None, clock=lambda: jst(1, 10, 5), log=logs.append), 1)
        self.assertTrue([line for line in logs if "知らせのスレッドを始められません" in line])

    def test_message_text_is_requested_from_discord(self) -> None:  # 無いと、発言の知らせの本文が空になる
        self.assertIn("message_content", INTENTS)
        self.assertIn("MESSAGE_CREATE", KINDS)
        self.assertIn("MESSAGE_UPDATE", KINDS)

    def test_events_are_recorded_while_a_long_job_is_running(self) -> None:   # ADR 0036：1回の処理が長くても、知らせは止まらない
        worker, handled_during_job = FakeWorker(), threading.Event()
        worker.release_job.clear()

        def start_gateway(on_dispatch, on_fatal):
            self.assertTrue(worker.job_started.wait(5))              # 時刻の仕事が動いている（まだ終わらない）
            on_dispatch("MESSAGE_CREATE", {"id": "m1"})
            for _ in range(500):
                if worker.handled:
                    handled_during_job.set()
                    break
                time.sleep(0.01)
            worker.release_job.set()
            on_fatal("終わり")

        run_forever(worker, start_gateway, clock=lambda: jst(1, 10, 5), log=lambda text: None)
        self.assertTrue(handled_during_job.is_set())


class TwoConnectionsTests(unittest.TestCase):
    """本番と同じく、2つのスレッドが別々のつなぎで同時に書いても、失敗しない。"""

    def test_events_and_jobs_write_at_the_same_time(self) -> None:
        directory = Path(tempfile.mkdtemp())
        private, shared = open_private(directory / "private.db"), open_shared(directory / "shared.db")
        at = jst(1, 10, 0)
        failures = []

        def writer(prefix: str, reader_private, reader_shared) -> None:
            try:
                for number in range(40):
                    message = Message(f"{prefix}{number}", "u1", False, 0, "架空の発言", at, None, (), False)
                    save_threads(reader_private, reader_shared, [Thread("c1", "c1", "#架空", (), at, (message,))], set(), at, from_gateway=True)
            except Exception as error:  # noqa: BLE001
                failures.append(error)

        def other_thread() -> None:
            writer("b", open_private(directory / "private.db"), open_shared(directory / "shared.db"))

        thread = threading.Thread(target=other_thread)
        thread.start()
        writer("a", private, shared)
        thread.join()
        self.assertEqual(failures, [])
        self.assertEqual(shared.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 80)
        self.assertEqual(shared.execute("SELECT COUNT(*) FROM changes WHERE kind = 'message.create'").fetchone()[0], 80)


class CatchUpTests(unittest.TestCase):                              # ADR 0036：止まっていた期間を1回で取り戻す
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        self.private = open_private(self.directory / "private.db")
        self.shared = open_shared(self.directory / "shared.db")
        self.cycles, self.statuses = [], []

    def worker(self) -> Worker:
        config = Config(guild_id="g1", channel_ids=("3",), recheck_hour=4, cycle_minutes=(0, 30))

        def cycle(cfg, now, days):
            self.cycles.append((now, days))
            return type("Result", (), {"status": self.statuses.pop(0) if self.statuses else "ok"})()

        return Worker(self.private, self.shared, config, self.directory, run_cycle_job=cycle,
                      roster_job=lambda excluded, now: None, event_users=lambda event_id: [], log=lambda text: None)

    def test_a_long_stop_is_fetched_all_at_once(self) -> None:
        worker = self.worker()
        worker.tick(jst(1, 10, 5))
        worker.tick(jst(12, 15, 30))                                 # 11日と少し止まっていた
        self.assertEqual(self.cycles[-1], (jst(12, 15, 30), 12))

    def test_a_short_stop_stays_small(self) -> None:
        worker = self.worker()
        worker.tick(jst(1, 10, 5))
        worker.tick(jst(1, 13, 0))
        self.assertEqual(self.cycles[-1], (jst(1, 13, 0), 1))

    def test_failures_keep_the_range_from_the_last_success(self) -> None:
        self.statuses = ["ok", "error", "error", "ok"]
        worker = self.worker()
        worker.tick(jst(1, 10, 5))
        worker.tick(jst(12, 12, 0))                                  # 失敗（11日と少し）
        worker.tick(jst(13, 12, 0))                                  # 失敗。範囲は、最後にうまくいった1日から
        worker.tick(jst(13, 12, 30))                                 # うまくいく
        worker.tick(jst(13, 13, 0))
        self.assertEqual([days for _, days in self.cycles[1:]], [12, 13, 13, 1])   # うまくいったら、ふつうに戻る

    def test_a_stop_crossing_the_recheck_hour_is_seven_days_as_before(self) -> None:
        worker = self.worker()
        worker.tick(jst(1, 10, 5))
        worker.tick(jst(3, 12, 0))                                   # 2日止まっていた。4時を過ぎたので、ふつうに7日分
        self.assertEqual(self.cycles[-1], (jst(3, 12, 0), 7))


if __name__ == "__main__":
    unittest.main()
