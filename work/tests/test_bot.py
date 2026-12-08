"""bot.py：discord.py のイベントを今の (種類, 中身) にして渡すこと・つなぎ直し・コマンドの登録（ADR 0046）。

Listener のテストは discord を import しない（架空の部品）。Gateway と make_client のテストは discord.py の例外・部品を使うので、
discord.py が入っている環境でだけ動く（requirements.txt）。
"""

import asyncio
import importlib.util
import inspect
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS

from neplector.bot import DISCONNECTED, RESUMED, FatalGateway, Gateway, Listener, make_client

HAS_DISCORD = importlib.util.find_spec("discord") is not None
AT = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)


def enum(value):
    return NS(value=value)


def listener():
    dispatched, logs = [], []
    made = Listener(lambda kind, data: dispatched.append((kind, data)), logs.append)
    return made, dispatched, logs


class ConnectionTests(unittest.TestCase):
    def test_a_lost_connection_is_passed_on_once(self) -> None:      # ADR 0020：知らせを受けられなくなったことを伝える
        made, dispatched, *_ = listener()
        made.disconnect()                                            # つながる前に切れたら、伝えない（受け始めていない）
        made.connect()
        made.disconnect()
        made.disconnect()                                            # discord.py は、つなぎ直しに失敗するたびに知らせる
        self.assertEqual(dispatched, [(DISCONNECTED, {})])

    def test_resume_after_a_drop_is_passed_on(self) -> None:         # ADR 0046 判断4
        made, dispatched, *_ = listener()
        made.connect()
        made.resumed()                                               # 切れていなければ、何も渡さない
        made.disconnect()
        made.resumed()
        self.assertEqual(dispatched, [(DISCONNECTED, {}), (RESUMED, {})])
        self.assertTrue(made.connected)


class EventTests(unittest.TestCase):
    def test_kinds_and_shapes(self) -> None:
        made, dispatched, *_ = listener()
        guild = NS(id=100)
        made.raw_message_delete(NS(message_id=900, guild_id=100))
        made.raw_thread_update(NS(data={"id": "400", "guild_id": "100", "name": "新しい題名"}))
        made.guild_channel_update(NS(), NS(id=300, guild=guild, type=enum(0), name="after", position=1, category_id=None, overwrites={}))
        made.voice_state_update(NS(id=111, guild=guild, bot=False), NS(channel=None), NS(channel=NS(id=500)))
        event = NS(id=1001, guild_id=100, channel_id=None, creator_id=None, name="後", location="駅", start_time=AT, end_time=None,
                   status=enum(2))
        made.scheduled_event_update(NS(), event)
        self.assertEqual([kind for kind, _ in dispatched],
                         ["MESSAGE_DELETE", "THREAD_UPDATE", "CHANNEL_UPDATE", "VOICE_STATE_UPDATE", "GUILD_SCHEDULED_EVENT_UPDATE"])
        self.assertEqual(dispatched[1][1], {"id": "400", "guild_id": "100", "name": "新しい題名"})   # 届いたままの中身
        self.assertEqual(dispatched[2][1]["name"], "after")                                        # 変わったあと
        self.assertEqual(dispatched[3][1]["channel_id"], "500")
        self.assertEqual(dispatched[4][1]["status"], 2)

    def test_a_new_thread_is_recorded_from_thread_create_too(self) -> None:
        """discord.py は作られたばかりのスレッドでは thread_create だけを出し、thread_join を出さない。どちらも THREAD_CREATE にする。"""
        made, dispatched, *_ = listener()
        thread = NS(id=400, guild=NS(id=100), parent_id=300, name="新しいスレッド", owner_id=111, type=enum(11), last_message_id=None,
                    applied_tags=[], archived=False, locked=False, created_at=AT)
        made.thread_create(thread)
        made.thread_join(thread)
        self.assertEqual([kind for kind, _ in dispatched], ["THREAD_CREATE", "THREAD_CREATE"])
        self.assertEqual(dispatched[0][1]["id"], "400")
        self.assertEqual(dispatched[0][1]["parent_id"], "300")

    def test_joining_a_server_is_the_same_as_connecting(self) -> None:
        made, dispatched, *_ = listener()
        guild = NS(id=100, channels=[], scheduled_events=[], threads=[])
        made.guild_available(guild)
        made.guild_join(guild)
        self.assertEqual([kind for kind, _ in dispatched], ["GUILD_CREATE", "GUILD_CREATE"])

    def test_an_unreadable_event_is_logged_and_skipped(self) -> None:
        made, dispatched, logs = listener()
        made.raw_message_delete(NS(guild_id=100))                     # message_id が無い
        made.raw_reaction_clear(NS(message_id=900, guild_id=100))
        self.assertEqual([kind for kind, _ in dispatched], ["MESSAGE_REACTION_REMOVE_ALL"])
        self.assertIn("MESSAGE_DELETE", logs[0])


