"""1回の処理のあとに、取りこぼしを運営者に知らせる（ADR 0066。cli.report_missed）。会話は架空。"""

import tempfile
import unittest
from pathlib import Path

from neplector import cli
from neplector.config import Config
from neplector.db import open_private, open_shared
from neplector.private_state import add_excluded
from datetime import datetime, timezone

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


class FakeDiscord:
    def __init__(self):
        self.posts = []

    def open_dm(self, user_id):
        return "dm-" + user_id

    def post_message(self, channel_id, text, silent=True):
        self.posts.append((channel_id, text))


class ReportMissedTest(unittest.TestCase):
    def setUp(self):
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        self.config = Config(guild_id="1", channel_ids=("100",), log_channel_id="9", admin_ids=("a1",), excluded_ids=("u7",))
        with self.shared:
            self.shared.execute("INSERT INTO channels (channel_id, kind, name) VALUES ('100', 'text', 'ch')")
            self.shared.execute("INSERT INTO listening_periods VALUES ('2026-12-07T09:00:00+00:00', '2026-12-07T11:00:00+00:00')")
        self.discord = FakeDiscord()
        self.out = []

    def add_late_message(self, message_id, author="u1"):
        with self.shared:
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                                "VALUES (?, '100', '100', ?, '2026-12-07T10:00:00+00:00', 1, 0, 3)", (message_id, author))
            self.shared.execute("INSERT INTO changes (at, kind, message_id, thread_id, channel_id, user_id) "
                                "VALUES ('2026-12-07T10:30:00+00:00', 'message.create', ?, '100', '100', ?)", (message_id, author))

    def report(self):
        cli.report_missed(self.private, self.shared, self.config, self.discord, self.out.append)

    def test_first_run_only_remembers(self):
        self.add_late_message("1")
        self.report()
        self.assertEqual((self.out, self.discord.posts), ([], []))

    def test_missed_goes_to_log_channel_and_dm(self):
        self.report()
        self.add_late_message("1")
        self.report()
        self.assertEqual([channel for channel, _ in self.discord.posts], ["9", "dm-a1"])
        self.assertIn("発言 1件・スレッド 0件", self.discord.posts[0][1])
        self.assertTrue(self.out[0].startswith("⚠️ 知らせで取りこぼした記録がありました"))
        self.report()   # 同じものは2回知らせない
        self.assertEqual(len(self.discord.posts), 2)

    def test_people_excluded_in_config_and_by_command_are_remembered(self):
        add_excluded(self.private, "u8", "command", NOW)
        self.report()
        self.add_late_message("1", author="u7")   # 設定で外していた人が戻った
        self.add_late_message("2", author="u8")   # コマンドで外していた人が戻った
        self.report()
        self.assertEqual(self.discord.posts, [])

    def test_failure_does_not_raise(self):
        self.report()
        self.shared.execute("DROP TABLE listening_periods")
        self.add_late_message("1")
        self.report()
        self.assertEqual(self.out, ["⚠️ 取りこぼしを数えられませんでした（OperationalError）。次の回にまた試します"])
        self.assertEqual(self.discord.posts, [])


if __name__ == "__main__":
    unittest.main()
