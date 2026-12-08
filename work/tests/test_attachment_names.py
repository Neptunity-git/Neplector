"""添付の元のファイル名（ADR 0045）。架空のデータだけを使う。"""

import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from neplector.api import Api
from neplector.api_keys import create_key, keys_path
from neplector.config import ApiSettings, Config
from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event
from neplector.private_state import expire_texts
from neplector.purge import delete_messages, purge_user

NOW = datetime(2026, 11, 10, 3, 0, tzinfo=timezone.utc)


def file(attachment_id, name, title=None):
    item = {"id": attachment_id, "filename": name, "content_type": "application/pdf", "size": 10, "url": f"https://x/{attachment_id}"}
    return {**item, "title": title} if title else item


def raw(message_id="1", files=(), **extra):
    return {"id": message_id, "channel_id": "10", "guild_id": "1", "author": {"id": "u1"}, "type": 0, "content": "",
            "timestamp": "2026-11-09T00:00:00+00:00", "attachments": list(files), **extra}


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        self.private, self.shared = open_private(self.data / "private.db"), open_shared(self.data / "shared.db")
        self.addCleanup(self.private.close)
        self.addCleanup(self.shared.close)
        with self.shared:
            self.shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            self.shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', 'k1', 'r1')")
        self.key, _ = create_key(keys_path(self.data), "k1", "架空")

    def event(self, kind, data, excluded=frozenset()):
        handle_event(self.private, self.shared, kind, data, NOW, guild_id="1", tracked=set(), excluded=set(excluded),
                     last_alive=None, event_users=lambda event_id: [], channel_ids=("10",), forum_ids=())

    def names(self):
        return self.shared.execute("SELECT message_id, attachment_id, filename FROM attachment_names ORDER BY 1, 2").fetchall()

    def api(self, opened=True, texts=1000):
        settings = ApiSettings(role="member", bodies_from=date(2026, 1, 1) if opened else None, hourly_text_alert=texts)
        return Api(Config(guild_id="1", channel_ids=("10",), api=settings), self.data)

    def get(self, path, opened=True):
        return self.api(opened).handle(path, f"Bearer {self.key}", NOW)


class KeepTests(Base):
    def test_the_original_name_is_kept_even_in_japanese(self):
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "架空の資料 最終版.pdf")]))
        self.assertEqual(self.names(), [("1", "a1", "架空の資料 最終版.pdf")])
        self.assertEqual(self.shared.execute("SELECT extension FROM attachment_files").fetchone(), ("pdf",))

    def test_bot_and_webhook_posts_keep_no_names(self):
        self.event("MESSAGE_CREATE", raw("2", [file("a2", "架空.pdf")], author={"id": "b1", "bot": True}))
        self.event("MESSAGE_CREATE", raw("3", [file("a3", "架空.pdf")], webhook_id="w1"))
        self.assertEqual(self.names(), [])

    def test_an_excluded_persons_file_leaves_nothing(self):
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "架空.pdf")]), excluded={"u1"})
        self.assertEqual(self.names(), [])

    def test_editing_away_a_file_removes_its_name(self):
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "一つ目.pdf"), file("a2", "二つ目.pdf")]))
        self.event("MESSAGE_UPDATE", raw(files=[file("a2", "二つ目.pdf")], edited_timestamp="2026-11-09T01:00:00+00:00"))
        self.assertEqual(self.names(), [("1", "a2", "二つ目.pdf")])

    def test_a_forwarded_file_keeps_its_name_until_the_original_author_leaves(self):
        self.event("MESSAGE_CREATE", raw("m9", author={"id": "u5"}))
        self.event("MESSAGE_CREATE", raw("1", message_reference={"type": 1, "message_id": "m9"},
                                         message_snapshots=[{"message": {"content": "", "attachments": [file("a1", "元の名前.pdf")]}}]))
        self.assertEqual(self.names(), [("1", "a1", "元の名前.pdf")])
        purge_user(self.private, self.shared, "u5")
        self.assertEqual(self.names(), [])


class TitleTests(Base):
    def test_the_japanese_name_from_title_is_kept_and_returned(self):    # Discord は filename から日本語を落とし、title に残す
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "file.pdf", "架空の資料"), file("a2", "plain.pdf")]))
        self.assertEqual(self.shared.execute("SELECT attachment_id, filename, title FROM attachment_names ORDER BY 1").fetchall(),
                         [("a1", "file.pdf", "架空の資料"), ("a2", "plain.pdf", None)])
        files = self.get("/v1/messages?ids=1")[1]["messages"][0]["attachments"]
        self.assertEqual([(f["filename"], f["title"]) for f in sorted(files, key=lambda f: f["attachment_id"])],
                         [("file.pdf", "架空の資料"), ("plain.pdf", None)])

    def test_closed_until_the_bodies_open(self):
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "file.pdf", "架空の資料")]))
        body = self.get("/v1/messages?ids=1", opened=False)[1]
        self.assertIsNone(body["messages"][0]["attachments"][0]["title"])
        self.assertNotIn("架空の資料", str(body))

    def test_a_bots_title_is_not_kept(self):
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "file.pdf", "架空")], webhook_id="w1"))
        self.assertEqual(self.names(), [])

    def test_an_old_file_gets_the_column(self):
        import sqlite3
        path = Path(tempfile.mkdtemp()) / "shared.db"
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE attachment_names (message_id TEXT, attachment_id TEXT, filename TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (message_id, attachment_id))")
        old.execute("INSERT INTO attachment_names VALUES ('1', 'a1', 'x.pdf', '2026-11-10')")
        old.commit()
        old.close()
        shared = open_shared(path)
        self.addCleanup(shared.close)
        self.assertEqual(shared.execute("SELECT filename, title FROM attachment_names").fetchall(), [("x.pdf", None)])


class RemoveTests(Base):
    def test_deleting_the_message_removes_it(self):
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "架空.pdf")]))
        delete_messages(self.private, self.shared, ["1"])
        self.assertEqual(self.names(), [])

    def test_opting_out_removes_it(self):
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "架空.pdf")]))
        purge_user(self.private, self.shared, "u1")
        self.assertEqual(self.names(), [])

    def test_it_expires_with_the_text(self):
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "架空.pdf")]))
        expire_texts(self.shared, datetime(2028, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(self.names(), [])
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM attachment_files").fetchone(), (1,))


class ApiTests(Base):
    def setUp(self):
        super().setUp()
        self.event("MESSAGE_CREATE", raw(files=[file("a1", "架空の資料.pdf")]))

    def test_given_after_the_bodies_open(self):
        files = self.get("/v1/messages?ids=1")[1]["messages"][0]["attachments"]
        self.assertEqual(files[0]["filename"], "架空の資料.pdf")
        body = self.get("/v1/messages?ids=1", opened=False)[1]
        self.assertIsNone(body["messages"][0]["attachments"][0]["filename"])
        self.assertNotIn("架空の資料", str(body))

    def test_not_a_table(self):
        self.assertNotIn("attachment_names", self.get("/v1/meta")[1]["tables"])
        self.assertEqual(self.get("/v1/tables/attachment_names")[0], 404)

    def test_counted_as_text_even_without_a_body(self):
        from neplector.api_guard import alerts_path
        api = self.api(texts=1)
        api.handle("/v1/messages?ids=1", f"Bearer {self.key}", NOW)
        self.assertFalse(alerts_path(self.data).exists())
        api.handle("/v1/messages?ids=1", f"Bearer {self.key}", NOW)
        self.assertTrue(alerts_path(self.data).exists())


if __name__ == "__main__":
    unittest.main()