class FakeClient:
    """スクリプトどおりに動く discord.py の Client の代わり。script の1つが、start の1回分。"""

    def __init__(self, listener, step) -> None:
        self.listener, self.step = listener, step

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def start(self, token, reconnect=True):
        await asyncio.sleep(0)
        self.step(self.listener)


def factory(steps):
    steps = list(steps)
    return lambda listener, intents: FakeClient(listener, steps.pop(0))


def fail(error):
    def step(listener):
        raise error
    return step


def connect_then(error):
    def step(listener):
        listener.connect()
        raise error
    return step


@unittest.skipUnless(HAS_DISCORD, "discord.py が入っていない")
class GatewayTests(unittest.TestCase):
    def run_gateway(self, steps):
        sleeps, dispatched = [], []
        gateway = Gateway("TOKEN", log=lambda m: None, sleep=sleeps.append,
                          on_dispatch=lambda kind, data: dispatched.append(kind), client_factory=factory(steps))
        with self.assertRaises(FatalGateway) as caught:
            gateway.run_forever()
        return sleeps, dispatched, str(caught.exception)

    def test_backs_off_and_stops_on_a_wrong_token(self) -> None:
        import discord

        sleeps, dispatched, reason = self.run_gateway([fail(OSError("ネットワークなし")), fail(OSError("ネットワークなし")),
                                                       fail(discord.LoginFailure("bad"))])
        self.assertEqual(sleeps, [1.0, 2.0])
        self.assertIn("token", reason)
        self.assertEqual(dispatched, [])

    def test_the_wait_starts_over_after_a_connection_that_worked(self) -> None:
        import discord

        sleeps, dispatched, _ = self.run_gateway([fail(OSError("x")), fail(OSError("x")), connect_then(OSError("切れた")),
                                                  fail(OSError("x")), fail(discord.LoginFailure("bad"))])
        self.assertEqual(sleeps, [1.0, 2.0, 1.0, 2.0])
        self.assertEqual(dispatched, [DISCONNECTED])

    def test_fatal_close_codes_and_missing_intents_stop(self) -> None:
        import discord

        closed = discord.ConnectionClosed(NS(close_code=4013), shard_id=None)
        self.assertIn("intents", self.run_gateway([fail(closed)])[2])
        self.assertIn("Developer Portal", self.run_gateway([fail(discord.PrivilegedIntentsRequired(None))])[2])

    def test_other_close_codes_reconnect(self) -> None:
        import discord

        closed = discord.ConnectionClosed(NS(close_code=4000), shard_id=None)
        sleeps, _, _ = self.run_gateway([fail(closed), fail(discord.LoginFailure("bad"))])
        self.assertEqual(sleeps, [1.0])


