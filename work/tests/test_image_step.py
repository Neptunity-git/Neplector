"""30分ごとの処理のあとに画像を読む、つなぎのテスト（ADR 0063 判断4）。Discord と AI 係は偽物。架空の値だけを使う。"""

import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from neplector import cli
from neplector.config import Config, ImageSettings
from neplector.db import open_private, open_shared
from neplector.discord_requests import DiscordError
from neplector.image_queue import QueuedImage, ReadSummary
from neplector.image_step import MAX_IMAGE_BYTES, PER_CYCLE, describe_result, make_image_fetch, read_from_utc, read_images

NOW = datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc)
IMAGE = b"\x89PNG\r\n\x1a\nfake-image"
GOOD_REPLY = '{"kind": "photo", "description": "架空の写真。"}'
JST = timezone(timedelta(hours=9))


class FakeDiscord:
    """read_attachment(チャンネル, 発言, 添付) を覚え、決めた中身か例外を返す。"""

    def __init__(self, result=IMAGE):
        self.result, self.calls, self.posts = result, [], []

    def read_attachment(self, channel_id, message_id, attachment_id):
        self.calls.append((channel_id, message_id, attachment_id))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def post_message(self, channel_id, content, silent=True):
        self.posts.append((channel_id, content))


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        self.private = open_private(self.data / "private.db")
        self.shared = open_shared(self.data / "shared.db")
        self.config = Config(guild_id="1", channel_ids=("3",), utc_offset_hours=9,
                             images=ImageSettings(worker_url="http://worker.invalid:8100", read_from=date(2026, 12, 1)))

    def tearDown(self):
        self.private.close()
        self.shared.close()

    def add_image(self, message_id, author_id="u1", created_at="2026-12-02T00:00:00+00:00", size=100, thread_id="t1"):
        with self.shared:
            self.shared.execute(
                "INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                "VALUES (?, ?, 'c1', ?, ?, 1, 1, 0)", (message_id, thread_id, author_id, created_at))
            self.shared.execute(
                "INSERT INTO attachment_files (message_id, attachment_id, kind, content_type, extension, size, url, url_at) "
                "VALUES (?, 'a1', 'image', 'image/png', 'png', ?, 'https://cdn.invalid/x', ?)", (message_id, size, created_at))
            self.shared.execute(
                "INSERT INTO attachment_names (message_id, attachment_id, filename, created_at) VALUES (?, 'a1', 'x.png', ?)",
                (message_id, created_at))


class ReadFromTest(unittest.TestCase):
    def test_midnight_in_the_community_time_becomes_utc(self):
        self.assertEqual(read_from_utc(date(2026, 12, 1), JST), "2026-11-30T15:00:00+00:00")


class FetchTest(Base):
    def item(self, message_id="m1"):
        return QueuedImage(message_id, "a1", "2026-12-02T00:00:00+00:00", 0)

    def test_reads_from_the_thread_the_message_is_in(self):
        self.add_image("m1", thread_id="t9")
        client = FakeDiscord()
        self.assertEqual(make_image_fetch(self.shared, client, ())(self.item()), IMAGE)
        self.assertEqual(client.calls, [("t9", "m1", "a1")])

    def test_gone_or_hidden_messages_give_none(self):
        self.add_image("m1")
        for status in (403, 404):
            self.assertIsNone(make_image_fetch(self.shared, FakeDiscord(DiscordError(status, {})), ())(self.item()))

    def test_other_discord_failures_are_raised(self):     # 届かない・混んでいる：数えずに、次の回にまた試す
        self.add_image("m1")
        with self.assertRaises(DiscordError):
            make_image_fetch(self.shared, FakeDiscord(DiscordError(503, {})), ())(self.item())

    def test_too_large_images_are_not_downloaded(self):
        self.add_image("m1", size=MAX_IMAGE_BYTES + 1)
        client = FakeDiscord()
        self.assertIsNone(make_image_fetch(self.shared, client, ())(self.item()))
        self.assertEqual(client.calls, [])

    def test_excluded_authors_are_not_downloaded(self):   # 積んだあとに外れた人
        self.add_image("m1", author_id="gone")
        client = FakeDiscord()
        self.assertIsNone(make_image_fetch(self.shared, client, {"gone"})(self.item()))
        self.assertEqual(client.calls, [])

    def test_unknown_messages_give_none(self):
        self.assertIsNone(make_image_fetch(self.shared, FakeDiscord(), ())(self.item("nothing")))


class ReadImagesTest(Base):
    def llms(self):
        return (lambda prompt, image: "架空の文字"), (lambda prompt, image: GOOD_REPLY)

    def test_does_nothing_without_a_worker(self):
        self.add_image("m1")
        config = replace(self.config, images=ImageSettings())
        self.assertIsNone(read_images(self.private, self.shared, config, FakeDiscord(), (), NOW, *self.llms()))
        self.assertEqual(self.private.execute("SELECT COUNT(*) FROM image_queue").fetchone()[0], 0)

    def test_queues_from_read_from_in_the_community_time_and_reads(self):
        self.add_image("m1", created_at="2026-11-30T14:59:59+00:00")   # 12/1 0時（日本）より前
        self.add_image("m2", created_at="2026-11-30T15:00:00+00:00")   # ちょうど12/1 0時（日本）
        queued, summary = read_images(self.private, self.shared, self.config, FakeDiscord(), (), NOW, *self.llms())
        self.assertEqual(queued, 1)
        self.assertEqual(summary, ReadSummary(done=1, failed=0, gave_up=0, stopped=False))
        self.assertEqual(self.shared.execute("SELECT message_id, text, description FROM image_texts").fetchall(),
                         [("m2", "架空の文字", "架空の写真。")])

    def test_reads_at_most_per_cycle(self):
        for number in range(PER_CYCLE + 2):
            self.add_image(f"m{number:03}")
        queued, summary = read_images(self.private, self.shared, self.config, FakeDiscord(), (), NOW, *self.llms())
        self.assertEqual((queued, summary.done), (PER_CYCLE + 2, PER_CYCLE))


class DescribeTest(unittest.TestCase):
    def test_quiet_when_nothing_happened(self):
        self.assertIsNone(describe_result(0, ReadSummary(0, 0, 0, False)))

    def test_lines(self):
        self.assertEqual(describe_result(2, ReadSummary(2, 0, 0, False)), ("✅", "画像：積んだ 2・読んだ 2・失敗 0・諦めた 0"))
        icon, text = describe_result(0, ReadSummary(0, 1, 0, True))
        self.assertEqual(icon, "⚠️")
        self.assertIn("届かない・時間切れなので、残りは次の回に", text)

    def test_a_worker_error_is_told_apart_from_unreachable(self):   # 原因を見る場所（箱の中か、通り道か）が分かるように
        icon, text = describe_result(0, ReadSummary(0, 1, 0, True, worker_answered=True))
        self.assertEqual(icon, "⚠️")
        self.assertIn("受付の中で失敗したので、残りは次の回に", text)
        self.assertNotIn("届かない", text)


class ReportTest(Base):
    def test_failures_are_logged_without_raising(self):
        self.add_image("m1")
        out = []
        cli.read_images_and_report(self.private, self.shared, replace(self.config, log_channel_id="9"),
                                   FakeDiscord(DiscordError(503, {"message": "架空"})), NOW, out.append)
        self.assertEqual(len(out), 1)
        self.assertIn("画像を読めませんでした（DiscordError）", out[0])
        self.assertEqual(self.private.execute("SELECT status, attempts FROM image_queue").fetchall(), [("waiting", 0)])

    def test_nothing_without_a_worker(self):
        out = []
        cli.read_images_and_report(self.private, self.shared, replace(self.config, images=ImageSettings()), FakeDiscord(), NOW, out.append)
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()
