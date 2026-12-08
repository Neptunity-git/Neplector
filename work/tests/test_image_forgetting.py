"""画像を読んだ結果を、本文と同じ扱いで消す（ADR 0063 判断5）。架空の会話・架空の画像の値だけを使う。

- 消された発言・外れた人・編集で外された画像：文字と説明（image_texts）も種類（image_readings）も消す。順番待ちの行も消す
- 1年：文字と説明だけを消し、種類は印と同じく残す
- 読んでいるあいだに消されたら、結果を書かない
"""

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from neplector.api import Api
from neplector.api_keys import create_key, keys_path
from neplector.config import ApiSettings, Config
from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event
from neplector.image_queue import QueuedImage, mark_done, read_waiting
from neplector.image_reading import ImageReading
from neplector.private_state import expire_texts
from neplector.purge import purge_user

UTC = timezone.utc
T0 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
GUILD, CHANNEL = "g1", "1000000000000000000"


def image(attachment_id, filename="架空.png"):
    return {"id": attachment_id, "filename": filename, "content_type": "image/png", "size": 100, "url": "https://cdn.invalid/x"}


def raw_message(message_id, author="u1", attachments=(), content="架空の発言", **extra):
    return {"id": message_id, "channel_id": CHANNEL, "guild_id": GUILD, "author": {"id": author, "username": "架空の人"},
            "content": content, "timestamp": T0.isoformat(), "type": 0, "attachments": list(attachments), **extra}


class Base(unittest.TestCase):
    def setUp(self):
        self.data = directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        self.addCleanup(self.private.close)
        self.addCleanup(self.shared.close)

    def send(self, kind, data, excluded=frozenset()):
        handle_event(self.private, self.shared, kind, data, T0, guild_id=GUILD, tracked=set(), excluded=set(excluded), last_alive=None,
                     event_users=lambda event_id: [], channel_ids=(CHANNEL,), forum_ids=())

    def read(self, message_id, attachment_id, created_at=T0.isoformat()):
        """順番待ちに積み、読んだことにする。"""
        with self.private:
            self.private.execute(
                "INSERT OR REPLACE INTO image_queue (message_id, attachment_id, created_at, queued_at, status, attempts, updated_at) "
                "VALUES (?, ?, ?, ?, 'waiting', 0, ?)", (message_id, attachment_id, created_at, T0.isoformat(), T0.isoformat()))
        return mark_done(self.private, self.shared, QueuedImage(message_id, attachment_id, created_at, 0),
                         ImageReading("screenshot", "架空の説明", "架空の文字"), "ocr-x", "vision-y", T0)

    def results(self, table):
        return sorted(self.shared.execute(f"SELECT message_id, attachment_id FROM {table}").fetchall())

    def queue(self):
        return sorted(self.private.execute("SELECT message_id, attachment_id, status FROM image_queue").fetchall())


class DeletedMessageTest(Base):
    def test_deleting_a_message_removes_its_image_results(self):
        self.send("MESSAGE_CREATE", raw_message("m1", attachments=[image("a1")]))
        self.send("MESSAGE_CREATE", raw_message("m2", attachments=[image("a2")]))
        self.read("m1", "a1")
        self.read("m2", "a2")
        self.send("MESSAGE_DELETE", {"id": "m1", "channel_id": CHANNEL, "guild_id": GUILD})
        self.assertEqual(self.results("image_texts"), [("m2", "a2")])
        self.assertEqual(self.results("image_readings"), [("m2", "a2")])
        self.assertEqual(self.queue(), [("m2", "a2", "done")])

    def test_bulk_delete_too(self):
        self.send("MESSAGE_CREATE", raw_message("m1", attachments=[image("a1")]))
        self.read("m1", "a1")
        self.send("MESSAGE_DELETE_BULK", {"ids": ["m1"], "channel_id": CHANNEL, "guild_id": GUILD})
        self.assertEqual(self.results("image_texts"), [])
        self.assertEqual(self.results("image_readings"), [])


