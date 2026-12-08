"""Discord への頼みごと（REST）：発言の取り込み・名簿・投稿など（ADR 0046 の手順4）。

discord.py の公開の使い方で、ゲートウェイにつないだ discord.py に頼む。discord.py が覚えているサーバーの様子（ロール・チャンネル・スレッド）で
スレッドのタグやロールへのメンションが埋まるので、ゲートウェイにつないでいない discord.py には頼まない（ADR 0046 判断3）。

- 関数の名前・引数・返す形は、今までのもの（Discord から届いたままの辞書。変換は discord_shapes）。呼ぶ側は同期の関数として使う
- 頼みは、discord.py の処理の流れ（別のスレッドのイベントループ）に渡し、時間を区切って待つ。切れたら頼みを取り消して TimeoutError
  （相手が黙って serve の仕事が止まったことがある。2026-11-08）
- 長い一覧（発言の履歴など）は、100件ずつ受け取りながら返す。途中でやめれば、残りは取りに行かない
- Discord の失敗は DiscordError(状態, {"code": …, "message": …}) に包み直す。つながっていないときは NotConnected（状態 0）
- 速さの調整・失敗したときのやり直しは discord.py がやる

`connection` は、ゲートウェイ（bot.Gateway）か、それと同じ `ready()` を持つもの。discord は、頼むときに読み込む。
"""

from __future__ import annotations

import asyncio
import io
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator

from . import discord_shapes as shapes
from .models import emoji_key

MAX_MESSAGE_CHARS = 2000  # Discord の1メッセージの上限
_TIMEOUT_SECONDS = 30          # 頼み1回（一覧なら100件分）を待つ長さ
_FILE_TIMEOUT_SECONDS = 120    # ファイルの送受信（バックアップなど）
_BATCH = 100                   # 長い一覧を、1回に受け取る数


class DiscordError(Exception):
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self.body = body
        super().__init__(f"Discord API error {status}: {body}")


class NotConnected(DiscordError):
    """ゲートウェイにつながっていない（つながるのを待ちきれなかった・直らない失敗で止まった）。"""

    def __init__(self, reason: str) -> None:
        super().__init__(0, {"code": 0, "message": reason})


async def _translated(awaitable: Awaitable):
    import discord

    try:
        return await awaitable
    except discord.HTTPException as error:
        raise DiscordError(error.status, {"code": error.code, "message": error.text}) from None


