"""Discord の bot：ゲートウェイ（常につなぎっぱなしの接続）につなぎ、知らせとスラッシュコマンドを受け取る（ADR 0046）。

つなぐ・つなぎ直す・途中から再開する（RESUME）のは discord.py に任せる。discord.py は、つなぐときに読み込む（bot_client.py）。
discord.py のイベントは、`Listener` が変換係（discord_shapes.py）で今の `(種類, 中身)` の形にして、`on_dispatch` に渡す。
`Listener` は discord を import しないので、架空の部品でテストできる。

discord.py には、使わないものを覚えさせない（ADR 0046 判断5）：発言・メンバーは覚えない。サーバー・ロール・チャンネル・スレッドの様子は覚える。
スラッシュコマンドは、discord.py の CommandTree に置き（command_desk.py。ADR 0047）、つなぐ前にサーバーごとにまるごと登録する（ADR 0046 判断6）。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator

from . import discord_shapes as shapes
from .discord_requests import DiscordRequests, NotConnected

# つなぎ直しても直らない終了コード：token が違う、許可されていない、など
FATAL_CLOSE_CODES = {4004: "bot の token が正しくありません", 4010: "シャードの指定が正しくありません", 4011: "シャードが多すぎます",
                     4012: "ゲートウェイの版が正しくありません", 4013: "intents の指定が正しくありません", 4014: "許可されていない intents です"}


# on_dispatch に渡す、Discord の知らせではない種類
DISCONNECTED = "NEPLECTOR_DISCONNECTED"   # つながっていた接続が切れた
RESUMED = "NEPLECTOR_RESUMED"             # 切れた接続を、途中から再開できた（切れていたあいだの知らせも届く。ADR 0046 判断4）


class FatalGateway(Exception):
    """つなぎ直しても直らない失敗（token が違うなど）。"""


class Listener:
    """discord.py のイベントを、今の `(種類, 中身)` にして on_dispatch に渡す（コマンドは渡さない。command_desk が受ける）。
    メソッドの名前は discord.py のイベントの名前（on_ を除いたもの。bot_client.NeplectorClient が呼ぶ）。
    discord.py の処理の流れの中で呼ばれるので、すぐ返す。"""

    def __init__(self, on_dispatch: Callable[[str, dict], None], log: Callable[[str], None] = print) -> None:
        self._dispatch, self._log = on_dispatch, log
        self.connected = False

    def _emit(self, kind: str, make: Callable[[], dict]) -> None:
        try:
            data = make()
        except Exception as error:  # noqa: BLE001（1つの知らせの失敗で、つなぎを止めない）
            self._log(f"知らせ {kind} を読めませんでした: {type(error).__name__}: {error}")
            return
        self._dispatch(kind, data)

    # ---- つなぐ・切れる・再開する ----

    def connect(self) -> None:
        """新しくつないだ（READY）。続けてサーバーごとに guild_available が来る。"""
        self.connected = True
        self._log("Discord につながりました")

    def resumed(self) -> None:
        self._log("Discord との接続を、途中から再開しました")
        if not self.connected:
            self.connected = True
            self._dispatch(RESUMED, {})

    def disconnect(self) -> None:
        if self.connected:
            self.connected = False
            self._log("Discord との接続が切れました。discord.py がつなぎ直します")
            self._dispatch(DISCONNECTED, {})

    # ---- 知らせ ----

    def guild_available(self, guild) -> None:
        self._emit("GUILD_CREATE", lambda: shapes.guild_create(guild))

    guild_join = guild_available

    def message(self, message) -> None:
        self._emit("MESSAGE_CREATE", lambda: shapes.message(message))

    def raw_message_edit(self, payload) -> None:
        self._emit("MESSAGE_UPDATE", lambda: shapes.message(payload.message))

    def raw_message_delete(self, payload) -> None:
        self._emit("MESSAGE_DELETE", lambda: shapes.message_delete(payload))

    def raw_bulk_message_delete(self, payload) -> None:
        self._emit("MESSAGE_DELETE_BULK", lambda: shapes.bulk_delete(payload))

    def thread_create(self, thread) -> None:
        """スレッドが作られた。discord.py は作られたばかりのスレッドでは thread_create だけを出し、thread_join を出さない。
        台帳は「まだ無いスレッドのときだけ」足すので、thread_join と両方来ても二重にならない。"""
        self._emit("THREAD_CREATE", lambda: shapes.thread(thread))

    def thread_join(self, thread) -> None:
        """discord.py が、まだ覚えていないスレッドを知った（つないだときの一覧で来た・アーカイブから戻った）。"""
        self._emit("THREAD_CREATE", lambda: shapes.thread(thread))

    def raw_thread_update(self, payload) -> None:
        """変わったあとのスレッドの部品は、このイベントの時点ではまだ無い。discord.py が公開の項目（.data）で渡す、届いたままの中身を使う。"""
        self._emit("THREAD_UPDATE", lambda: dict(payload.data))

    def raw_thread_delete(self, payload) -> None:
        self._emit("THREAD_DELETE", lambda: shapes.thread_delete(payload))

    def guild_channel_create(self, channel) -> None:
        self._emit("CHANNEL_CREATE", lambda: shapes.channel(channel))

    def guild_channel_update(self, before, after) -> None:
        self._emit("CHANNEL_UPDATE", lambda: shapes.channel(after))

    def guild_channel_delete(self, channel) -> None:
        self._emit("CHANNEL_DELETE", lambda: shapes.channel_delete(channel))

    def raw_poll_vote_add(self, payload) -> None:
        self._emit("MESSAGE_POLL_VOTE_ADD", lambda: shapes.poll_vote(payload))

    def raw_poll_vote_remove(self, payload) -> None:
        self._emit("MESSAGE_POLL_VOTE_REMOVE", lambda: shapes.poll_vote(payload))

    def voice_state_update(self, member, before, after) -> None:
        self._emit("VOICE_STATE_UPDATE", lambda: shapes.voice_state(member, after))

    def raw_reaction_add(self, payload) -> None:
        self._emit("MESSAGE_REACTION_ADD", lambda: shapes.reaction(payload))

    def raw_reaction_remove(self, payload) -> None:
        self._emit("MESSAGE_REACTION_REMOVE", lambda: shapes.reaction(payload))

    def raw_reaction_clear_emoji(self, payload) -> None:
        self._emit("MESSAGE_REACTION_REMOVE_EMOJI", lambda: shapes.reaction_clear_emoji(payload))

    def raw_reaction_clear(self, payload) -> None:
        self._emit("MESSAGE_REACTION_REMOVE_ALL", lambda: shapes.reaction_clear(payload))

    def scheduled_event_create(self, event) -> None:
        self._emit("GUILD_SCHEDULED_EVENT_CREATE", lambda: shapes.scheduled_event(event))

    def scheduled_event_update(self, before, after) -> None:
        self._emit("GUILD_SCHEDULED_EVENT_UPDATE", lambda: shapes.scheduled_event(after))

    def scheduled_event_delete(self, event) -> None:
        self._emit("GUILD_SCHEDULED_EVENT_DELETE", lambda: shapes.scheduled_event(event))


def make_client(listener: Listener, intents: tuple[str, ...], desk=None, guild_ids=(), log: Callable[[str], None] = print):
    """discord.py の Client（bot_client.NeplectorClient）を作る。desk（command_desk.CommandDesk）があれば、つなぐ前にコマンドを登録する。"""
    import discord

    from .bot_client import NeplectorClient

    try:
        flags = discord.Intents(**{name: True for name in intents})   # 指定しなかったものは受け取らない
    except TypeError as error:
        raise FatalGateway(f"知らない intents の名前です: {error}") from error
    return NeplectorClient(listener, flags, desk, guild_ids, log)


class _ToLog(logging.Handler):
    """discord.py の注意・失敗のログを、serve のログに書く（つなぎ直しの理由などが分かるように）。"""

    def __init__(self, log: Callable[[str], None]) -> None:
        super().__init__(logging.WARNING)
        self._write = log

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._write(f"discord.py: {record.getMessage()}")
        except Exception:  # noqa: BLE001
            pass


READY_SECONDS = 60   # 頼みごと（discord_requests）が、つながるのを待つ長さ


class Gateway:
    """Discord のゲートウェイにつなぎ、知らせを on_dispatch(種類, 中身) に渡す（別のスレッドで呼ばれる）。コマンドは desk が受ける。
    intents：受け取る知らせの種類（discord.Intents の名前の並び。design/serve.md の2）。つなぎ直しは discord.py がやる。直らない失敗で FatalGateway。
    頼みごと（discord_requests.DiscordRequests）は、ready() で、つながっている discord.py とその処理の流れを受け取る。"""

    def __init__(self, token: str, log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep, intents: tuple[str, ...] = (),
                 on_dispatch: Callable[[str, dict], None] | None = None, client_factory=None, desk=None, command_guild_ids=()) -> None:
        self._token, self._intents, self._log, self._sleep = token, intents, log, sleep
        self.listener = Listener(on_dispatch or (lambda kind, data: None), log)
        self._desk, self._command_guild_ids = desk, tuple(command_guild_ids)
        self._client_factory = client_factory or (
            lambda listener, intents: make_client(listener, intents, self._desk, self._command_guild_ids, self._log))
        self._current: tuple[object, asyncio.AbstractEventLoop] | None = None   # 今の discord.py の Client と、その処理の流れ
        self._fatal: str | None = None
        self._stopping = False

    def ready(self, timeout: float = READY_SECONDS) -> tuple[object, asyncio.AbstractEventLoop]:
        """つながって、サーバーの様子を受け取り終えた discord.py の Client と、その処理の流れ。待ちきれなければ NotConnected。
        discord.py の処理の流れの中からは呼ばない（待っているあいだ、流れが止まる）。"""
        deadline = time.monotonic() + timeout
        while True:
            if self._fatal is not None:
                raise NotConnected(self._fatal)
            current = self._current
            if current is not None and current[0].is_ready() and not current[0].is_closed():
                return current
            if time.monotonic() >= deadline:
                raise NotConnected(f"Discord につながっていません（{timeout:.0f}秒待ちました）")
            time.sleep(0.2)

    def stop(self) -> None:
        """つなぎを閉じ、run_forever を終える（1回で終わるコマンドの後片付け）。"""
        self._stopping = True
        self.listener.connected = False   # 自分で閉じるので「切れた・つなぎ直す」とは言わない
        current = self._current
        if current is not None:
            try:
                asyncio.run_coroutine_threadsafe(current[0].close(), current[1]).result(15)
            except Exception:  # noqa: BLE001（もう閉じている、など）
                pass

    def run_forever(self, on_dispatch: Callable[[str, dict], None] | None = None) -> None:
        """on_dispatch：ここで知らせの渡し先を決めてもよい（serve は、知らせのスレッドができてから渡す）。"""
        import discord

        if on_dispatch is not None:
            self.listener._dispatch = on_dispatch
        try:
            self._run_forever(discord)
        except FatalGateway as error:
            self._fatal = str(error)
            raise

    def _run_forever(self, discord) -> None:
        handler = _ToLog(self._log)
        logging.getLogger("discord").addHandler(handler)
        delay = 1.0
        try:
            while True:
                try:
                    asyncio.run(self._run())
                    if self._stopping:
                        return
                    reason = "discord.py が止まりました"
                except FatalGateway:
                    raise
                except discord.LoginFailure as error:
                    raise FatalGateway(FATAL_CLOSE_CODES[4004]) from error
                except discord.PrivilegedIntentsRequired as error:
                    raise FatalGateway(f"{FATAL_CLOSE_CODES[4014]}（Developer Portal で MESSAGE_CONTENT などを許可してください）") from error
                except discord.ConnectionClosed as error:
                    if error.code in FATAL_CLOSE_CODES:
                        raise FatalGateway(f"{FATAL_CLOSE_CODES[error.code]}（終了コード {error.code}）") from error
                    reason = f"{type(error).__name__}: {error}"
                except Exception as error:  # noqa: BLE001（それ以外は何でも、つなぎ直す）
                    if self._stopping:
                        return
                    reason = f"{type(error).__name__}: {error}"
                was_connected = self.listener.connected
                self.listener.disconnect()
                if was_connected:   # 一度つながってから止まったなら、待ち時間は最初から
                    delay = 1.0
                self._log(f"つなぎ直します（{delay:.0f}秒後）: {reason}")
                self._sleep(delay)
                delay = min(delay * 2, 60.0)
        finally:
            logging.getLogger("discord").removeHandler(handler)

    async def _run(self) -> None:
        client = self._client_factory(self.listener, self._intents)
        self._current = (client, asyncio.get_running_loop())
        try:
            async with client:
                await client.start(self._token, reconnect=True)
        finally:
            self._current = None


@contextmanager
def connected(token: str, intents: tuple[str, ...], log: Callable[[str], None] = print) -> Iterator[DiscordRequests]:
    """1回で終わるコマンド（cycle・members・backup・restore）のために、そのあいだだけゲートウェイにつなぐ。
    知らせは受けても何もしない（記録するのは serve だけ）。コマンドには答えない。"""
    gateway = Gateway(token, log=log, intents=intents)

    def run() -> None:
        try:
            gateway.run_forever()
        except FatalGateway:
            pass   # ready() が NotConnected で伝える

    thread = threading.Thread(target=run, daemon=True, name="gateway")
    thread.start()
    try:
        yield DiscordRequests(gateway)
    finally:
        gateway.stop()
        thread.join(20)
