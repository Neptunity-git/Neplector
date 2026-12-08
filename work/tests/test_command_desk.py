"""スラッシュコマンドの受け口（command_desk.py。ADR 0024 判断3・0047。登録は bot_client.py。ADR 0046 判断6）。

架空のデータと、架空の Interaction（discord.py の部品の代わり）で確かめる。Discord には送らない。discord.py が入っている環境で動く。
"""

import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import discord

from neplector import command_desk, commands
from neplector.api_keys import keys_path, load_keys
from neplector.command_desk import FAILED, CommandDesk
from neplector.config import ApiSettings, Config, ConfigError, load_config
from neplector.db import open_private, open_shared
from neplector.key_desk import KeyButton, KeyDesk, LabelModal

GUILD = "900"
NOW = datetime(2026, 11, 3, 1, 0, tzinfo=timezone.utc)


class FakeResponse:
    def __init__(self, calls):
        self.calls = calls

    async def defer(self, **options):
        self.calls.append(("defer", options))

    async def send_modal(self, modal):
        self.calls.append(("modal", modal))


class FakeInteraction:
    """discord.Interaction の、受け口が使うところだけ。返事は calls に順に残す。"""

    def __init__(self, user="u1", guild=int(GUILD), fail_edit=False):
        self.user, self.guild_id, self.calls = NS(id=user), guild, []
        self.response = FakeResponse(self.calls)
        self.fail_edit = fail_edit

    async def edit_original_response(self, **options):
        if self.fail_edit:
            raise discord.HTTPException(NS(status=404, reason="Not Found"), {"code": 10015, "message": "Unknown Webhook"})
        self.calls.append(("edit", options))

    def edited(self):
        return [options for kind, options in self.calls if kind == "edit"]


def ids_of(view):
    stack, found = list(view.to_components()), []
    while stack:
        item = stack.pop(0)
        if "custom_id" in item:
            found.append(item["custom_id"])
        stack[:0] = list(item.get("components") or []) + ([item["accessory"]] if item.get("accessory") else [])
    return found


def text_of(view):
    stack, found = list(view.to_components()), []
    while stack:
        item = stack.pop(0)
        if item.get("type") == 10:
            found.append(item["content"])
        stack[:0] = list(item.get("components") or [])
    return "\n".join(found)


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        open_private(self.directory / "private.db").close()
        with open_shared(self.directory / "shared.db") as shared:
            shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', 'u1', 'r1')")
        self.logs = []
        settings = ApiSettings(role="member", public_url="https://api.example.com")
        self.keys = KeyDesk(Config(guild_id=GUILD, channel_ids=("2",), api=settings), self.directory)
        self.desk = CommandDesk(GUILD, self.directory, self.logs.append, clock=lambda: NOW, keys=self.keys)
        self.addCleanup(self.desk.close)


class OptTests(Base):
    async def test_thinking_at_once_then_the_reply(self) -> None:
        interaction = FakeInteraction()
        await self.desk.opt(interaction, "optout")
        self.assertEqual(interaction.calls[0], ("defer", {"ephemeral": True, "thinking": True}))   # 3秒以内に「考え中」。本人にだけ見える
        self.assertEqual(interaction.edited()[0]["content"], commands.OPTED_OUT)
        self.assertEqual(interaction.edited()[0]["allowed_mentions"].to_dict()["parse"], [])        # 通知は飛ばさない
        private = open_private(self.directory / "private.db")
        self.addCleanup(private.close)
        self.assertEqual(private.execute("SELECT user_id, source FROM excluded").fetchall(), [("u1", "command")])
        self.assertEqual(self.logs, ["外れる人が1人増えました（記録を消しました）"])   # 誰かは書かない
        self.assertNotIn("u1", " ".join(self.logs))

    async def test_optin_is_logged_without_the_person(self) -> None:
        await self.desk.opt(FakeInteraction(), "optout")
        interaction = FakeInteraction()
        await self.desk.opt(interaction, "optin")
        self.assertEqual(interaction.edited()[0]["content"], commands.OPTED_IN)
        self.assertEqual(self.logs[-1], "戻った人が1人いました")

    async def test_another_server_is_refused(self) -> None:
        interaction = FakeInteraction(guild=999)
        await self.desk.opt(interaction, "optout")
        self.assertEqual(interaction.edited()[0]["content"], commands.WRONG_GUILD)

    async def test_a_processing_error_still_answers(self) -> None:
        def broken(*args):
            raise sqlite_error()
        interaction = FakeInteraction()
        with mock.patch.object(command_desk, "handle_command", broken):
            await self.desk.opt(interaction, "optout")
        self.assertEqual(interaction.edited()[0]["content"], FAILED)
        self.assertIn("コマンドの処理に失敗しました", self.logs[0])

    async def test_a_failed_edit_is_logged(self) -> None:
        await self.desk.opt(FakeInteraction(fail_edit=True), "optout")
        self.assertIn("コマンドの返事を書き換えられませんでした", self.logs[-1])

    async def test_db_work_runs_on_one_thread_away_from_discord(self) -> None:   # discord.py の流れを、DB で止めない
        seen = []
        await self.desk._in_thread(lambda private, shared: seen.append(threading.current_thread().name))
        await self.desk._in_thread(lambda private, shared: seen.append(threading.current_thread().name))
        self.assertEqual(len(set(seen)), 1)
        self.assertTrue(seen[0].startswith("commands"))
        self.assertNotEqual(seen[0], threading.current_thread().name)

    async def test_databases_wait_for_the_worker(self) -> None:
        timeouts = await self.desk._in_thread(lambda private, shared: [c.execute("PRAGMA busy_timeout").fetchone()[0] for c in (private, shared)])
        self.assertEqual(timeouts, [600000, 600000])