class ExcludedPersonTest(Base):
    def test_the_persons_images_are_removed_and_others_stay(self):
        self.send("MESSAGE_CREATE", raw_message("m1", author="u1", attachments=[image("a1")]))
        self.send("MESSAGE_CREATE", raw_message("m2", author="u2", attachments=[image("a2")]))
        self.read("m1", "a1")
        self.read("m2", "a2")
        purge_user(self.private, self.shared, "u2")
        self.assertEqual(self.results("image_texts"), [("m1", "a1")])
        self.assertEqual(self.results("image_readings"), [("m1", "a1")])
        self.assertEqual(self.queue(), [("m1", "a1", "done")])

    def test_images_inside_a_forward_of_the_persons_message_are_removed(self):   # 元の発言者が外れたら消す（0063 の転送）
        self.send("MESSAGE_CREATE", raw_message("m1", author="u2", attachments=[image("a1")]))
        self.send("MESSAGE_CREATE", raw_message(
            "m2", author="u1", content="", attachments=[image("a3")],
            message_reference={"type": 1, "message_id": "m1", "channel_id": CHANNEL, "guild_id": GUILD},
            message_snapshots=[{"message": {"content": "", "timestamp": T0.isoformat(), "attachments": [image("a2")]}}]))
        self.read("m2", "a2")   # 転送の中の画像
        self.read("m2", "a3")   # 転送した人が自分で貼った画像
        purge_user(self.private, self.shared, "u2")
        self.assertEqual(self.results("image_texts"), [("m2", "a3")])
        self.assertEqual(self.results("image_readings"), [("m2", "a3")])


class EditedMessageTest(Base):
    def test_an_image_removed_by_editing_loses_its_results(self):
        self.send("MESSAGE_CREATE", raw_message("m1", attachments=[image("a1"), image("a2")]))
        self.read("m1", "a1")
        self.read("m1", "a2")
        self.send("MESSAGE_UPDATE", raw_message("m1", attachments=[image("a2")]))
        self.assertEqual(self.results("image_texts"), [("m1", "a2")])
        self.assertEqual(self.results("image_readings"), [("m1", "a2")])

    def test_editing_only_the_text_keeps_the_results(self):
        self.send("MESSAGE_CREATE", raw_message("m1", attachments=[image("a1")]))
        self.read("m1", "a1")
        self.send("MESSAGE_UPDATE", raw_message("m1", content="直した発言", attachments=[image("a1")]))
        self.assertEqual(self.results("image_texts"), [("m1", "a1")])

    def test_removing_every_image_removes_every_result(self):
        self.send("MESSAGE_CREATE", raw_message("m1", attachments=[image("a1")]))
        self.read("m1", "a1")
        self.send("MESSAGE_UPDATE", raw_message("m1", attachments=[]))
        self.assertEqual(self.results("image_texts"), [])
        self.assertEqual(self.results("image_readings"), [])


class OneYearTest(Base):
    def test_text_and_description_go_after_a_year_but_the_kind_stays(self):
        self.send("MESSAGE_CREATE", raw_message("m1", attachments=[image("a1")]))
        self.send("MESSAGE_CREATE", raw_message("m2", attachments=[image("a2")]))
        self.read("m1", "a1", created_at=(T0 - timedelta(days=400)).isoformat())
        self.read("m2", "a2", created_at=(T0 - timedelta(days=10)).isoformat())
        expire_texts(self.shared, T0, 365)
        self.assertEqual(self.results("image_texts"), [("m2", "a2")])
        self.assertEqual(self.results("image_readings"), [("m1", "a1"), ("m2", "a2")])


