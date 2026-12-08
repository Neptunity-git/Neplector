"""バックアップ（ADR 0021）。架空のデータと、Discord の代わりで確かめる。"""

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.backup import BackupError, decrypt, encrypt, new_key, restore, restore_local, run_backup, run_local_backup, split

UTC = timezone.utc
NOW = datetime(2026, 11, 3, 19, 40, tzinfo=UTC)


class FakeDiscord:
    """チャンネル1つ分のメッセージを覚える Discord の代わり。添付は (発言, 添付) の ID → 中身 で持つ。"""

    def __init__(self, bot_id="b1"):
        self.bot_id, self.messages, self.files, self.next_id = bot_id, [], {}, 100

    def post_file(self, channel_id, content, file):
        name, data = file
        self.next_id += 1
        attachment_id = str(self.next_id + 5000)
        self.files[(str(self.next_id), attachment_id)] = data
        message = {"id": str(self.next_id), "content": content, "author": {"id": self.bot_id},
                   "attachments": [{"id": attachment_id, "url": f"https://cdn.example/{attachment_id}/{name}"}]}
        self.messages.insert(0, message)   # 新しい順
        return message

    def iter_messages(self, channel_id):
        return list(self.messages)

    def delete_message(self, channel_id, message_id):
        self.messages = [m for m in self.messages if m["id"] != message_id]

    def read_attachment(self, channel_id, message_id, attachment_id):
        return self.files[(message_id, attachment_id)]

    def get_own_user_id(self):
        return self.bot_id


class BackupCase(unittest.TestCase):
    """架空のデータ（2つの DB と設定）と、鍵と、Discord の代わり。"""

    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        self.data = self.directory / "data"
        self.data.mkdir()
        self.private = sqlite3.connect(self.data / "private.db")
        self.private.execute("CREATE TABLE texts (message_id TEXT, content TEXT)")
        self.private.execute("INSERT INTO texts VALUES ('m1', '架空の本文')")
        self.private.commit()
        self.shared = sqlite3.connect(self.data / "shared.db")
        self.shared.execute("CREATE TABLE messages (message_id TEXT)")
        self.shared.execute("INSERT INTO messages VALUES ('m1')")
        self.shared.commit()
        (self.data / "neplector.toml").write_text('guild_id = "1"\n', encoding="utf-8")
        self.key, self.discord = new_key(), FakeDiscord()

    def backup(self, at=NOW, keep_days=7):
        return run_backup({"private.db": self.private, "shared.db": self.shared}, self.data, self.discord, "c1", self.key, at, keep_days)


class BackupTests(BackupCase):
    def test_round_trip(self) -> None:
        self.backup()
        out = self.directory / "restored"
        restore(self.discord, "c1", self.key, out)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["neplector.toml", "private.db", "shared.db"])
        self.assertEqual(sqlite3.connect(out / "private.db").execute("SELECT content FROM texts").fetchall(), [("架空の本文",)])
        self.assertEqual(sqlite3.connect(out / "shared.db").execute("SELECT * FROM messages").fetchall(), [("m1",)])

    def test_the_message_says_nothing_about_the_contents(self) -> None:
        self.backup()
        self.assertEqual([m["content"] for m in self.discord.messages], ["neplector-backup 20261103T194000Z 1/1"])
        self.assertNotIn("架空の本文".encode(), b"".join(self.discord.files.values()))    # 暗号化されている

    def test_old_backups_are_gone_before_seven_days_pass(self) -> None:   # 次の朝まで待つと7日を過ぎる写しは、今朝消す（ADR 0067 判断1）
        self.backup(NOW - timedelta(days=6))
        self.backup(NOW - timedelta(days=5, hours=22))
        self.discord.messages.append({"id": "9", "content": "neplector-backup 20200101T000000Z 1/1", "author": {"id": "u5"},
                                      "attachments": []})   # ほかの人の投稿は消さない
        self.assertIn("古い写し 1つ", self.backup())
        self.assertEqual([m["content"].split()[1] for m in self.discord.messages],
                         ["20261103T194000Z", "20261028T214000Z", "20200101T000000Z"])

    def test_a_copy_never_outlives_seven_days_when_runs_come_daily(self) -> None:
        made = NOW - timedelta(seconds=5)
        self.backup(made)
        at = NOW
        while self.discord.messages and any(made.strftime("%Y%m%dT%H%M%SZ") in m["content"] for m in self.discord.messages):
            at += timedelta(days=1, seconds=-10)   # 毎朝の回が少し早まっても
            self.backup(at)
        self.assertLess(at - made, timedelta(days=7))
        self.assertGreater(at - made, timedelta(days=5))   # 早すぎても困る（復元に使える日数が減る）

    def test_wrong_key_cannot_open(self) -> None:
        self.backup()
        with self.assertRaises(BackupError):
            restore(self.discord, "c1", new_key(), self.directory / "restored")

    def test_only_complete_sets_are_restored(self) -> None:
        self.backup(NOW - timedelta(days=1))
        self.backup()
        self.discord.messages.pop(0)                              # 新しいほうのかけらが消えた
        self.discord.messages.insert(0, {"id": "50", "content": "neplector-backup 20261103T194000Z 2/2", "author": {"id": "b1"},
                                         "attachments": [{"id": "x", "url": "x"}]})
        out = self.directory / "restored"
        self.assertIn("20261102T194000Z", restore(self.discord, "c1", self.key, out))

    def test_restore_needs_an_empty_folder(self) -> None:
        self.backup()
        with self.assertRaises(BackupError):
            restore(self.discord, "c1", self.key, self.data)

    def test_large_backups_are_split(self) -> None:
        self.assertEqual([len(p) for p in split(b"x" * 25, 10)], [10, 10, 5])
        blob = encrypt(b"abc" * 1000, self.key)
        self.assertEqual(decrypt(b"".join(split(blob, 7)), self.key), b"abc" * 1000)

    def test_a_backup_in_many_parts_round_trips(self) -> None:
        with self.private:
            self.private.executemany("INSERT INTO texts VALUES (?, ?)", [(f"m{i}", f"架空 {i} " * 50) for i in range(2000)])
        import neplector.backup as backup
        original, backup.PART_BYTES = backup.PART_BYTES, 20_000
        try:
            self.backup()
        finally:
            backup.PART_BYTES = original
        self.assertGreater(len(self.discord.messages), 1)
        out = self.directory / "restored"
        restore(self.discord, "c1", self.key, out)
        self.assertEqual(sqlite3.connect(out / "private.db").execute("SELECT COUNT(*) FROM texts").fetchone(), (2001,))