def sqlite_error():
    import sqlite3

    return sqlite3.OperationalError("database is locked")


class KeyScreenTests(Base):
    async def test_the_slash_command_shows_the_screen(self) -> None:
        interaction = FakeInteraction()
        await self.desk.open_keys(interaction)
        self.assertEqual(interaction.calls[0], ("defer", {"ephemeral": True, "thinking": True}))
        self.assertIn("nkey:new", ids_of(interaction.edited()[0]["view"]))

    async def test_a_button_is_answered_at_once_then_updated(self) -> None:
        interaction = FakeInteraction()
        await self.desk.press(interaction, "home", "0")
        self.assertEqual(interaction.calls[0], ("defer", {}))                    # 「受け取った」。あとで画面を書き換える
        self.assertEqual(len(interaction.edited()), 1)

    async def test_opening_an_input_changes_nothing_else(self) -> None:
        interaction = FakeInteraction()
        await self.desk.press(interaction, "new", "")
        self.assertEqual([kind for kind, _ in interaction.calls], ["modal"])
        self.assertIsInstance(interaction.calls[0][1], LabelModal)

    async def test_the_input_creates_and_the_log_never_has_the_key(self) -> None:
        interaction = FakeInteraction()
        await self.desk.submit(interaction, "new", "", "架空")
        self.assertEqual(interaction.calls[0], ("defer", {}))
        key = text_of(interaction.edited()[0]["view"]).split("```")[1].strip()
        self.assertEqual(len(load_keys(keys_path(self.directory))), 1)
        self.assertNotIn(key, "\n".join(self.logs))
        self.assertFalse(any("npk_" in line for line in self.logs))

    async def test_another_server_is_refused(self) -> None:
        interaction = FakeInteraction(guild=999)
        await self.desk.press(interaction, "home", "0")
        view = interaction.edited()[0]["view"]
        self.assertEqual(ids_of(view), [])
        self.assertIn(commands.WRONG_GUILD, text_of(view))

    async def test_a_failure_does_not_leak_details(self) -> None:
        def broken(*args):
            raise RuntimeError("内部の詳しいこと")
        self.keys.open = broken
        interaction = FakeInteraction()
        await self.desk.open_keys(interaction)
        view = interaction.edited()[0]["view"]
        self.assertIsInstance(view, discord.ui.LayoutView)                         # キーの画面の上でも出せる形
        self.assertNotIn("内部の詳しいこと", text_of(view))
        self.assertEqual(ids_of(view), [])
        self.assertEqual(self.logs, ["キーの画面の処理に失敗しました: RuntimeError"])


class CallbackTests(unittest.IsolatedAsyncioTestCase):
    """ボタン・入力欄は、押されたら client.desk に渡す（discord.py が callback・on_submit を呼ぶ）。"""

    async def test_buttons_and_inputs_reach_the_desk(self) -> None:
        calls = []

        class Desk:
            async def press(self, interaction, action, argument):
                calls.append(("press", action, argument))

            async def submit(self, interaction, action, argument, label):
                calls.append(("submit", action, argument, label))

        interaction = NS(client=NS(desk=Desk()))
        await KeyButton("show", "abc1234").callback(interaction)
        form = LabelModal("label", "abc1234", "名前を変える", "前の名前")
        form.name._value = "新しい名前"   # discord.py が、送られた値を入れるところ
        await form.on_submit(interaction)
        self.assertEqual(calls, [("press", "show", "abc1234"), ("submit", "label", "abc1234", "新しい名前")])


class GroupTests(unittest.TestCase):
    def test_the_command_and_its_subcommands(self) -> None:
        desk = CommandDesk(GUILD, Path(tempfile.mkdtemp()))
        self.addCleanup(desk.close)
        group = desk.group()
        self.assertEqual(group.name, "neplector")
        self.assertTrue(group.description)
        self.assertEqual([command.name for command in group.commands], ["optout", "optin", "key"])
        self.assertTrue(all(command.description for command in group.commands))


class SlashCommandSettingTests(unittest.TestCase):
    def load(self, extra: str):
        path = Path(tempfile.mkdtemp()) / "neplector.toml"
        path.write_text('guild_id = "1001"\nchannel_ids = ["3001"]\n' + extra, encoding="utf-8")
        return load_config(path)

    def test_off_until_the_switchover(self) -> None:
        self.assertFalse(self.load("").slash_commands)
        self.assertTrue(self.load("slash_commands = true\n").slash_commands)

    def test_only_true_or_false(self) -> None:
        for value in ('"true"', "1"):
            with self.subTest(value=value), self.assertRaises(ConfigError) as caught:
                self.load(f"slash_commands = {value}\n")
            self.assertIn("slash_commands", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
