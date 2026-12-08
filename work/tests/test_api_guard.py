"""API の見張り（ADR 0041）。止めずに知らせる。架空のデータだけを使う。"""

import json
import tempfile
import threading
import unittest
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from neplector import cli
from neplector.api import Api, make_server
from neplector.api_guard import alerts_path, load_stopped, place_of, places_path, stop_user, stopped_path, unstop_user, write_alert
from neplector.api_keys import create_key, keys_path
from neplector.config import ApiSettings, Config, ConfigError, load_config
from neplector.db import open_private, open_shared
from neplector.private_state import get_state
from neplector.serve import TOLD_ALERTS_KEY, Worker

NOW = datetime(2026, 11, 10, 3, 0, tzinfo=timezone.utc)   # 日本では 12時
SHORTLY = NOW + timedelta(minutes=5)
NEXT_HOUR = NOW + timedelta(hours=1)
TOMORROW = datetime(2026, 11, 10, 15, 0, tzinfo=timezone.utc)   # 日本では 11日 0時


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.data = Path(tempfile.mkdtemp())
        shared = open_shared(self.data / "shared.db")
        with shared:
            shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            for user in ("100", "200"):
                shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', ?, 'r1')", (user,))
            for n in range(10):
                shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                               "VALUES (?, 't', 'c', 'u1', '2026-11-01T00:00:00+00:00', 1, 0, 2)", (f"m{n}",))
                shared.execute("INSERT INTO texts VALUES (?, 't', '2026-11-01T00:00:00+00:00', '架空', NULL)", (f"m{n}",))
        shared.close()
        self.key1, _ = create_key(keys_path(self.data), "100", "ひとつ目")
        self.key1b, _ = create_key(keys_path(self.data), "100", "ふたつ目")
        self.key2, _ = create_key(keys_path(self.data), "200", "別の人")

    def api(self, hourly_rows=25, hourly_texts=15, daily_rows=1000, daily_texts=1000):
        settings = ApiSettings(role="member", bodies_from=date(2026, 1, 1), hourly_row_alert=hourly_rows, hourly_text_alert=hourly_texts,
                               daily_row_alert=daily_rows, daily_text_alert=daily_texts)
        return Api(Config(guild_id="1", channel_ids=("2",), api=settings), self.data)

    def get(self, api, key, path="/v1/tables/messages", now=NOW, place=None):
        return api.handle(path, f"Bearer {key}", now, place)

    def alerts(self):
        path = alerts_path(self.data)
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


class AmountTests(Base):
    def test_going_over_tells_once_and_never_refuses(self):
        api = self.api()
        for _ in range(5):                                            # 50行まで取っても、答えは止まらない
            status, body = self.get(api, self.key1)
            self.assertEqual(status, 200)
            self.assertIn("rows", body)
        self.assertEqual(len(self.alerts()), 1)                       # 25行をまたいだ1回だけ
        self.assertIn("100", self.alerts()[0]["user_id"])
        self.assertIn("1時間", self.alerts()[0]["text"])

    def test_counted_per_person_not_per_key(self):
        api = self.api()
        self.get(api, self.key1)
        self.get(api, self.key1b)
        self.get(api, self.key1b)
        self.assertEqual(len(self.alerts()), 1)

    def test_another_person_is_counted_apart(self):
        api = self.api()
        self.get(api, self.key1)
        self.get(api, self.key1)
        self.get(api, self.key2)
        self.assertEqual(self.alerts(), [])

    def test_text_has_its_own_line(self):
        api = self.api()
        ids = ",".join(f"m{n}" for n in range(10))
        self.assertEqual(self.get(api, self.key1, f"/v1/texts?ids={ids}")[0], 200)
        status, body = self.get(api, self.key1, f"/v1/texts?ids={ids}")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["texts"]), 10)
        self.assertIn("本文", self.alerts()[0]["text"])

    def test_text_and_rows_are_counted_apart(self):
        api = self.api()
        self.get(api, self.key1, "/v1/texts?ids=m1,m2,m3")
        self.get(api, self.key1)
        self.get(api, self.key1)
        self.assertEqual(self.alerts(), [])                           # 行は20。本文の3件を足さない

    def test_the_next_hour_starts_again_and_can_tell_again(self):
        api = self.api()
        for _ in range(3):
            self.get(api, self.key1, now=NOW)
        for _ in range(3):
            self.get(api, self.key1, now=NEXT_HOUR)
        self.assertEqual(len(self.alerts()), 2)

    def test_the_daily_line_spans_hours_and_starts_again_tomorrow(self):
        api = self.api(hourly_rows=1000, daily_rows=25)
        self.get(api, self.key1, now=NOW)
        self.get(api, self.key1, now=NOW + timedelta(hours=1))
        self.assertEqual(self.alerts(), [])
        self.get(api, self.key1, now=NOW + timedelta(hours=2))
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("1日", self.alerts()[0]["text"])
        for _ in range(2):
            self.get(api, self.key1, now=TOMORROW)
        self.assertEqual(len(self.alerts()), 1)                       # 次の日の20行は、目安の内

    def test_restarting_keeps_the_count_and_does_not_repeat(self):
        first = self.api()
        for _ in range(3):
            self.get(first, self.key1)
        self.assertEqual(len(self.alerts()), 1)
        self.get(self.api(), self.key1, now=SHORTLY)
        self.assertEqual(len(self.alerts()), 1)

    def test_restarting_still_notices_going_over(self):
        first = self.api()
        self.get(first, self.key1)
        self.get(first, self.key1)
        self.get(self.api(), self.key1, now=SHORTLY)
        self.assertEqual(len(self.alerts()), 1)

    def test_refused_and_broken_log_lines_do_not_count(self):
        log = self.data / "logs" / "api-access.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text('{壊れた行\n' + json.dumps({"at": NOW.isoformat(), "user_id": "100", "path": "/v1/tables/messages", "status": 403, "rows": 999}) + "\n", encoding="utf-8")
        self.get(self.api(), self.key1)
        self.assertEqual(self.alerts(), [])

    def test_old_days_do_not_count(self):
        log = self.data / "logs" / "api-access.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        old = (NOW - timedelta(days=2)).isoformat()
        log.write_text(json.dumps({"at": old, "user_id": "100", "path": "/v1/tables/messages", "status": 200, "rows": 999}) + "\n", encoding="utf-8")
        self.get(self.api(), self.key1)
        self.assertEqual(self.alerts(), [])