class StayingClient:
    """つながったまま、close されるまで動き続ける Client の代わり。"""

    def __init__(self, listener, intents):
        self.listener, self.closed, self.ready_now = listener, None, False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def is_ready(self):
        return self.ready_now

    def is_closed(self):
        return self.closed is not None and self.closed.is_set()

    async def start(self, token, reconnect=True):
        self.closed = asyncio.Event()
        self.ready_now = True
        await self.closed.wait()

    async def close(self):
        self.closed.set()


@unittest.skipUnless(HAS_DISCORD, "discord.py が入っていない")
class ReadyTests(unittest.TestCase):
    def test_ready_waits_for_the_connection_and_stop_ends_it(self) -> None:
        import threading

        from neplector.discord_requests import NotConnected

        gateway = Gateway("TOKEN", log=lambda m: None, client_factory=StayingClient)
        with self.assertRaises(NotConnected):
            gateway.ready(timeout=0.3)                                 # まだ動いていない
        thread = threading.Thread(target=gateway.run_forever, daemon=True)
        thread.start()
        client, loop = gateway.ready(timeout=5)
        self.assertTrue(client.is_ready())
        gateway.stop()
        thread.join(5)
        self.assertFalse(thread.is_alive())                            # つなぎ直さずに終わる
        with self.assertRaises(NotConnected):
            gateway.ready(timeout=0.3)

    def test_a_fatal_failure_is_told_by_ready(self) -> None:
        import discord

        from neplector.discord_requests import NotConnected

        gateway = Gateway("TOKEN", log=lambda m: None, sleep=lambda s: None,
                          client_factory=factory([fail(discord.LoginFailure("bad"))]))
        with self.assertRaises(FatalGateway):
            gateway.run_forever()
        with self.assertRaises(NotConnected) as caught:
            gateway.ready(timeout=5)
        self.assertIn("token", str(caught.exception))


class ConnectedTests(unittest.TestCase):
    def test_one_off_commands_connect_and_close(self) -> None:
        from unittest import mock

        from neplector import bot

        made = []

        class OneOff:
            def __init__(self, token, log=print, intents=()):
                self.stopped = threading_event()
                made.append(self)

            def run_forever(self):
                self.stopped.wait(5)

            def stop(self):
                self.stopped.set()

            def ready(self, timeout=60):
                return "client", "loop"

        with mock.patch.object(bot, "Gateway", OneOff):
            with bot.connected("TOKEN", 1, log=lambda m: None) as client:
                self.assertEqual(client._connection, made[0])
        self.assertTrue(made[0].stopped.is_set())


def threading_event():
    import threading

    return threading.Event()


@unittest.skipUnless(HAS_DISCORD, "discord.py が入っていない")
class MakeClientTests(unittest.TestCase):
    def test_intents_and_events(self) -> None:
        made, *_ = listener()
        from neplector.serve import INTENTS

        client = make_client(made, INTENTS)                          # design/serve.md の2
        self.assertEqual(client.intents.value, 16877187)             # Discord に送る値（Developer Portal の許可と合わせる）
        self.assertTrue(client.intents.message_content)
        self.assertTrue(client.intents.members)
        self.assertFalse(client.intents.presences)                   # 指定しなかったものは受け取らない
        self.assertTrue(inspect.iscoroutinefunction(client.on_message))
        self.assertTrue(inspect.iscoroutinefunction(client.on_raw_reaction_add))

    def test_unknown_intents_are_refused(self) -> None:
        made, *_ = listener()
        with self.assertRaises(FatalGateway):
            make_client(made, ("guilds", "guild_moderation"))         # discord.py に無い名前は、つなぐ前に断る

    def test_events_reach_the_listener(self) -> None:
        made, dispatched, *_ = listener()
        client = make_client(made, ("guilds",))
        asyncio.run(client.on_raw_reaction_clear(NS(message_id=900, guild_id=100)))
        self.assertEqual(dispatched, [("MESSAGE_REACTION_REMOVE_ALL", {"guild_id": "100", "message_id": "900"})])