class LocalBackupTests(BackupCase):
    """2か所目の写し（ADR 0053）：別のディスクのフォルダに置く。"""

    def setUp(self) -> None:
        super().setUp()
        self.copies = self.directory / "copies"
        self.copies.mkdir()

    def local(self, at=NOW, keep_days=7):
        return run_local_backup({"private.db": self.private, "shared.db": self.shared}, self.data, self.copies, self.key, at, keep_days)

    def names(self):
        return sorted(p.name for p in self.copies.iterdir())

    def test_round_trip(self) -> None:
        self.assertIn("古い写し 0つ", self.local())
        self.assertEqual(self.names(), ["neplector-backup-20261103T194000Z.bin"])
        self.assertNotIn("架空の本文".encode(), (self.copies / self.names()[0]).read_bytes())    # 暗号化されている
        out = self.directory / "restored"
        self.assertIn("20261103T194000Z", restore_local(self.copies, self.key, out))
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["neplector.toml", "private.db", "shared.db"])
        self.assertEqual(sqlite3.connect(out / "private.db").execute("SELECT content FROM texts").fetchall(), [("架空の本文",)])

    def test_the_same_copy_opens_from_discord_and_from_the_folder(self) -> None:   # 形は1つ。鍵も同じ
        self.backup()
        (self.copies / "neplector-backup-20261103T194000Z.bin").write_bytes(b"".join(self.discord.files.values()))
        restore_local(self.copies, self.key, self.directory / "restored")
        self.assertTrue((self.directory / "restored" / "shared.db").is_file())

    def test_old_copies_are_gone_before_seven_days_pass(self) -> None:   # 次の毎時まで待つと7日を過ぎる写しは、今消す（ADR 0067 判断1）
        self.local(NOW - timedelta(days=6, hours=23))
        self.local(NOW - timedelta(days=6, hours=21))
        (self.copies / "notes.txt").write_text("ほかのファイル", encoding="utf-8")           # 写しでないものは消さない
        (self.copies / "neplector-backup-20200101T000000Z.bin.part").write_bytes(b"x")    # 前に途中で止まった書きかけは片付ける
        self.assertIn("古い写し 1つ", self.local())
        self.assertEqual(self.names(), ["neplector-backup-20261027T224000Z.bin", "neplector-backup-20261103T194000Z.bin", "notes.txt"])

    def test_the_newest_or_the_named_copy_is_restored(self) -> None:
        self.local(NOW - timedelta(hours=1))
        with self.private:
            self.private.execute("INSERT INTO texts VALUES ('m2', '架空の本文2')")
        self.local()
        newest, named = self.directory / "newest", self.directory / "named"
        restore_local(self.copies, self.key, newest)
        restore_local(self.copies, self.key, named, "20261103T184000Z")
        count = "SELECT COUNT(*) FROM texts"
        self.assertEqual(sqlite3.connect(newest / "private.db").execute(count).fetchone(), (2,))
        self.assertEqual(sqlite3.connect(named / "private.db").execute(count).fetchone(), (1,))
        with self.assertRaises(BackupError):
            restore_local(self.copies, self.key, self.directory / "none", "20260101T000000Z")

    def test_a_missing_folder_is_an_error_and_is_not_made(self) -> None:   # つながっていないディスクの代わりに、元のディスクへ書かない
        self.copies.rmdir()
        with self.assertRaises(BackupError):
            self.local()
        self.assertFalse(self.copies.exists())
        with self.assertRaises(BackupError):
            restore_local(self.copies, self.key, self.directory / "restored")

    def test_wrong_key_cannot_open(self) -> None:
        self.local()
        with self.assertRaises(BackupError):
            restore_local(self.copies, new_key(), self.directory / "restored")
        self.assertFalse((self.directory / "restored").exists())

    def test_restore_needs_an_empty_folder(self) -> None:
        self.local()
        with self.assertRaises(BackupError):
            restore_local(self.copies, self.key, self.data)

    def test_from_the_command(self) -> None:                       # neplector restore --from：設定が無くても、鍵だけで戻せる
        import os
        from unittest import mock

        from neplector import cli
        self.local()
        empty, out = self.directory / "empty", self.directory / "restored"
        empty.mkdir()
        arguments = ["--data", str(empty), "restore", "--from", str(self.copies), "--out", str(out)]
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(cli, "ROOT", empty):
            self.assertEqual(cli.main(arguments), 2)               # 鍵が無い
        with mock.patch.dict(os.environ, {"NEPLECTOR_BACKUP_KEY": self.key}, clear=True), mock.patch.object(cli, "ROOT", empty):
            self.assertEqual(cli.main(arguments), 0)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["neplector.toml", "private.db", "shared.db"])


if __name__ == "__main__":
    unittest.main()