class PlaceTests(Base):
    def test_a_new_place_is_told_once(self):
        api = self.api()
        self.get(api, self.key1, place="203.0.113.5")
        self.get(api, self.key1, place="203.0.113.5")
        self.assertEqual([item["kind"] for item in self.alerts()], ["place"])
        self.assertIn("203.0.113.0/24", self.alerts()[0]["text"])

    def test_a_small_change_of_address_is_the_same_place(self):
        api = self.api()
        self.get(api, self.key1, place="203.0.113.5")
        self.get(api, self.key1, place="203.0.113.77")
        self.assertEqual(len(self.alerts()), 1)

    def test_another_place_and_another_person_are_told(self):
        api = self.api()
        self.get(api, self.key1, place="203.0.113.5")
        self.get(api, self.key1, place="198.51.100.1")
        self.get(api, self.key2, place="203.0.113.5")
        self.assertEqual(len(self.alerts()), 3)

    def test_remembered_after_restarting(self):
        self.get(self.api(), self.key1, place="203.0.113.5")
        self.get(self.api(), self.key1, place="203.0.113.5")
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("100", json.loads(places_path(self.data).read_text(encoding="utf-8")))

    def test_inside_the_machine_there_is_no_place(self):
        self.get(self.api(), self.key1)
        self.assertEqual(self.alerts(), [])

    def test_a_bad_key_tells_nothing_and_remembers_nothing(self):
        self.api().handle("/v1/meta", "Bearer npk_違う", NOW, "203.0.113.5")
        self.assertEqual(self.alerts(), [])
        self.assertFalse(places_path(self.data).exists())

    def test_the_log_keeps_the_group_not_the_address(self):
        self.get(self.api(), self.key1, place="203.0.113.5")
        text = (self.data / "logs" / "api-access.jsonl").read_text(encoding="utf-8")
        self.assertIn("203.0.113.0/24", text)
        self.assertNotIn("203.0.113.5", text)

    def test_groups(self):
        self.assertEqual(place_of("2001:db8:1:2::9"), "2001:db8:1::/48")
        self.assertIsNone(place_of("読めない"))
        self.assertIsNone(place_of(None))

    def test_the_cloudflare_header_is_what_counts(self):
        api = self.api()
        server = make_server(api, 0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/v1/meta",
                                         headers={"Authorization": f"Bearer {self.key1}", "CF-Connecting-IP": "203.0.113.5"})
        with urllib.request.urlopen(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(self.alerts()[0]["kind"], "place")


class StopByHandTests(Base):
    def test_the_operator_can_stop_and_bring_back(self):
        stop_user(stopped_path(self.data), "100", "試し", NOW)
        self.assertEqual(self.get(self.api(), self.key1, "/v1/meta")[0], 429)
        self.assertEqual(self.get(self.api(), self.key2, "/v1/meta")[0], 200)
        self.assertTrue(unstop_user(stopped_path(self.data), "100"))
        self.assertEqual(self.get(self.api(), self.key1, "/v1/meta")[0], 200)
        self.assertFalse(unstop_user(stopped_path(self.data), "100"))

    def test_from_the_command_line(self):
        (self.data / "neplector.toml").write_text('guild_id = "1"\nchannel_ids = ["2"]\n', encoding="utf-8")
        self.assertEqual(cli.main(["--data", str(self.data), "key", "stop", "--user", "100"]), 0)
        self.assertIn("100", load_stopped(stopped_path(self.data)))
        self.assertEqual(cli.main(["--data", str(self.data), "key", "stopped"]), 0)
        self.assertEqual(cli.main(["--data", str(self.data), "key", "unstop", "--user", "100"]), 0)
        self.assertEqual(load_stopped(stopped_path(self.data)), {})
        self.assertEqual(cli.main(["--data", str(self.data), "key", "unstop", "--user", "100"]), 1)

    def test_a_broken_list_does_not_open_the_door(self):    # 読めないときは、入れない側に倒す
        path = stopped_path(self.data)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{壊れた", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.get(self.api(), self.key1, "/v1/meta")


class TellTests(Base):
    def worker(self, told):
        private, shared = open_private(self.data / "private.db"), open_shared(self.data / "shared.db")
        self.addCleanup(private.close)
        self.addCleanup(shared.close)
        self.private = private
        config = Config(guild_id="1", channel_ids=("2",), cycle_minutes=(40,))
        return Worker(private, shared, config, self.data, run_cycle_job=lambda cfg, now, days: None, roster_job=lambda excluded, now: None,
                      event_users=lambda event_id: [], log=lambda text: None, notify=lambda icon, text: told.append(text))

    def test_the_operator_is_told_once_per_alert(self):
        told = []
        worker = self.worker(told)
        worker.tick(NOW)
        self.assertEqual(told, [])
        api = self.api()
        for _ in range(3):
            self.get(api, self.key1)
        worker.tick(NOW + timedelta(minutes=1))
        worker.tick(NOW + timedelta(minutes=2))
        self.assertEqual(len(told), 1)
        self.assertIn("100", told[0])
        self.assertIn("key stop", told[0])
        self.assertIn("1時間", told[0])

    def test_the_admin_screen_alerts_are_told_without_the_stop_hint(self):   # ADR 0054 判断5
        told = []
        worker = self.worker(told)
        write_alert(self.data, NOW, "admin", "100", "管理画面から止めました")
        worker.tick(NOW)
        self.assertEqual(len(told), 1)
        self.assertIn("管理画面", told[0])
        self.assertIn("100", told[0])
        self.assertNotIn("key stop", told[0])

    def test_a_new_alert_is_told_too(self):
        told = []
        worker = self.worker(told)
        self.get(self.api(), self.key1, place="203.0.113.5")
        worker.tick(NOW)
        self.get(self.api(), self.key1, place="198.51.100.1")
        worker.tick(NOW + timedelta(minutes=1))
        self.assertEqual(len(told), 2)

    def test_a_half_written_line_waits(self):
        told = []
        worker = self.worker(told)
        path = alerts_path(self.data)
        path.parent.mkdir(parents=True, exist_ok=True)
        whole = json.dumps({"at": NOW.isoformat(), "kind": "place", "user_id": "100", "text": "架空"}, ensure_ascii=False)
        path.write_text(whole[:10], encoding="utf-8")
        worker.tick(NOW)
        self.assertEqual(told, [])
        path.write_text(whole + "\n", encoding="utf-8")
        worker.tick(NOW + timedelta(minutes=1))
        self.assertEqual(len(told), 1)

    def test_a_broken_line_does_not_stop_the_rest(self):
        told = []
        worker = self.worker(told)
        path = alerts_path(self.data)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{壊れた\n" + json.dumps({"at": NOW.isoformat(), "kind": "place", "user_id": "100", "text": "架空"}, ensure_ascii=False) + "\n", encoding="utf-8")
        worker.tick(NOW)
        self.assertEqual(len(told), 1)
        self.assertEqual(get_state(self.private, TOLD_ALERTS_KEY), str(path.stat().st_size))


class ConfigTests(unittest.TestCase):
    def test_defaults_and_values(self):
        path = Path(tempfile.mkdtemp()) / "neplector.toml"
        path.write_text('guild_id = "1"\nchannel_ids = ["2"]\n', encoding="utf-8")
        api = load_config(path).api
        self.assertEqual((api.hourly_row_alert, api.hourly_text_alert, api.daily_row_alert, api.daily_text_alert), (100_000, 5_000, 500_000, 30_000))
        path.write_text('guild_id = "1"\nchannel_ids = ["2"]\n[api]\nhourly_text_alert = 10\ndaily_row_alert = 20\n', encoding="utf-8")
        self.assertEqual((load_config(path).api.hourly_text_alert, load_config(path).api.daily_row_alert), (10, 20))
        path.write_text('guild_id = "1"\nchannel_ids = ["2"]\n[api]\nhourly_text_alert = 0\n', encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path)


if __name__ == "__main__":
    unittest.main()
