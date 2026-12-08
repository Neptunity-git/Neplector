import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from neplector import cli
from neplector.config import Config
from neplector.cycle import CycleResult

END = datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc)


def result(**changes) -> CycleResult:
    values = dict(run_id=1, status="ok", error=None, conversations=4, transcripts=5, failed=0,
                  topics_refreshed=False, read_through=END)
    values.update(changes)
    return CycleResult(**values)


class SummarizeTests(unittest.TestCase):
    def test_ok(self) -> None:
        self.assertEqual(cli.summarize(result(), 0.00123),
                         ("✅", "処理が終わりました（読んだ会話 4・読めなかったもの 0・費用 $0.0012）"))

    def test_unreadable_conversations_are_warnings(self) -> None:
        icon, text = cli.summarize(result(failed=1), None)
        self.assertEqual(icon, "⚠️")
        self.assertIn("費用 不明", text)

    def test_error(self) -> None:
        self.assertEqual(cli.summarize(result(status="error", error="OSError: ネットワークなし", read_through=None), None),
                         ("❌", "処理に失敗しました（OSError: ネットワークなし）"))


class FakeDiscord:
    def __init__(self, broken=()):
        self.broken, self.sent = set(broken), []

    def open_dm(self, user_id):
        if user_id in self.broken:
            raise OSError("DM を開けない")
        return "dm-" + user_id

    def post_message(self, channel_id, content, silent=True):
        self.sent.append((channel_id, content, silent))


class AdminNoticeTests(unittest.TestCase):
    def test_who_is_told(self) -> None:
        self.assertFalse(cli.needs_admin_notice(result()))
        self.assertFalse(cli.needs_admin_notice(result(failed=2)))   # 読めなかったまとまりは、ログの1行だけ
        self.assertTrue(cli.needs_admin_notice(result(status="error", error="x")))

    def test_dm_to_each_admin_and_failures_do_not_raise(self) -> None:
        discord = FakeDiscord(broken={"a2"})
        unsent = cli.notify_admins(discord, ("a1", "a2", "a3"), "⚠️", "失敗したサービス：svc-a（終了コード 1）")
        self.assertEqual(unsent, ["a2"])
        self.assertEqual(discord.sent, [
            ("dm-a1", "⚠️ Neplector：失敗したサービス：svc-a（終了コード 1）", False),   # 通知音を鳴らす
            ("dm-a3", "⚠️ Neplector：失敗したサービス：svc-a（終了コード 1）", False),
        ])

    def test_tell_admins_writes_the_log_channel_and_dms(self) -> None:
        discord, out = FakeDiscord(broken={"a2"}), []
        config = Config(guild_id="1", channel_ids=("3",), log_channel_id="9", admin_ids=("a1", "a2"))
        cli.tell_admins(discord, config, "⚠️", "サービス svc-a が失敗しました（終了コード 1）", out=out.append)
        self.assertEqual([sent[0] for sent in discord.sent], ["9", "dm-a1"])
        self.assertIn("svc-a", discord.sent[0][1])
        self.assertEqual(out, ["運営者 1人に DM を送れませんでした"])
        out.clear()
        cli.tell_admins(FakeDiscord(), Config(guild_id="1", channel_ids=("3",)), "⚠️", "x", out=out.append)
        self.assertEqual(out, ["運営者（admin_ids）が設定に無いので、DM では知らせていません"])


class CycleCommandTests(unittest.TestCase):
    def test_missing_secrets_stop_before_anything_runs(self) -> None:
        data = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(cli, "ROOT", Path(data)):
            self.assertEqual(cli.main(["--data", data, "cycle"]), 2)
        self.assertEqual(list(Path(data).iterdir()), [])   # データベースも作らない

    def test_members_needs_only_the_bot_token(self) -> None:
        data = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}, clear=True), mock.patch.object(cli, "ROOT", Path(data)):
            self.assertEqual(cli.main(["--data", data, "members"]), 2)
        self.assertEqual(list(Path(data).iterdir()), [])

    def test_another_data_folder_never_falls_back_to_the_production_bot(self) -> None:
        root, data = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (root / ".env").write_text("DISCORD_BOT_TOKEN=production\nANTHROPIC_API_KEY=key\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(cli, "ROOT", root):
            self.assertEqual(cli.main(["--data", str(data), "members"]), 2)
            self.assertNotEqual(os.environ.get("DISCORD_BOT_TOKEN"), "production")

    def test_another_data_folder_cannot_reuse_the_production_token(self) -> None:
        root, data = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (root / ".env").write_text('DISCORD_BOT_TOKEN="same"\n', encoding="utf-8")
        (data / ".env").write_text("DISCORD_BOT_TOKEN=same\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(cli, "ROOT", root):
            self.assertEqual(cli.main(["--data", str(data), "members"]), 2)

    def test_another_data_folder_uses_its_own_bot_and_the_shared_ai_key(self) -> None:
        root, data = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (root / ".env").write_text("DISCORD_BOT_TOKEN=production\nANTHROPIC_API_KEY=key\n", encoding="utf-8")
        (data / ".env").write_text("DISCORD_BOT_TOKEN=test\n", encoding="utf-8")
        (data / "neplector.toml").write_text('guild_id = "1"\nchannel_ids = ["2"]\n', encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(cli, "ROOT", root):
            config = cli._load(cli.argparse.Namespace(data=str(data)), ("DISCORD_BOT_TOKEN", "ANTHROPIC_API_KEY"))
            self.assertEqual((os.environ["DISCORD_BOT_TOKEN"], os.environ["ANTHROPIC_API_KEY"]), ("test", "key"))
        self.assertEqual(config.guild_id, "1")

    def test_the_production_folder_uses_the_root_env(self) -> None:
        root = Path(tempfile.mkdtemp())
        (root / "data").mkdir()
        (root / ".env").write_text("DISCORD_BOT_TOKEN=production\n", encoding="utf-8")
        (root / "data" / "neplector.toml").write_text('guild_id = "1"\nchannel_ids = ["2"]\n', encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(cli, "ROOT", root):
            self.assertIsNotNone(cli._load(cli.argparse.Namespace(data=str(root / "data")), ("DISCORD_BOT_TOKEN",)))
            self.assertEqual(os.environ["DISCORD_BOT_TOKEN"], "production")


if __name__ == "__main__":
    unittest.main()