class DeletedWhileReadingTest(Base):
    def test_nothing_is_written_when_the_message_went_away(self):
        self.send("MESSAGE_CREATE", raw_message("m1", attachments=[image("a1")]))
        with self.private:
            self.private.execute(
                "INSERT INTO image_queue (message_id, attachment_id, created_at, queued_at, status, attempts, updated_at) "
                "VALUES ('m1', 'a1', ?, ?, 'waiting', 0, ?)", (T0.isoformat(), T0.isoformat(), T0.isoformat()))

        def fetch(item):   # 画像を取ったあと、読んでいるあいだに発言が消された
            with self.shared:
                self.shared.execute("DELETE FROM attachment_names WHERE message_id = 'm1'")
            return b"fake-image"

        summary = read_waiting(self.private, self.shared, fetch, lambda prompt, data: "架空の文字",
                               lambda prompt, data: '{"kind": "photo", "description": "架空の説明"}', "ocr-x", "vision-y", 5, T0)
        self.assertEqual((summary.done, summary.gave_up), (0, 1))
        self.assertEqual(self.results("image_texts"), [])
        self.assertEqual(self.results("image_readings"), [])
        self.assertEqual(self.queue(), [("m1", "a1", "gave_up")])


class ApiTest(Base):
    """本文と同じ窓口（/v1/texts・/v1/messages）で、設定の api.bodies_from の日から返す。"""

    def setUp(self):
        super().setUp()
        with self.shared:
            self.shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            self.shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', 'k1', 'r1')")
        self.key, _ = create_key(keys_path(self.data), "k1", "架空")
        self.send("MESSAGE_CREATE", raw_message("m1", content="", attachments=[image("a1")]))    # 文字の無い、画像だけの発言
        self.send("MESSAGE_CREATE", raw_message("m2", content="架空の本文", attachments=[image("a2")]))
        self.read("m1", "a1")
        self.read("m2", "a2")

    def get(self, path, opened=True):
        api = Api(Config(guild_id=GUILD, channel_ids=(CHANNEL,), api=ApiSettings(role="member", bodies_from=date(2026, 11, 1) if opened else None)),
                  self.data)
        return api.handle(path, f"Bearer {self.key}", T0)

    def test_texts_include_image_results_even_without_text(self):
        status, body = self.get("/v1/texts?ids=m1,m2")
        self.assertEqual(status, 200)
        image_result = [{"attachment_id": "a1", "text": "架空の文字", "description": "架空の説明"}]
        self.assertIn({"message_id": "m1", "content": None, "edited_at": None, "images": image_result}, body["texts"])
        self.assertIn("架空の本文", str(body))
        self.assertEqual(len(body["texts"]), 2)

    def test_only_the_latest_reading_is_returned(self):
        mark_done(self.private, self.shared, QueuedImage("m1", "a1", T0.isoformat(), 0),
                  ImageReading("photo", "新しい説明", "新しい文字"), "ocr-x", "vision-z", T0)
        images = self.get("/v1/texts?ids=m1")[1]["texts"][0]["images"]
        self.assertEqual(images, [{"attachment_id": "a1", "text": "新しい文字", "description": "新しい説明"}])

    def test_messages_carry_them_on_the_attachment(self):
        files = self.get("/v1/messages?ids=m1")[1]["messages"][0]["attachments"]
        self.assertEqual((files[0]["image_text"], files[0]["image_description"]), ("架空の文字", "架空の説明"))

    def test_closed_until_the_bodies_open(self):
        self.assertEqual(self.get("/v1/texts?ids=m1", opened=False)[0], 403)
        status, body = self.get("/v1/messages?ids=m1", opened=False)
        self.assertEqual(status, 200)
        self.assertIsNone(body["messages"][0]["attachments"][0]["image_text"])
        self.assertNotIn("架空の文字", str(body))
        self.assertNotIn("架空の説明", str(body))

    def test_a_leftover_without_a_ledger_row_is_not_returned(self):   # 消し忘れても外に出ない（ADR 0028）
        with self.shared:
            self.shared.execute("INSERT INTO image_texts VALUES (999, 'ghost', 'a9', ?, '残った文字', '残った説明')", (T0.isoformat(),))
        self.assertEqual(self.get("/v1/texts?ids=ghost")[1]["texts"], [])


if __name__ == "__main__":
    unittest.main()
