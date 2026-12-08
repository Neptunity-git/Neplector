"""変更の窓口・本文の窓口・本文の引っ越し・添付ファイルの記録（ADR 0028・0036）。架空のデータだけを使う。"""

import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from neplector.api import Api
from neplector.api_keys import create_key, keys_path
from neplector.config import ApiSettings, Config, ConfigError, load_config
from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event
from neplector.ledger import save_threads
from neplector.models import Message, Thread, parse_message
from neplector.private_state import expire_texts
from neplector.purge import delete_messages, purge_user

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 30, 14, 59, tzinfo=timezone.utc)   # 日本では 11月30日 23:59
T0 = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
CHANNEL = "1000000000000000000"


def message(message_id="m1", author="u1", text="架空の本文"):
    return Message(message_id, author, False, 0, text, T0, None, (), False)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.data = Path(tempfile.mkdtemp())
        self.private = open_private(self.data / "private.db")
        self.shared = open_shared(self.data / "shared.db")
        with self.shared:
            self.shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            self.shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', '100', 'r1')")
        self.key, _ = create_key(keys_path(self.data), "100", "試し")

    def api(self, bodies_from=None, **options):
        return Api(Config(guild_id="1", channel_ids=(CHANNEL,), api=ApiSettings(role="member", bodies_from=bodies_from)), self.data, **options)

    def save(self, *messages):
        save_threads(self.private, self.shared, [Thread(CHANNEL, CHANNEL, "#架空", (), T0, tuple(messages))], set(), T0)


class ChangesTests(Base):
    def get(self, path, api=None, now=NOW):
        return (api or self.api()).handle(path, f"Bearer {self.key}", now)

    def test_continuing_from_the_last_number(self) -> None:
        self.save(message("m1"), message("m2"))
        status, body = self.get("/v1/changes?after=0")
        self.assertEqual(status, 200)
        self.assertEqual([row["kind"] for row in body["changes"]], ["thread.create", "message.create", "message.create"])
        self.assertEqual(body["changes"][1]["message_id"], "m1")
        self.assertEqual(body["changes"][1]["user_id"], "u1")
        self.assertEqual(body["first_seq"], body["changes"][0]["seq"])
        _, more = self.get(f"/v1/changes?after={body['next_after']}")
        self.assertEqual(more["changes"], [])
        self.assertEqual(more["next_after"], body["next_after"])

    def test_limit_pages_through(self) -> None:
        self.save(message("m1"), message("m2"), message("m3"))
        _, first = self.get("/v1/changes?after=0&limit=2")
        _, second = self.get(f"/v1/changes?after={first['next_after']}&limit=2")
        self.assertEqual(len(first["changes"]), 2)
        self.assertEqual(len(second["changes"]), 2)
        self.assertLess(first["changes"][-1]["seq"], second["changes"][0]["seq"])

    def test_no_text_in_the_changes(self) -> None:
        self.save(message(text="本文のしるし"))
        _, body = self.get("/v1/changes?after=0")
        self.assertNotIn("本文のしるし", str(body))

    def test_waiting_returns_as_soon_as_something_arrives(self) -> None:
        self.save(message("m1"))
        _, body = self.get("/v1/changes?after=0")
        seen = body["next_after"]
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 2:                                     # 待っているあいだに新しい発言が届く
                writer = open_shared(self.data / "shared.db")
                private = open_private(self.data / "private.db")
                save_threads(private, writer, [Thread(CHANNEL, CHANNEL, "#架空", (), T0, (message("m2"),))], set(), T0)
                writer.close()
                private.close()

        _, body = self.get(f"/v1/changes?after={seen}&wait=30", self.api(sleep=sleep, clock=lambda: 0.0))
        self.assertEqual([row["message_id"] for row in body["changes"]], ["m2"])
        self.assertEqual(len(sleeps), 2)

    def test_waiting_gives_up_after_the_time(self) -> None:
        moments = iter([0.0, 0.0, 1.0, 2.0, 3.0])
        sleeps = []
        _, body = self.get("/v1/changes?after=99&wait=2", self.api(sleep=sleeps.append, clock=lambda: next(moments)))
        self.assertEqual(body["changes"], [])
        self.assertEqual(body["next_after"], 99)
        self.assertEqual(len(sleeps), 2)

    def test_mistakes(self) -> None:
        for path in ("/v1/changes?after=x", "/v1/changes?wait=61", "/v1/changes?limit=0", "/v1/changes?who=1"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 400)

    def test_a_key_is_required(self) -> None:
        self.assertEqual(self.api().handle("/v1/changes", None, NOW)[0], 401)

    def test_requests_at_the_same_time_do_not_block_each_other(self) -> None:
        results = []
        api = self.api()
        threads = [threading.Thread(target=lambda: results.append(api.handle("/v1/changes?after=0", f"Bearer {self.key}", NOW)[0])) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, [200] * 4)


class BodiesTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.save(message("m1", text="本文のしるし"), message("m2", author="u9", text="外れる人の本文"))

    def texts(self, api, now=NOW, ids="m1"):
        return api.handle(f"/v1/texts?ids={ids}", f"Bearer {self.key}", now)

    def test_closed_when_no_date_is_set(self) -> None:              # 既定は閉じている
        self.assertEqual(self.texts(self.api())[0], 403)

    def test_closed_until_the_date_in_community_time(self) -> None:
        api = self.api(date(2026, 12, 1))
        status, body = self.texts(api)                               # 日本で 11月30日 23:59
        self.assertEqual(status, 403)
        self.assertNotIn("本文のしるし", str(body))
        self.assertEqual(self.texts(api, NOW + timedelta(minutes=1))[0], 200)   # 12月1日 0:00

    def test_the_text_is_returned_once_open(self) -> None:
        status, body = self.texts(self.api(date(2026, 11, 1)), ids="m1,m404")
        self.assertEqual(status, 200)
        self.assertEqual(body["texts"], [{"message_id": "m1", "content": "本文のしるし", "edited_at": None, "images": []}])

    def test_never_visible_as_a_table_even_when_open(self) -> None:  # 表の窓口から、日付の確かめを通らずに読めない
        for api in (self.api(), self.api(date(2026, 11, 1))):
            for path, status in (("/v1/tables/texts", 404), ("/v1/tables", 200), ("/v1/meta", 200)):
                got, body = api.handle(path, f"Bearer {self.key}", NOW)
                self.assertEqual(got, status, path)
                self.assertNotIn("本文のしるし", str(body))
                self.assertNotIn("'texts'", str(body.get("tables", "")))

    def test_image_texts_are_never_visible_as_a_table(self) -> None:   # 画像に写っている文字と説明も本文と同じ扱い（ADR 0063 判断5）
        for api in (self.api(), self.api(date(2026, 11, 1))):
            got, body = api.handle("/v1/tables/image_texts", f"Bearer {self.key}", NOW)
            self.assertEqual(got, 404)
            got, body = api.handle("/v1/tables", f"Bearer {self.key}", NOW)
            self.assertEqual(got, 200)
            self.assertNotIn("image_texts", str(body))
            self.assertIn("image_readings", str(body))   # 種類は印と同じ扱いなので、表の窓口に出る

    def test_filters_cannot_reach_the_text(self) -> None:
        status, body = self.api().handle("/v1/tables/messages?content=本文のしるし", f"Bearer {self.key}", NOW)
        self.assertEqual(status, 400)

    def test_an_excluded_person_and_a_deleted_message_are_gone(self) -> None:
        api = self.api(date(2026, 11, 1))
        purge_user(self.private, self.shared, "u9")
        delete_messages(self.private, self.shared, ["m1"])
        self.assertEqual(self.texts(api, ids="m1,m2")[1]["texts"], [])

    def test_a_forgotten_text_without_a_ledger_row_is_not_returned(self) -> None:   # 消し忘れても外に出ない（ADR 0028）
        with self.shared:
            self.shared.execute("INSERT INTO texts VALUES ('ghost', 't', '2026-11-01T00:00:00+00:00', '残った本文', NULL)")
        self.assertEqual(self.texts(self.api(date(2026, 11, 1)), ids="ghost")[1]["texts"], [])

    def test_mistakes(self) -> None:
        api = self.api(date(2026, 11, 1))
        too_many = ",".join(str(n) for n in range(101))
        for path in ("/v1/texts", f"/v1/texts?ids={too_many}", "/v1/texts?id=m1"):
            with self.subTest(path=path[:30]):
                self.assertEqual(api.handle(path, f"Bearer {self.key}", NOW)[0], 400)

    def test_the_year_limit_still_applies(self) -> None:            # ADR 0005
        self.assertEqual(expire_texts(self.shared, T0 + timedelta(days=366)), 2)
        self.assertEqual(self.texts(self.api(date(2026, 11, 1)))[1]["texts"], [])

    def test_settings(self) -> None:
        path = self.data / "neplector.toml"
        path.write_text('guild_id = "1"\nchannel_ids = ["2"]\n[api]\nbodies_from = 2026-12-01\n', encoding="utf-8")
        self.assertEqual(load_config(path).api.bodies_from, date(2026, 12, 1))
        for value in ('"2026-12-01"', "2026-12-01T00:00:00", "true"):
            path.write_text(f'guild_id = "1"\nchannel_ids = ["2"]\n[api]\nbodies_from = {value}\n', encoding="utf-8")
            with self.subTest(value=value), self.assertRaises(ConfigError):
                load_config(path)


