"""discord.py の Client（ADR 0046）。知らせのイベントは bot.Listener にそのまま渡す。スラッシュコマンドは CommandTree に置く（ADR 0047）。

discord.py を読み込むので、bot.py は、つなぐときにだけこのモジュールを読み込む（Listener のテストは、discord.py が無くても動く）。
受け口の名前は、discord.py のイベントの名前。渡す先は、Listener の同じ名前（on_ を除いたもの）のメソッド。
"""

from __future__ import annotations

from typing import Callable

import discord
from discord import app_commands

# ボイスの音声は使わない（出入りの記録だけ）。音声の部品が無いという注意を、起動のたびにログに出さない
discord.VoiceClient.warn_nacl = discord.VoiceClient.warn_dave = False


async def register_commands(client: "NeplectorClient", desk, guild_ids, log: Callable[[str], None]) -> None:
    """desk（command_desk.CommandDesk）のコマンドとボタンを discord.py に渡し、サーバーごとに、この bot のコマンドをまるごと登録する
    （ADR 0046 判断6）。全体（すべてのサーバー）には置かない。できなければ（権限が足りない）、付け方を表示する。"""
    guilds = [discord.Object(id=int(guild_id)) for guild_id in guild_ids]
    client.add_dynamic_items(*desk.dynamic_items)
    group = desk.group()
    client.tree.add_command(group, guilds=guilds)
    for guild in guilds:
        try:
            await client.tree.sync(guild=guild)
        except discord.Forbidden as error:
            log(f"コマンドを登録できませんでした（{error.status}）。bot に「applications.commands」の権限が要ります。サーバーの管理者が、次のアドレスを開いて、"
                f"このサーバーを選んで承認してください：https://discord.com/oauth2/authorize?client_id={client.application_id}&scope=applications.commands&guild_id={guild.id}")
            continue
        except discord.HTTPException as error:
            log(f"コマンドを登録できませんでした（{error.status}）: {error}")
            continue
        log(f"スラッシュコマンドを登録しました: /{group.name}")


class NeplectorClient(discord.Client):
    """desk：コマンドの係（command_desk.CommandDesk）。キーの画面のボタン・入力欄は、`interaction.client.desk` に渡す。"""

    def __init__(self, listener, intents: discord.Intents, desk=None, guild_ids=(), log: Callable[[str], None] = print) -> None:
        # 発言・メンバーは覚えない。つないだときに、メンバーを全員取り寄せない（ADR 0046 判断5）
        super().__init__(intents=intents, max_messages=None, member_cache_flags=discord.MemberCacheFlags.none(),
                         chunk_guilds_at_startup=False)
        self.tree = app_commands.CommandTree(self)
        self.listener, self.desk = listener, desk
        self._guild_ids, self._log = tuple(guild_ids), log

    async def setup_hook(self) -> None:
        """ログインのあと、ゲートウェイにつなぐ前に1回。コマンドの係があれば、コマンドを登録する。"""
        if self.desk is not None:
            await register_commands(self, self.desk, self._guild_ids, self._log)

    # ---- つなぐ・切れる・再開する ----

    async def on_connect(self) -> None:
        self.listener.connect()

    async def on_resumed(self) -> None:
        self.listener.resumed()

    async def on_disconnect(self) -> None:
        self.listener.disconnect()

    # ---- サーバー・チャンネル・スレッド ----

    async def on_guild_available(self, guild) -> None:
        self.listener.guild_available(guild)

    async def on_guild_join(self, guild) -> None:
        self.listener.guild_join(guild)

    async def on_guild_channel_create(self, channel) -> None:
        self.listener.guild_channel_create(channel)

    async def on_guild_channel_update(self, before, after) -> None:
        self.listener.guild_channel_update(before, after)

    async def on_guild_channel_delete(self, channel) -> None:
        self.listener.guild_channel_delete(channel)

    async def on_thread_create(self, thread) -> None:
        self.listener.thread_create(thread)

    async def on_thread_join(self, thread) -> None:
        self.listener.thread_join(thread)

    async def on_raw_thread_update(self, payload) -> None:
        self.listener.raw_thread_update(payload)

    async def on_raw_thread_delete(self, payload) -> None:
        self.listener.raw_thread_delete(payload)

    # ---- 発言・リアクション・投票 ----

    async def on_message(self, message) -> None:
        self.listener.message(message)

    async def on_raw_message_edit(self, payload) -> None:
        self.listener.raw_message_edit(payload)

    async def on_raw_message_delete(self, payload) -> None:
        self.listener.raw_message_delete(payload)

    async def on_raw_bulk_message_delete(self, payload) -> None:
        self.listener.raw_bulk_message_delete(payload)

    async def on_raw_reaction_add(self, payload) -> None:
        self.listener.raw_reaction_add(payload)

    async def on_raw_reaction_remove(self, payload) -> None:
        self.listener.raw_reaction_remove(payload)

    async def on_raw_reaction_clear_emoji(self, payload) -> None:
        self.listener.raw_reaction_clear_emoji(payload)

    async def on_raw_reaction_clear(self, payload) -> None:
        self.listener.raw_reaction_clear(payload)

    async def on_raw_poll_vote_add(self, payload) -> None:
        self.listener.raw_poll_vote_add(payload)

    async def on_raw_poll_vote_remove(self, payload) -> None:
        self.listener.raw_poll_vote_remove(payload)

    # ---- ボイス・イベント ----

    async def on_voice_state_update(self, member, before, after) -> None:
        self.listener.voice_state_update(member, before, after)

    async def on_scheduled_event_create(self, event) -> None:
        self.listener.scheduled_event_create(event)

    async def on_scheduled_event_update(self, before, after) -> None:
        self.listener.scheduled_event_update(before, after)

    async def on_scheduled_event_delete(self, event) -> None:
        self.listener.scheduled_event_delete(event)
