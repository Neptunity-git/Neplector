"""データの API（ADR 0025・0026・0028・0031・0032・0033）のテスト。架空のデータだけを使う。"""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.api import Api, last_used, make_server
from neplector.api_keys import create_key, delete_key, find_key, hash_key, keys_path, load_keys, relabel_key
from neplector.config import ApiSettings, Config
from neplector.db import open_private, open_shared
from neplector.forget import API_FORGET_STATE, deliver_forgets, mirror_forgets, open_forget_log
from neplector.private_state import get_state, queue_forget

NOW = datetime(2026, 11, 5, 3, 0, tzinfo=timezone.utc)


def make_data() -> Path:
    data = Path(tempfile.mkdtemp())
    shared = open_shared(data / "shared.db")
    with shared:
        shared.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('read_through', '2026-11-05T01:00:00+00:00')")
        for i in range(1, 8):
            shared.execute(
                "INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) "
                "VALUES (?, 't1', 'c1', ?, ?, NULL, 1, 0, 3)",
                (f"m{i}", "u1" if i % 2 else "u2", f"2026-11-0{i}T00:00:00+00:00"))
        shared.execute("INSERT INTO readings (reading_id, window_start, window_end, model, prompt_version, read_at) "
                       "VALUES (1, '2026-11-01', '2026-11-02', 'x', 'v', '2026-11-02')")
        shared.execute("INSERT INTO labels (reading_id, message_id, label, reason) VALUES (1, 'm1', 'question', 'メンバーAが尋ねた')")
        shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 2, 1), ('r2', 'guest', 1, 1)")
        for user_id, role_id in (("100", "r1"), ("200", "r1"), ("300", "r2")):
            shared.execute("INSERT INTO role_snapshots (recorded_at, user_id, role_id) VALUES ('2026-11-01T00:00:00+00:00', ?, ?)",
                           (user_id, role_id))
    shared.close()
    return data


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()
        self.config = Config(guild_id="1", channel_ids=("3",), api=ApiSettings(role="member"))
        self.api = Api(self.config, self.data)
        self.key1, self.rec1 = create_key(keys_path(self.data), "100", "試し")
        self.key2, _ = create_key(keys_path(self.data), "200", "サービス")
        self.key3, _ = create_key(keys_path(self.data), "300", "ロールの無い人")

    def get(self, path, key=None):
        return self.api.handle(path, f"Bearer {key}" if key else None, NOW)

    def test_keys_are_required_and_checked(self) -> None:
        self.assertEqual(self.get("/v1/meta")[0], 401)
        self.assertEqual(self.get("/v1/meta", "npk_違うキー")[0], 401)
        self.assertEqual(self.get("/v1/meta", self.key1[4:])[0], 401)          # 目印の無いもの
        self.assertEqual(self.get("/v1/meta", self.key3)[0], 403)               # ロールが無い人は、キーがあっても使えない
        self.assertEqual(self.get("/v1/meta", self.key1)[0], 200)

    def test_losing_the_role_stops_the_key(self) -> None:
        shared = open_shared(self.data / "shared.db")
        with shared:                                                            # 新しい記録で、100 だけがロールを外された
            shared.execute("INSERT INTO role_snapshots (recorded_at, user_id, role_id) VALUES ('2026-11-04T00:00:00+00:00', '200', 'r1')")
        shared.close()
        self.assertEqual(self.get("/v1/meta", self.key1)[0], 403)
        self.assertEqual(self.get("/v1/meta", self.key2)[0], 200)

    def test_no_role_set_means_nobody(self) -> None:
        api = Api(Config(guild_id="1", channel_ids=("3",)), self.data)
        self.assertEqual(api.handle("/v1/meta", f"Bearer {self.key1}", NOW)[0], 403)

    def test_a_deleted_key_stops_at_the_next_request(self) -> None:
        self.assertEqual(self.get("/v1/meta", self.key1)[0], 200)
        delete_key(keys_path(self.data), self.rec1.prefix)
        self.assertEqual(self.get("/v1/meta", self.key1)[0], 401)

    def test_meta_and_tables(self) -> None:
        status, body = self.get("/v1/meta", self.key1)
        self.assertEqual(body["meta"]["read_through"], "2026-11-05T01:00:00+00:00")
        self.assertIn("messages", body["tables"])
        self.assertIn("current_labels", body["tables"])                         # ビューも読める
        status, body = self.get("/v1/tables", self.key2)
        self.assertIn("members", [t["name"] for t in body["tables"]])           # どのキーも、すべての表

    def test_rows_filters_and_pages(self) -> None:
        status, body = self.get("/v1/tables/messages?author_id=u1&created_at.gte=2026-11-03&limit=2", self.key1)
        self.assertEqual(status, 200)
        self.assertEqual([r["message_id"] for r in body["rows"]], ["m3", "m5"])
        self.assertEqual(body["next_offset"], 2)
        status, body = self.get("/v1/tables/messages?author_id=u1&created_at.gte=2026-11-03&limit=2&offset=2", self.key1)
        self.assertEqual([r["message_id"] for r in body["rows"]], ["m7"])
        self.assertIsNone(body["next_offset"])
        status, body = self.get("/v1/tables/current_labels", self.key1)        # ビュー（並びは全部の列）
        self.assertEqual(status, 200)

    def test_reasons_are_returned_to_every_key(self) -> None:          # キーごとの許可は無い（0033）
        status, body = self.get("/v1/tables/labels", self.key1)
        self.assertEqual(body["rows"][0]["reason"], "メンバーAが尋ねた")

    def test_bad_requests(self) -> None:
        self.assertEqual(self.get("/v1/tables/nothing", self.key1)[0], 404)
        self.assertEqual(self.get("/v1/tables/messages?author_id.like=u", self.key1)[0], 400)
        self.assertEqual(self.get("/v1/tables/messages?limit=0", self.key1)[0], 400)
        self.assertEqual(self.get("/v1/tables/messages?limit=abc", self.key1)[0], 400)
        self.assertEqual(self.get('/v1/tables/messages?author_id%22%20OR%201=1--=x', self.key1)[0], 400)   # 列の名前に SQL を混ぜても通らない
        self.assertEqual(self.get("/v2/other", self.key1)[0], 404)

    def test_forget_pages(self) -> None:
        private = open_private(self.data / "private.db")
        queue_forget(private, "user", ["u9"], NOW)
        queue_forget(private, "message", ["m1", "m2"], NOW)
        log = open_forget_log(self.data / "api" / "forget.db")
        self.assertEqual(mirror_forgets(private, log, NOW), 3)
        log.close()
        private.close()
        self.assertEqual(self.get("/v1/forget", self.key3)[0], 403)              # ロールの無い人は読めない
        status, body = self.get("/v1/forget?limit=2", self.key1)
        self.assertEqual([(f["kind"], f["id"]) for f in body["forget"]], [("user", "u9"), ("message", "m1")])
        status, body = self.get(f"/v1/forget?after={body['next_after']}", self.key1)
        self.assertEqual([f["id"] for f in body["forget"]], ["m2"])
        status, body = self.get(f"/v1/forget?after={body['next_after']}", self.key1)
        self.assertEqual((body["forget"], body["next_after"]), ([], 3))

    def test_every_request_is_logged_without_the_key(self) -> None:
        self.get("/v1/meta", self.key1)
        self.get("/v1/meta")
        text = (self.data / "logs" / "api-access.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(self.key1, text)
        entries = [json.loads(line) for line in text.splitlines()]
        self.assertEqual([(e["prefix"], e["user_id"], e["status"]) for e in entries],
                         [(self.rec1.prefix, "100", 200), (None, None, 401)])
        self.assertEqual(last_used(self.data / "logs" / "api-access.jsonl"), {self.rec1.prefix: NOW.isoformat()})

    def test_the_log_records_how_many_bytes_were_answered(self) -> None:
        status, body = self.get("/v1/meta", self.key1)
        self.get("/v1/meta")
        entries = [json.loads(line) for line in (self.data / "logs" / "api-access.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(entries[0]["bytes"], len(json.dumps(body, ensure_ascii=False).encode("utf-8")))
        self.assertGreater(entries[1]["bytes"], 0)   # 断った答え（401）も、返した大きさを残す

    def test_the_server_answers_over_http_on_this_machine_only(self) -> None:
        server = make_server(self.api, 0)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v1/meta"
            request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.key1}"})
            with urllib.request.urlopen(request) as response:
                self.assertEqual(response.headers["Content-Type"], "application/json; charset=utf-8")
                self.assertIn("messages", json.loads(response.read())["tables"])
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(url)
            self.assertEqual(caught.exception.code, 401)
            caught.exception.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_many_requests_at_once_are_all_answered(self) -> None:
        # 2026-11-16 の試しで、同時に何十件も問い合わせると断られた（待ち行列が初期値の5だった）
        server = make_server(self.api, 0)
        self.assertGreaterEqual(server.request_queue_size, 64)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/v1/meta"
        statuses: list[int] = []
        errors: list[BaseException] = []

        def ask() -> None:
            try:
                request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.key1}"})
                with urllib.request.urlopen(request, timeout=30) as response:
                    statuses.append(response.status)
            except BaseException as error:  # noqa: BLE001（失敗も数える）
                errors.append(error)

        try:
            threads = [threading.Thread(target=ask) for _ in range(40)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(errors, [])
        self.assertEqual(statuses, [200] * 40)


class KeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = keys_path(Path(tempfile.mkdtemp()))

    def test_only_the_hash_and_prefix_are_kept(self) -> None:
        key, record = create_key(self.path, "100", "試し", NOW)
        self.assertTrue(key.startswith("npk_"))
        self.assertGreaterEqual(len(key), 4 + 43)
        self.assertEqual(record.prefix, key[4:11])
        self.assertEqual(record.sha256, hash_key(key))
        self.assertNotIn(key, self.path.read_text(encoding="utf-8"))
        self.assertEqual(find_key(load_keys(self.path), key), record)

    def test_labels_and_deleting(self) -> None:
        _, a = create_key(self.path, "100", "a")
        _, b = create_key(self.path, "200", "b")
        self.assertNotEqual(a.prefix, b.prefix)
        for bad in ("", "  ", "x" * 51):
            with self.assertRaises(ValueError):
                create_key(self.path, "100", bad)
        self.assertEqual(relabel_key(self.path, a.prefix, "新しい").label, "新しい")
        self.assertIsNone(delete_key(self.path, a.prefix, user_id="200"))     # ほかの人のキーは消せない
        self.assertEqual(delete_key(self.path, a.prefix).prefix, a.prefix)
        self.assertEqual([k.prefix for k in load_keys(self.path)], [b.prefix])
        self.assertIsNone(delete_key(self.path, "nothing"))


class ForgetMirrorTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.log = open_forget_log(directory / "api" / "forget.db")
        self.addCleanup(self.private.close)
        self.addCleanup(self.log.close)

    def rows(self):
        return self.log.execute("SELECT seq, kind, target_id FROM forget_log ORDER BY seq").fetchall()

    def test_mirrored_before_the_queue_is_emptied(self) -> None:
        queue_forget(self.private, "user", ["u9"], NOW)
        mirror_forgets(self.private, self.log, NOW)
        deliver_forgets(self.private, (), None)               # 忘れるコマンドのあるサービスが無いと、待ち行列はすぐ空になる
        self.assertEqual(self.private.execute("SELECT COUNT(*) FROM forget_queue").fetchone()[0], 0)
        self.assertEqual(self.rows(), [(1, "user", "u9")])
        queue_forget(self.private, "message", ["m1"], NOW)
        self.assertEqual(mirror_forgets(self.private, self.log, NOW), 1)
        self.assertEqual(mirror_forgets(self.private, self.log, NOW), 0)      # 2回写さない
        self.assertEqual(self.rows(), [(1, "user", "u9"), (2, "message", "m1")])
        self.assertEqual(get_state(self.private, API_FORGET_STATE), "2")

    def test_old_entries_are_dropped_after_30_days(self) -> None:
        queue_forget(self.private, "user", ["u9"], NOW - timedelta(days=31))
        queue_forget(self.private, "user", ["u8"], NOW - timedelta(days=29))
        mirror_forgets(self.private, self.log, NOW)
        self.assertEqual([r[2] for r in self.rows()], ["u8"])


if __name__ == "__main__":
    unittest.main()
