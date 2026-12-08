"""開発者向けの説明が、実物と食い違っていないか（ADR 0044）。架空のデータだけを使う。"""

import ast
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

from neplector import changes
from neplector.api import GUIDE_PATH, Api, make_server
from neplector.api_keys import create_key, keys_path
from neplector.config import ApiSettings, Config
from neplector.db import open_shared
from neplector.key_desk import KeyDesk

NOW = datetime(2026, 11, 10, 3, 0, tzinfo=timezone.utc)
GUIDE = GUIDE_PATH.read_text(encoding="utf-8")
KINDS = {value for name, value in vars(changes).items() if name.isupper() and isinstance(value, str) and "." in value}


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        self.shared = open_shared(self.data / "shared.db")
        self.addCleanup(self.shared.close)
        with self.shared:
            self.shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            self.shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', 'u1', 'r1')")
        self.key, _ = create_key(keys_path(self.data), "u1", "架空")
        settings = ApiSettings(role="member", bodies_from=date(2026, 1, 1))
        self.api = Api(Config(guild_id="1", channel_ids=("2",), api=settings), self.data)

    def get(self, path):
        return self.api.handle(path, f"Bearer {self.key}", NOW)


class KindTests(unittest.TestCase):
    def test_every_change_kind_is_explained_and_none_is_invented(self):
        written = set(re.findall(r"^\| `([a-z]+\.[a-z.]+)` \|", GUIDE, re.M))
        self.assertEqual(written, KINDS)


class EndpointTests(Base):
    def test_every_endpoint_in_the_guide_answers(self):
        paths = set(re.findall(r"`(/v1/[a-z]+)(?:\?[^`]*)?`", GUIDE))
        self.assertGreaterEqual(paths, {"/v1/meta", "/v1/tables", "/v1/changes", "/v1/messages", "/v1/texts", "/v1/forget"})
        for path in paths:
            query = "?ids=1" if path in ("/v1/messages", "/v1/texts") else ""
            self.assertEqual(self.get(path + query)[0], 200, path)

    def test_every_table_in_the_guide_exists(self):
        section = GUIDE.split("主な表")[1].split("Neplector が読み終わった範囲")[0]
        names = {name for row in section.splitlines() if row.startswith("| `") for name in re.findall(r"`([a-z_]+)`", row.split("|")[1])}
        self.assertGreater(len(names), 15)
        real = set(self.get("/v1/meta")[1]["tables"])
        self.assertEqual(names - real, set())

    def test_the_fields_of_a_message_are_real(self):
        with self.shared:
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                                "VALUES ('m1', 't', 'c', 'u1', '2026-11-01T00:00:00+00:00', 1, 0, 2)")
        item = self.get("/v1/messages?ids=m1")[1]["messages"][0]
        section = GUIDE.split("## 7. 発言をまとめて取る")[1].split("**添付の")[0]
        names = {name for row in section.splitlines() if row.startswith("| `") for name in re.findall(r"`([a-z_]+)`", row.split("|")[1])}
        self.assertEqual(names - set(item), set())

    def test_starting_from_now_skips_the_past(self):                    # 同期は、始める前の発言を流さない（ADR 0035 判断6）
        with self.shared:
            for n in range(3):
                self.shared.execute("INSERT INTO changes (at, kind, message_id) VALUES ('2026-11-01T00:00:00+00:00', 'message.create', ?)", (f"m{n}",))
        start = self.get("/v1/changes?limit=1")[1]["last_seq"]
        self.assertEqual(start, 3)
        self.assertEqual(self.get(f"/v1/changes?after={start}")[1]["changes"], [])
        with self.shared:
            self.shared.execute("INSERT INTO changes (at, kind, message_id) VALUES ('2026-11-01T00:00:00+00:00', 'message.create', 'm9')")
        self.assertEqual([row["message_id"] for row in self.get(f"/v1/changes?after={start}")[1]["changes"]], ["m9"])

    def test_no_real_ids_or_keys(self):
        self.assertIsNone(re.search(r"\b\d{17,20}\b", GUIDE))
        self.assertIsNone(re.search(r"npk_[A-Za-z0-9_-]{10,}", GUIDE))

    def test_the_example_program_is_valid_python(self):
        code = re.search(r"```python\n(.*?)```", GUIDE, re.S).group(1)
        ast.parse(code)

    def test_the_example_program_really_works(self):
        with self.shared:
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                                "VALUES ('m1', 't', 'c', 'u1', '2026-11-01T00:00:00+00:00', 1, 0, 2)")
            self.shared.execute("INSERT INTO texts VALUES ('m1', 't', '2026-11-01T00:00:00+00:00', '架空', NULL)")
            self.shared.execute("INSERT INTO changes (at, kind, message_id, thread_id, channel_id, user_id, counted) "
                                "VALUES ('2026-11-01T00:00:00+00:00', 'message.create', 'm1', 't', 'c', 'u1', 1)")
        server = make_server(self.api, 0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        code = re.search(r"```python\n(.*?)```", GUIDE, re.S).group(1)
        code = code.replace("https://住所", f"http://127.0.0.1:{server.server_address[1]}").replace("npk_あなたのキー", self.key)
        namespace = {}
        exec(compile(code, "guide", "exec"), namespace)
        seen = []

        class Done(Exception):
            pass

        def handle(row, message):
            seen.append((row["kind"], message["content"]))
            raise Done
        with self.assertRaises(Done):
            namespace["run"](0, handle)
        self.assertEqual(seen, [("message.create", "架空")])


class ServedTests(Base):
    def fetch(self, path, headers=None):
        server = make_server(self.api, 0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", headers=headers or {})
        return urllib.request.urlopen(request, timeout=10)

    def test_the_guide_is_served_without_a_key(self):
        with self.fetch("/docs") as response:
            self.assertEqual(response.status, 200)
            self.assertIn("text/plain", response.headers["Content-Type"])
            self.assertIn("Neplector API の使い方", response.read().decode("utf-8"))

    def test_nothing_else_is_open_without_a_key(self):
        self.assertEqual(self.api.handle("/v1/meta", None, NOW)[0], 401)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.fetch("/docs/../v1/meta")
        self.assertEqual(caught.exception.code, 401)

    def test_the_screen_points_to_the_guide(self):
        settings = ApiSettings(role="member", public_url="https://api.example.com")
        desk = KeyDesk(Config(guild_id="1", channel_ids=("2",), api=settings), self.data)
        self.assertIn("https://api.example.com/docs", desk._usage().content)   # 画面の文の部品


if __name__ == "__main__":
    unittest.main()
