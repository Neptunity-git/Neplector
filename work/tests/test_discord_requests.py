"""discord_requests：頼みごとを、ゲートウェイにつないだ discord.py に頼む（ADR 0046 の手順4）。

Discord にはつながない。discord.py の Client の代わりに、同じ名前の項目を持つ架空の部品を、別のスレッドのイベントループで動かす。
discord.py の例外・列挙を使うので、discord.py が入っている環境でだけ動く。
"""

import asyncio
import importlib.util
import inspect
import threading
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS

from neplector import discord_requests
from neplector.discord_requests import DiscordRequests, DiscordError, NotConnected

HAS_DISCORD = importlib.util.find_spec("discord") is not None
AT = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)


def enum(value):
    return NS(value=value)


def person(user_id, bot=False):
    return NS(id=user_id, name=f"name{user_id}", global_name=None, avatar=None, bot=bot)


def message(message_id, reactions=(), poll=None):
    return NS(id=message_id, channel=NS(id=300), guild=NS(id=100), author=person(111), webhook_id=None, type=enum(0), content="架空",
              created_at=AT, edited_at=None, pinned=False, flags=enum(0), mention_everyone=False, mentions=[], role_mentions=[],
              reference=None, message_snapshots=[], attachments=[], stickers=[], reactions=list(reactions), poll=poll)


class Paged:
    """discord.py の非同期の一覧の代わり。いくつ渡したか・閉じられたかを覚える。"""

    def __init__(self, items):
        self.items, self.given, self.closed = list(items), 0, False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.given >= len(self.items):
            raise StopAsyncIteration
        self.given += 1
        return self.items[self.given - 1]

    async def aclose(self):
        self.closed = True


