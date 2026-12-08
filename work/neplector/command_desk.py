"""スラッシュコマンド `/neplector` の受け口（ADR 0024 判断3・0047）。`serve` が、設定の `slash_commands = true` のときに使う。

- コマンドは discord.py の `app_commands.Group`（NeplectorCommands）。キーの画面のボタン・入力欄は key_desk.py（KeyButton・LabelModal）で、
  押されたら、ここ（client.desk）の press・submit が呼ばれる
- 最初の返事（「考え中」・「受け取った」・入力欄を開く）は、受けてすぐ、discord.py の流れの中で出す（Discord は3秒以内の返事を求める）
- DB を読み書きする処理は、コマンド専用のスレッド1本で、順に行う（自分の DB のつなぎ。仕事のスレッドが書いているあいだは待つ）。
  そのあいだ、discord.py の流れは止めない。終わったら、返事を書き換える（15分以内）
- 登録は、ゲートウェイがつなぐ前に、サーバーごとに行う（bot_client.register_commands。ADR 0046 判断6）
- キーそのものはログに書かない。誰が外れた・戻ったかも書かない
"""

from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import discord
from discord import app_commands

from . import key_desk
from .commands import OPTED_IN, OPTED_OUT, WRONG_GUILD, handle_command
from .db import open_private, open_shared

FAILED = "うまくいきませんでした。少ししてから、もう一度打ってください。"
WAIT_MS = 10 * 60 * 1000   # 仕事のスレッドが DB に書いているあいだ、待つ長さ（返事を書き換えられる15分より短く）


class NeplectorCommands(app_commands.Group):
    """`/neplector` とサブコマンド。処理は CommandDesk に渡す。"""

    def __init__(self, desk: "CommandDesk") -> None:
        super().__init__(name="neplector", description="Neplector（このサーバーの会話の記録）")
        self.desk = desk

    @app_commands.command(description="自分の発言を、記録と AI の読み取りから外す（これまでの分も消す）")
    async def optout(self, interaction: discord.Interaction) -> None:
        await self.desk.opt(interaction, "optout")

    @app_commands.command(description="記録に戻る")
    async def optin(self, interaction: discord.Interaction) -> None:
        await self.desk.opt(interaction, "optin")

    @app_commands.command(description="API のキーを作る・確かめる・消す（member の人）")
    async def key(self, interaction: discord.Interaction) -> None:
        await self.desk.open_keys(interaction)


class CommandDesk:
    dynamic_items = (key_desk.KeyButton,)   # discord.py に、custom_id から作り直してもらうボタン

    def __init__(self, guild_ids: str | tuple[str, ...], data_dir: Path, log: Callable[[str], None] = print,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), keys: key_desk.KeyDesk | None = None) -> None:
        self.data_dir, self.log, self.clock, self.keys = data_dir, log, clock, keys
        self.guild_ids = (guild_ids,) if isinstance(guild_ids, str) else tuple(guild_ids)
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="commands")
        self._databases: tuple[sqlite3.Connection, sqlite3.Connection] | None = None   # コマンド専用のスレッドの中でだけ触る

    def group(self) -> NeplectorCommands:
        return NeplectorCommands(self)

    def open_databases(self) -> tuple[sqlite3.Connection, sqlite3.Connection]:
        private, shared = open_private(self.data_dir / "private.db"), open_shared(self.data_dir / "shared.db")
        for connection in (private, shared):
            connection.execute(f"PRAGMA busy_timeout = {WAIT_MS}")
        return private, shared

    def _in_thread(self, job: Callable[[sqlite3.Connection, sqlite3.Connection], object]) -> asyncio.Future:
        """job(private, shared) を、コマンド専用のスレッドで動かす。DB は、そのスレッドで初めて使うときに開く。"""
        def run():
            if self._databases is None:
                self._databases = self.open_databases()
            return job(*self._databases)
        return asyncio.get_running_loop().run_in_executor(self._thread, run)

    def close(self) -> None:
        """DB を閉じ、コマンド専用のスレッドを終える。"""
        def close_databases() -> None:
            if self._databases is not None:
                for connection in self._databases:
                    connection.close()
                self._databases = None
        self._thread.submit(close_databases).result()
        self._thread.shutdown()

    async def _edit(self, interaction: discord.Interaction, what: str, **options) -> None:
        try:
            await interaction.edit_original_response(allowed_mentions=discord.AllowedMentions.none(), **options)
        except discord.HTTPException as error:
            self.log(f"{what}を書き換えられませんでした: {type(error).__name__}")

    # ---- /neplector optout・optin ----

    async def opt(self, interaction: discord.Interaction, sub: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)   # 「考え中」。本人にだけ見える
        guild_id, user_id = interaction.guild_id, interaction.user.id

        def job(private, shared) -> str:
            try:
                text = handle_command(sub, guild_id, user_id, self.guild_ids, private, shared, self.clock())
            except Exception as error:  # noqa: BLE001（1件の失敗で、ほかのコマンドを止めない）
                self.log(f"コマンドの処理に失敗しました: {type(error).__name__}: {error}")
                return FAILED
            if text == OPTED_OUT:
                self.log("外れる人が1人増えました（記録を消しました）")
            elif text == OPTED_IN:
                self.log("戻った人が1人いました")
            return text
        await self._edit(interaction, "コマンドの返事", content=await self._in_thread(job))

    # ---- /neplector key の画面 ----

    async def open_keys(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self._show(interaction, lambda user_id, shared, now: self.keys.open(user_id, shared))

    async def press(self, interaction: discord.Interaction, action: str, argument: str) -> None:
        """画面のボタン（key_desk.KeyButton）が押された。"""
        if action in key_desk.OPENS_MODAL:   # 入力欄は、最初の返事でしか開けない。キーの名前を読むので、流れの外で作る
            modal = await asyncio.to_thread(self.keys.modal, str(interaction.user.id), action, argument)
            await interaction.response.send_modal(modal)
            return
        await interaction.response.defer()   # 「受け取った」。あとで画面を書き換える
        await self._show(interaction, lambda user_id, shared, now: self.keys.press(user_id, action, argument, shared))

    async def submit(self, interaction: discord.Interaction, action: str, argument: str, label: str) -> None:
        """入力欄（key_desk.LabelModal）が送られた。"""
        await interaction.response.defer()
        await self._show(interaction, lambda user_id, shared, now: self.keys.submit(user_id, action, argument, label, shared, now))

    async def _show(self, interaction: discord.Interaction, make) -> None:
        """make(人, shared, 今) で次の画面を作り、書き換える。失敗の中身は相手に見せず、種類だけをログに残す。"""
        guild_id, user_id = interaction.guild_id, str(interaction.user.id)

        def job(private, shared) -> discord.ui.LayoutView:
            if str(guild_id) not in self.guild_ids:
                return key_desk.notice(WRONG_GUILD)   # キーの画面は新しい画面部品なので、知らせも同じ形で出す
            try:
                return make(user_id, shared, self.clock())
            except Exception as error:  # noqa: BLE001
                self.log(f"キーの画面の処理に失敗しました: {type(error).__name__}")
                return key_desk.notice(FAILED, key_desk.RED)
        await self._edit(interaction, "キーの画面", view=await self._in_thread(job))
