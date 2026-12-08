"""タスク 0029 の受け入れのテスト（Claude が書いた。実装担当は変えない）。`/neplector optout`・`optin`（ADR 0004 判断2・0011 判断2）。
架空のデータで確かめる。"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector import commands
from neplector.commands import handle_command
from neplector.db import open_private, open_shared
from neplector.private_state import add_excluded

GUILD = "900"
NOW = datetime(2026, 11, 3, 1, 0, tzinfo=timezone.utc)


def slash(sub: str, user: str = "u1", guild: str = GUILD) -> tuple[str, str, str]:
    """打たれたコマンド：サブコマンド・サーバー・打った人。"""
    return sub, guild, user


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES ('t1', 'c1', 'u2', '2026-10-01T00:00:00+00:00', '料理', '[]')")
            for message_id, author in (("m1", "u1"), ("m2", "u2"), ("m3", "u1")):
                self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, "
                                    "has_attachments, length) VALUES (?, 't1', 'c1', ?, '2026-10-01T02:00:00+00:00', NULL, 1, 0, 2)",
                                    (message_id, author))
        with self.private:
            for message_id in ("m1", "m2", "m3"):
                self.shared.execute("INSERT INTO texts VALUES (?, 't1', '2026-10-01T02:00:00+00:00', 'テキスト', NULL)", (message_id,))

    def run_command(self, command: tuple[str, str, str]) -> str:
        sub, guild, user = command
        return handle_command(sub, guild, user, GUILD, self.private, self.shared, NOW)

    def excluded(self) -> list[tuple]:
        return [tuple(row) for row in self.private.execute("SELECT user_id, source, since FROM excluded ORDER BY user_id")]

    def messages(self) -> list[str]:
        return [row[0] for row in self.shared.execute("SELECT message_id FROM messages ORDER BY message_id")]

    def texts(self) -> list[str]:
        return [row[0] for row in self.shared.execute("SELECT message_id FROM texts ORDER BY message_id")]

    def queue(self) -> list[tuple]:
        return [tuple(row) for row in self.private.execute("SELECT kind, target_id FROM forget_queue ORDER BY seq")]

    # ほかのサーバー・知らないサブコマンド

    def test_another_server_is_refused(self) -> None:
        self.assertEqual(self.run_command(slash("optout", guild="901")), commands.WRONG_GUILD)
        self.assertEqual(self.excluded(), [])

    def test_an_unknown_subcommand_is_a_mistake(self) -> None:          # 登録したサブコマンドしか、discord.py は呼ばない
        with self.assertRaises(ValueError):
            self.run_command(slash("me"))
        self.assertEqual(self.excluded(), [])

    # 外れる

    def test_optout_excludes_and_purges_at_once(self) -> None:
        self.assertEqual(self.run_command(slash("optout")), commands.OPTED_OUT)
        self.assertEqual(self.excluded(), [("u1", "command", NOW.isoformat())])
        self.assertEqual(self.messages(), ["m2"])                                # 本人の発言は台帳から消える
        self.assertEqual(self.texts(), ["m2"])                                   # 本文も
        self.assertIn(("user", "u1"), self.queue())                              # サービスに「忘れて」と伝える

    def test_optout_twice_says_already(self) -> None:
        self.run_command(slash("optout"))
        queued = self.queue()
        self.assertEqual(self.run_command(slash("optout")), commands.ALREADY_OUT)
        self.assertEqual(self.queue(), queued)                                   # 2回は入れない
        self.assertEqual(self.excluded(), [("u1", "command", NOW.isoformat())])

    def test_optout_when_excluded_by_the_operator(self) -> None:
        add_excluded(self.private, "u1", "config", NOW)
        self.assertEqual(self.run_command(slash("optout")), commands.ADMIN_OUT)
        self.assertEqual(self.excluded(), [("u1", "config", NOW.isoformat())])

    # 戻る

    def test_optin_after_optout(self) -> None:
        self.run_command(slash("optout"))
        self.assertEqual(self.run_command(slash("optin")), commands.OPTED_IN)
        self.assertEqual(self.excluded(), [])
        self.assertEqual(self.messages(), ["m2"])                                # 消した記録は戻らない

    def test_optin_when_not_excluded(self) -> None:
        self.assertEqual(self.run_command(slash("optin")), commands.NOT_OUT)
        self.assertEqual(self.excluded(), [])

    def test_optin_cannot_undo_the_operator(self) -> None:
        add_excluded(self.private, "u1", "config", NOW)
        self.assertEqual(self.run_command(slash("optin")), commands.ADMIN_NO_RETURN)
        self.assertEqual(self.excluded(), [("u1", "config", NOW.isoformat())])

    def test_only_the_person_who_typed_it_is_affected(self) -> None:
        self.run_command(slash("optout", user="u2"))
        self.assertEqual([row[0] for row in self.excluded()], ["u2"])
        self.assertEqual(self.messages(), ["m1", "m3"])

    # 返事の文

    def test_replies_are_distinct_and_mention_the_way_back(self) -> None:
        replies = [commands.OPTED_OUT, commands.ALREADY_OUT, commands.ADMIN_OUT, commands.OPTED_IN, commands.NOT_OUT,
                   commands.ADMIN_NO_RETURN, commands.WRONG_GUILD]
        self.assertEqual(len(set(replies)), len(replies))
        self.assertIn("/neplector optin", commands.OPTED_OUT)
        self.assertIn("/neplector optin", commands.ALREADY_OUT)


if __name__ == "__main__":
    unittest.main()