class LoopThread:
    def __enter__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        return self.loop

    def __exit__(self, *exc):
        async def settle():
            for task in asyncio.all_tasks() - {asyncio.current_task()}:
                task.cancel()
            await asyncio.sleep(0)

        asyncio.run_coroutine_threadsafe(settle(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class Connection:
    def __init__(self, client, loop):
        self.client, self.loop = client, loop

    def ready(self):
        return self.client, self.loop


def not_found(code=10003):
    import discord

    return discord.NotFound(NS(status=404, reason="Not Found"), {"code": code, "message": "Unknown Channel"})


@unittest.skipUnless(HAS_DISCORD, "discord.py が入っていない")
class ClientTests(unittest.TestCase):
    def setUp(self):
        self.looping = LoopThread()
        self.loop = self.looping.__enter__()
        self.fetched = []
        self.history = Paged([message(1000 - n) for n in range(250)])
        self.channel = NS(history=lambda limit=None: self.history, fetch_message=self.fetch_message, available_tags=[NS(id=801, name="質問")])
        self.fake = NS(get_channel=lambda channel_id: self.channel if channel_id == 300 else None, fetch_channel=self.fetch_channel,
                       get_guild=lambda guild_id: self.guild if guild_id == 100 else None, user=NS(id=999))
        self.guild = NS()
        self.client = DiscordRequests(Connection(self.fake, self.loop), timeout=2)

    def tearDown(self):
        self.looping.__exit__(None, None, None)

    async def fetch_channel(self, channel_id):
        raise not_found()

    async def fetch_message(self, message_id):
        self.fetched.append(message_id)
        return self.message

    def test_history_comes_in_batches_and_stops_when_the_caller_stops(self):
        seen = []
        for item in self.client.iter_messages("300"):
            seen.append(item["id"])
            if len(seen) == 150:
                break
        self.assertEqual(seen[:2], ["1000", "999"])               # 新しい順のまま
        self.assertEqual(self.history.given, 200)                 # 100件ずつ。残りは取りに行かない
        self.assertTrue(self.history.closed)

    def test_whole_history(self):
        self.assertEqual(len(list(self.client.iter_messages("300"))), 250)
        self.assertFalse(self.history.closed)

    def test_discord_errors_keep_their_status_and_code(self):
        with self.assertRaises(DiscordError) as caught:
            self.client.get_forum_tags("301")                       # 覚えていない → Discord に聞く → 無い
        self.assertEqual((caught.exception.status, caught.exception.body["code"]), (404, 10003))
        with self.assertRaises(DiscordError) as caught:
            list(self.client.iter_messages("301"))
        self.assertEqual(caught.exception.status, 404)

    def test_forum_tags_and_own_id(self):
        self.assertEqual(self.client.get_forum_tags("300"), {"801": "質問"})
        self.assertEqual(self.client.get_own_user_id(), "999")

    def test_reactors_by_emoji_and_kind_with_one_fetch(self):
        import discord

        asked = []

        def users(type=None):
            asked.append(type)
            return Paged([person(112), person(113, bot=True)])

        self.message = message(900, reactions=[NS(emoji="👍", users=lambda type=None: Paged([])), NS(emoji=NS(id=701, name="party"), users=users)])
        self.assertEqual([u["id"] for u in self.client.iter_reactors("300", "900", "party:701")], ["112", "113"])
        self.assertEqual([u["bot"] for u in self.client.iter_reactors("300", "900", "party:701", burst=True)], [False, True])
        self.assertEqual(list(self.client.iter_reactors("300", "900", "❓")), [])     # その絵文字のリアクションは無い
        self.assertEqual(asked, [None, discord.ReactionType.burst])                 # 指定しないと、普通のリアクションの人だけ
        self.assertEqual(self.fetched, [900])                                       # 同じ発言は1回だけ取る

    def test_poll_voters(self):
        answers = {1: NS(voters=lambda limit=None: Paged([person(114)]))}
        self.message = message(901, poll=NS(get_answer=answers.get))
        self.assertEqual([u["id"] for u in self.client.iter_poll_voters("300", "901", 1)], ["114"])
        self.assertEqual(list(self.client.iter_poll_voters("300", "901", 2)), [])
        self.message = message(902)
        self.assertEqual(list(self.client.iter_poll_voters("300", "902", 1)), [])

    def test_attachments_are_read_through_discord_py(self):              # バックアップの取り出し（ADR 0021）
        async def read():
            return b"encrypted-part"

        self.message = message(903)
        self.message.attachments = [NS(id=5001, read=read)]
        self.assertEqual(self.client.read_attachment("300", "903", "5001"), b"encrypted-part")
        with self.assertRaises(DiscordError) as caught:
            self.client.read_attachment("300", "903", "5002")                    # その発言に無い添付
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(self.fetched, [903])                                   # 同じ発言は1回だけ取る

    def test_attachments_inside_a_forward_are_read(self):               # 転送の中の画像も読む（ADR 0063 判断7）
        async def read():
            return b"forwarded-image"

        self.message = message(904)
        self.message.message_snapshots = [NS(attachments=[NS(id=5003, read=read)])]
        self.assertEqual(self.client.read_attachment("300", "904", "5003"), b"forwarded-image")

    def test_posting_is_silent_and_never_pings(self):
        import discord

        sent = []

        async def send(content, **options):
            sent.append((content, options))
            return NS(id=7001)

        self.fake.get_partial_messageable = lambda channel_id: NS(send=send)
        self.assertEqual(self.client.post_message("300", "記録しました"), {"id": "7001"})
        self.client.post_message("300", "DM", silent=False)
        self.client.post_file("300", "写し", ("backup.bin", b"\x00\x01"))
        self.assertEqual([(c, o["silent"]) for c, o in sent], [("記録しました", True), ("DM", False), ("写し", True)])
        for _, options in sent:
            self.assertEqual(options["allowed_mentions"].to_dict(), discord.AllowedMentions.none().to_dict())
        self.assertNotIn("file", sent[0][1])
        self.assertEqual(sent[2][1]["file"].filename, "backup.bin")
        with self.assertRaises(ValueError):
            self.client.post_message("300", "  ")
        with self.assertRaises(ValueError):
            self.client.post_message("300", "あ" * 2001)

    def test_unknown_guild(self):
        with self.assertRaises(DiscordError) as caught:
            self.client.list_roles("101")
        self.assertEqual(caught.exception.status, 404)

    def test_event_users_keep_the_old_shape(self):
        event = NS(users=lambda limit=None: Paged([person(115)]))
        self.guild.get_scheduled_event = lambda event_id: event if event_id == 1001 else None
        self.assertEqual([row["user"]["id"] for row in self.client.list_event_users("100", "1001")], ["115"])

    def test_a_call_that_hangs_is_given_up(self):           # 相手が黙っても、仕事のスレッドを止めない（2026-11-08）
        async def hang():
            await asyncio.sleep(10)
            return []

        self.guild.fetch_roles = hang
        client = DiscordRequests(Connection(self.fake, self.loop), timeout=0.2)
        with self.assertRaises(TimeoutError):
            client.list_roles("100")


class NotConnectedTests(unittest.TestCase):
    def test_not_connected_is_a_discord_error_with_status_0(self):
        class Down:
            def ready(self):
                raise NotConnected("Discord につながっていません")

        with self.assertRaises(DiscordError) as caught:
            DiscordRequests(Down()).list_roles("100")
        self.assertEqual(caught.exception.status, 0)


class TimeoutSourceTests(unittest.TestCase):
    def test_every_wait_has_a_timeout(self):
        source = inspect.getsource(discord_requests)
        self.assertNotIn("urllib", source)                                         # Discord とは、discord.py を通してだけ話す（ADR 0046）
        self.assertIn("future.result(timeout or self._timeout)", source)           # 頼みは必ず時間を区切って待つ


if __name__ == "__main__":
    unittest.main()