class DiscordRequests:
    """ほかのスレッド（仕事・知らせの記録・1回で終わるコマンド）から、Discord に頼む窓口。同期の関数として呼べる。
    discord.py の Client（bot_client.NeplectorClient）そのものではなく、それに頼みを渡して答えを待つ係。"""

    def __init__(self, connection, timeout: float = _TIMEOUT_SECONDS, file_timeout: float = _FILE_TIMEOUT_SECONDS) -> None:
        self._connection = connection
        self._timeout, self._file_timeout = timeout, file_timeout
        self._memo: tuple[str, Any] | None = None   # 最後に取った発言（リアクションした人・投票した人を続けて聞くため）。処理の流れの中でだけ触る

    # ---- 下ごしらえ ----

    def _run(self, make: Callable[[Any], Awaitable], timeout: float | None = None):
        """make(discord.py の Client) が返すものを、処理の流れの中で待って返す。"""
        client, loop = self._connection.ready()
        future = asyncio.run_coroutine_threadsafe(_translated(make(client)), loop)
        try:
            return future.result(timeout or self._timeout)
        except TimeoutError:
            future.cancel()
            raise

    def _iterate(self, make: Callable[[Any], Awaitable[AsyncIterator | None]], shape: Callable[[Any], dict]) -> Iterator[dict]:
        """make(Client) が返す discord.py の一覧（非同期の反復）を、_BATCH 件ずつ受け取りながら、shape した辞書で返す。"""
        state: dict[str, Any] = {}

        async def start(client) -> None:
            source = await make(client)
            state["it"] = source.__aiter__() if source is not None else None

        async def pull(client) -> tuple[list[dict], bool]:
            batch: list[dict] = []
            if state["it"] is None:
                return batch, True
            while len(batch) < _BATCH:
                try:
                    item = await state["it"].__anext__()
                except StopAsyncIteration:
                    return batch, True
                batch.append(shape(item))
            return batch, False

        async def close(client) -> None:
            closer = getattr(state.get("it"), "aclose", None)
            if closer is not None:
                await closer()

        self._run(start)
        done = False
        try:
            while not done:
                batch, done = self._run(pull)
                yield from batch
        finally:
            if not done:   # 途中でやめた：残りは取りに行かない
                try:
                    self._run(close)
                except Exception:  # noqa: BLE001（片づけの失敗は、呼ぶ側に関係ない）
                    pass

    @staticmethod
    async def _channel(client, channel_id: str):
        """覚えているチャンネル・スレッド。無ければ（アーカイブ済みのスレッドなど）Discord に聞く。"""
        return client.get_channel(int(channel_id)) or await client.fetch_channel(int(channel_id))

    @staticmethod
    def _guild(client, guild_id: str):
        guild = client.get_guild(int(guild_id))
        if guild is None:
            raise DiscordError(404, {"code": 10004, "message": "Unknown Guild（bot が入っていない・まだ届いていない）"})
        return guild

    async def _message(self, client, channel_id: str, message_id: str):
        if self._memo is None or self._memo[0] != f"{channel_id}/{message_id}":
            channel = await self._channel(client, channel_id)
            self._memo = (f"{channel_id}/{message_id}", await channel.fetch_message(int(message_id)))
        return self._memo[1]

    # ---- チャンネル・スレッド・発言 ----

    def get_channel(self, channel_id: str) -> dict:
        """チャンネルの情報（名前など）。スレッドなら、スレッドの形で返す。"""
        import discord

        async def get(client):
            channel = await self._channel(client, channel_id)
            return shapes.thread(channel) if isinstance(channel, discord.Thread) else shapes.channel(channel)
        return self._run(get)

    def get_forum_tags(self, forum_id: str) -> dict[str, str]:
        async def get(client):
            channel = await self._channel(client, forum_id)
            return {str(tag.id): tag.name for tag in getattr(channel, "available_tags", None) or []}
        return self._run(get)

    def list_active_threads(self, guild_id: str) -> list[dict]:
        async def get(client):
            return [shapes.thread(thread) for thread in await self._guild(client, guild_id).active_threads()]
        return self._run(get)

    def list_archived_threads(self, forum_id: str) -> Iterator[dict]:
        async def source(client):
            return (await self._channel(client, forum_id)).archived_threads(limit=None)
        return self._iterate(source, shapes.thread)

    def iter_messages(self, channel_id: str) -> Iterator[dict]:
        """新しい順。"""
        async def source(client):
            return (await self._channel(client, channel_id)).history(limit=None)
        return self._iterate(source, shapes.message)

    def iter_reactors(self, channel_id: str, message_id: str, emoji: str, burst: bool = False) -> Iterator[dict]:
        """burst：スーパーリアクションの人を返す。指定しないと、Discord は普通のリアクションの人だけを返す。emoji は models.emoji_key の形。"""
        import discord

        async def source(client):
            message = await self._message(client, channel_id, message_id)
            reaction = next((r for r in message.reactions if emoji_key(shapes.emoji(r.emoji)) == emoji), None)
            if reaction is None:
                return None
            return reaction.users(type=discord.ReactionType.burst) if burst else reaction.users()
        return self._iterate(source, shapes.user)

    def iter_poll_voters(self, channel_id: str, message_id: str, answer_id: int) -> Iterator[dict]:
        """投票の1つの選択肢に入れた人。"""
        async def source(client):
            message = await self._message(client, channel_id, message_id)
            answer = message.poll.get_answer(int(answer_id)) if message.poll is not None else None
            return answer.voters(limit=None) if answer is not None else None
        return self._iterate(source, shapes.user)

    # ---- 投稿 ----

    def _send(self, channel_id: str, content: str, file: tuple[str, bytes] | None, silent: bool) -> dict:
        import discord

        async def send(client):
            target = client.get_partial_messageable(int(channel_id))
            attached = discord.File(io.BytesIO(file[1]), filename=file[0]) if file is not None else None
            options = {"file": attached} if attached is not None else {}
            sent = await target.send(content, silent=silent, allowed_mentions=discord.AllowedMentions.none(), **options)
            return {"id": str(sent.id)}
        return self._run(send, self._file_timeout if file is not None else None)

    def post_message(self, channel_id: str, content: str, image: tuple[str, bytes] | None = None, silent: bool = True) -> dict:
        """チャンネルに、メッセージを1件投稿する。メンションは、通知（ping）が飛ばない設定で送る。

        silent：サイレントメッセージにする（通知音を鳴らさない）。image：(ファイル名, PNG の中身) を添付する。返すのは投稿の ID だけ。
        """
        if not content.strip():
            raise ValueError("投稿する内容が空です")
        if len(content) > MAX_MESSAGE_CHARS:
            raise ValueError(f"投稿が長すぎます（{len(content)}文字。上限は {MAX_MESSAGE_CHARS}文字）")
        return self._send(channel_id, content, image, silent)

    def post_file(self, channel_id: str, content: str, file: tuple[str, bytes]) -> dict:
        """チャンネルに、ファイルを1つ添付したメッセージを、通知音なしで投稿する（バックアップ用）。"""
        return self._send(channel_id, content, file, True)

    def read_attachment(self, channel_id: str, message_id: str, attachment_id: str) -> bytes:
        """発言の添付ファイルの中身（バックアップの取り出し・画像を読む前。ADR 0021・0063 判断4）。discord.py が、ファイルの置き場（CDN）から取る。
        発言を Discord から取り直すので、置き場の URL は新しい（期限が切れていない）。転送された発言の中の添付も探す（ADR 0040）。"""
        async def read(client):
            message = await self._message(client, channel_id, message_id)
            candidates = [*message.attachments, *(item for snapshot in message.message_snapshots for item in snapshot.attachments)]
            attachment = next((item for item in candidates if item.id == int(attachment_id)), None)
            if attachment is None:
                raise DiscordError(404, {"code": 0, "message": "その発言に、この添付ファイルはありません"})
            return await attachment.read()
        return self._run(read, self._file_timeout)

    def delete_message(self, channel_id: str, message_id: str) -> None:
        """メッセージを消す（bot 自身のものは、特別な権限なしで消せる）。"""
        async def delete(client):
            await client.get_partial_messageable(int(channel_id)).get_partial_message(int(message_id)).delete()
        self._run(delete)

    def get_own_user_id(self) -> str:
        """この bot のユーザー ID。"""
        async def get(client):
            return str(client.user.id)
        return self._run(get)

    def open_dm(self, user_id: str) -> str:
        """その人との DM（ダイレクトメッセージ）のチャンネル ID。"""
        async def get(client):
            person = client.get_user(int(user_id)) or await client.fetch_user(int(user_id))
            return str((await person.create_dm()).id)
        return self._run(get)

    # ---- サーバー・名簿・イベント ----

    def get_guild(self, guild_id: str) -> dict:
        async def get(client):
            return shapes.guild(self._guild(client, guild_id))
        return self._run(get)

    def list_guild_members(self, guild_id: str) -> list[dict]:
        """サーバーのメンバー全員。intents に Server Members が要る（Developer Portal の許可も。ADR 0046 判断5）。"""
        async def get(client):
            return [shapes.member(member) async for member in self._guild(client, guild_id).fetch_members(limit=None)]
        return self._run(get)

    def list_guild_channels(self, guild_id: str) -> list[dict]:
        """サーバーのチャンネルの一覧（スレッドは入らない）。discord.py が覚えている一覧を使う（作成・変更・削除の知らせで、いつも今の形）。
        Discord に聞く `fetch_channels` は、discord.py の知らない種類のチャンネル（2026-11 に種類 20）が1つあると、一覧ごと失敗する。
        覚えている一覧では、知らない種類は飛ばされる（アプリが読む種類は、どれも discord.py が知っている）。"""
        async def get(client):
            return [shapes.channel(channel) for channel in self._guild(client, guild_id).channels]
        return self._run(get)

    def list_emojis(self, guild_id: str) -> list[dict]:
        """サーバーのカスタム絵文字の一覧。"""
        async def get(client):
            return [shapes.guild_emoji(emoji) for emoji in await self._guild(client, guild_id).fetch_emojis()]
        return self._run(get)

    def list_roles(self, guild_id: str) -> list[dict]:
        """サーバーのロールの一覧。"""
        async def get(client):
            return [shapes.role(role) for role in await self._guild(client, guild_id).fetch_roles()]
        return self._run(get)

    def list_scheduled_events(self, guild_id: str) -> list[dict]:
        """サーバーの Discord のイベント（予定・開催中。終わったものは、しばらくすると返ってこなくなる）。"""
        async def get(client):
            return [shapes.scheduled_event(event) for event in await self._guild(client, guild_id).fetch_scheduled_events()]
        return self._run(get)

    def list_event_users(self, guild_id: str, event_id: str) -> list[dict]:
        """イベントに「興味あり」を押した人（{"user": …} の並び）。"""
        async def get(client):
            guild = self._guild(client, guild_id)
            event = guild.get_scheduled_event(int(event_id)) or await guild.fetch_scheduled_event(int(event_id))
            return [{"user": shapes.user(person)} async for person in event.users(limit=None)]
        return self._run(get)