class MoveTextsTests(unittest.TestCase):
    def old_private(self, directory: Path, count: int = 3) -> None:
        old = sqlite3.connect(directory / "private.db")
        old.executescript("""CREATE TABLE texts (message_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, created_at TEXT NOT NULL, content TEXT NOT NULL, edited_at TEXT);
                             CREATE INDEX texts_thread ON texts (thread_id);
                             CREATE TABLE excluded (user_id TEXT PRIMARY KEY, source TEXT NOT NULL, since TEXT NOT NULL);
                             INSERT INTO excluded VALUES ('u9', 'command', '2026-01-01');""")
        old.executemany("INSERT INTO texts VALUES (?, 't1', '2026-11-01T00:00:00+00:00', ?, NULL)", [(f"m{n}", f"架空 {n}") for n in range(count)])
        old.commit()
        old.close()

    def test_texts_move_and_nothing_else_does(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.old_private(directory)
        shared = open_shared(directory / "shared.db")
        private = open_private(directory / "private.db")
        self.assertEqual(shared.execute("SELECT COUNT(*) FROM texts").fetchone()[0], 3)
        self.assertEqual(shared.execute("SELECT content FROM texts WHERE message_id = 'm1'").fetchone()[0], "架空 1")
        self.assertIsNone(private.execute("SELECT 1 FROM sqlite_master WHERE name = 'texts'").fetchone())
        self.assertEqual(private.execute("SELECT user_id FROM excluded").fetchall(), [("u9",)])   # 除外の一覧は出さない
        self.assertIsNone(shared.execute("SELECT 1 FROM sqlite_master WHERE name = 'excluded'").fetchone())
        shared.close()
        private.close()

    def test_opening_again_changes_nothing(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.old_private(directory)
        for _ in range(3):
            shared = open_shared(directory / "shared.db")
            self.assertEqual(shared.execute("SELECT COUNT(*) FROM texts").fetchone()[0], 3)
            shared.close()

    def test_stopping_after_the_copy_loses_nothing(self) -> None:   # 写したあと、消す前に止まった
        directory = Path(tempfile.mkdtemp())
        shared = open_shared(directory / "shared.db")
        with shared:
            shared.execute("INSERT INTO texts VALUES ('m0', 't1', '2026-11-01T00:00:00+00:00', '新しい本文', NULL)")
        shared.close()
        self.old_private(directory)
        shared = open_shared(directory / "shared.db")
        self.assertEqual(shared.execute("SELECT COUNT(*) FROM texts").fetchone()[0], 3)
        self.assertEqual(shared.execute("SELECT content FROM texts WHERE message_id = 'm0'").fetchone()[0], "新しい本文")
        shared.close()

    def test_a_second_connection_open_at_the_same_time_is_fine(self) -> None:   # 本番では、スレッドごとに開く
        directory = Path(tempfile.mkdtemp())
        self.old_private(directory)
        private = open_private(directory / "private.db")
        first, second = open_shared(directory / "shared.db"), open_shared(directory / "shared.db")
        self.assertEqual(second.execute("SELECT COUNT(*) FROM texts").fetchone()[0], 3)
        for connection in (first, second, private):
            connection.close()


class AttachmentTests(Base):
    RAW = {"id": "m1", "channel_id": CHANNEL, "guild_id": "1", "author": {"id": "u1"}, "content": "架空", "type": 0, "timestamp": T0.isoformat(),
           "attachments": [{"id": "a1", "filename": "個人の名前入り.JPG", "content_type": "image/jpeg", "size": 1234, "url": "https://cdn.invalid/a1?ex=1"},
                           {"id": "a2", "filename": "noextension", "content_type": None, "size": 5, "url": "https://cdn.invalid/a2"}]}

    def send(self, kind, data, at=T0, excluded=frozenset()):
        handle_event(self.private, self.shared, kind, data, at, guild_id="1", tracked=set(), excluded=set(excluded), last_alive=None,
                     event_users=lambda event_id: [], channel_ids=(CHANNEL,), forum_ids=())

    def files(self):
        return self.shared.execute("SELECT attachment_id, kind, content_type, extension, size, url, url_at FROM attachment_files ORDER BY attachment_id").fetchall()

    def test_size_type_and_url_are_kept_but_not_the_name(self) -> None:
        self.send("MESSAGE_CREATE", self.RAW)
        self.assertEqual(self.files(), [("a1", "image", "image/jpeg", "jpg", 1234, "https://cdn.invalid/a1?ex=1", T0.isoformat()),
                                        ("a2", "other", None, None, 5, "https://cdn.invalid/a2", T0.isoformat())])
        self.assertNotIn("個人の名前入り", str(self.shared.execute("SELECT * FROM attachment_files").fetchall()))

    def test_fetching_again_refreshes_the_url_without_a_change(self) -> None:   # URL には期限がある
        self.send("MESSAGE_CREATE", self.RAW)
        before = self.shared.execute("SELECT COUNT(*) FROM changes WHERE message_id IS NOT NULL").fetchone()[0]
        raw = {**self.RAW, "attachments": [{**self.RAW["attachments"][0], "url": "https://cdn.invalid/a1?ex=2"}, self.RAW["attachments"][1]]}
        later = T0 + timedelta(hours=1)
        save_threads(self.private, self.shared, [Thread(CHANNEL, CHANNEL, "#架空", (), T0, (parse_message(raw),))], set(), later)
        self.assertEqual(self.files()[0][5:], ("https://cdn.invalid/a1?ex=2", later.isoformat()))
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM changes WHERE message_id IS NOT NULL").fetchone()[0], before)

    def test_an_update_without_attachments_keeps_them(self) -> None:
        self.send("MESSAGE_CREATE", self.RAW)
        update = {key: value for key, value in self.RAW.items() if key != "attachments"}
        self.send("MESSAGE_UPDATE", update)
        self.assertEqual(len(self.files()), 2)

    def test_removing_an_attachment_by_editing(self) -> None:
        self.send("MESSAGE_CREATE", self.RAW)
        self.send("MESSAGE_UPDATE", {**self.RAW, "attachments": [self.RAW["attachments"][1]], "edited_timestamp": (T0 + timedelta(minutes=1)).isoformat()})
        self.assertEqual([row[0] for row in self.files()], ["a2"])

    def test_deleted_messages_and_excluded_people_leave_no_files(self) -> None:
        self.send("MESSAGE_CREATE", self.RAW)
        delete_messages(self.private, self.shared, ["m1"])
        self.assertEqual(self.files(), [])
        self.send("MESSAGE_CREATE", {**self.RAW, "id": "m2"})
        purge_user(self.private, self.shared, "u1")
        self.assertEqual(self.files(), [])
        self.send("MESSAGE_CREATE", {**self.RAW, "id": "m3"}, excluded={"u1"})
        self.assertEqual(self.files(), [])

    def test_files_can_be_read_through_the_table_api(self) -> None:
        self.send("MESSAGE_CREATE", self.RAW)
        status, body = self.api().handle("/v1/tables/attachment_files?message_id=m1", f"Bearer {self.key}", NOW)
        self.assertEqual(status, 200)
        self.assertEqual(body["rows"][0]["size"], 1234)


if __name__ == "__main__":
    unittest.main()