@unittest.skipUnless(HAS_DISCORD, "discord.py が入っていない")
class RegisterTests(unittest.TestCase):
    """コマンドは、サーバーごとにまるごと登録する（ADR 0046 判断6）。Discord には送らず、sync を差し替えて確かめる。"""

    def desk(self):
        import tempfile
        from pathlib import Path

        from neplector.command_desk import CommandDesk

        desk = CommandDesk(("900", "901"), Path(tempfile.mkdtemp()))
        self.addCleanup(desk.close)
        return desk

    def register(self, sync):
        from unittest import mock

        import discord

        from neplector.bot_client import register_commands

        logs = []
        made, *_ = listener()
        client = make_client(made, ("guilds",), self.desk(), ("900", "901"), logs.append)
        with mock.patch.object(discord.app_commands.CommandTree, "sync", new=sync):
            asyncio.run(register_commands(client, client.desk, ("900", "901"), logs.append))
        return client, logs

    def test_registers_the_group_in_each_server(self) -> None:
        synced = []

        async def sync(tree, *, guild=None):
            synced.append((guild.id, [(c.name, sorted(sub.name for sub in c.commands)) for c in tree.get_commands(guild=guild)]))
            return []

        client, logs = self.register(sync)
        self.assertEqual(synced, [(900, [("neplector", ["key", "optin", "optout"])]), (901, [("neplector", ["key", "optin", "optout"])])])
        self.assertEqual(logs, ["スラッシュコマンドを登録しました: /neplector"] * 2)
        self.assertEqual(client.tree.get_commands(), [])          # 全体（すべてのサーバー）には置かない

    def test_the_key_buttons_are_handed_to_discord_py(self) -> None:   # 再起動のあとも、開いたままの画面のボタンが押せる
        from unittest import mock

        import discord

        from neplector.key_desk import KeyButton

        async def sync(tree, *, guild=None):
            return []

        with mock.patch.object(discord.Client, "add_dynamic_items", autospec=True) as added:
            client, _ = self.register(sync)
        added.assert_called_once_with(client, KeyButton)

    def test_missing_permission_prints_how_to_grant_it_and_goes_on(self) -> None:
        import discord

        calls = []

        async def sync(tree, *, guild=None):
            calls.append(guild.id)
            if guild.id == 900:
                raise discord.Forbidden(NS(status=403, reason="Forbidden"), {"code": 50001, "message": "Missing Access"})
            return []

        _, logs = self.register(sync)
        self.assertEqual(calls, [900, 901])
        self.assertIn("scope=applications.commands", logs[0])
        self.assertIn("guild_id=900", logs[0])
        self.assertEqual(logs[1], "スラッシュコマンドを登録しました: /neplector")

    def test_setup_hook_registers_only_when_commands_are_on(self) -> None:
        from unittest import mock

        from neplector import bot_client

        made, *_ = listener()
        registered = []

        async def register(client, desk, guild_ids, log):
            registered.append(tuple(guild_ids))

        with mock.patch.object(bot_client, "register_commands", register):
            asyncio.run(make_client(made, ("guilds",)).setup_hook())
            asyncio.run(make_client(made, ("guilds",), self.desk(), ("900",)).setup_hook())
        self.assertEqual(registered, [("900",)])


@unittest.skipUnless(HAS_DISCORD, "discord.py が入っていない")
class ClientEventsTests(unittest.TestCase):
    def test_every_event_has_a_listener_method(self) -> None:
        """受け口（on_…）の名前を書きまちがえると、discord.py は黙って呼ばない。Listener 側の名前と揃っているかを確かめる。"""
        from neplector.bot_client import NeplectorClient

        handlers = [name for name in vars(NeplectorClient) if name.startswith("on_")]
        self.assertEqual(len(handlers), 26)
        for name in handlers:
            self.assertTrue(callable(getattr(Listener, name[3:], None)), name)


if __name__ == "__main__":
    unittest.main()
