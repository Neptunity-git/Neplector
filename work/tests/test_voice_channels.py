"""ボイスチャンネルの名前（ADR 0040）。架空のデータだけを使う。"""

import tempfile
import unittest
from pathlib import Path

from neplector.db import open_shared
from neplector.discord_requests import DiscordError
from neplector.server_facts import record_server_facts


class Client:
    def __init__(self, channels):
        self.channels, self.asked = channels, 0

    def get_guild(self, guild_id): return {"name": "架空"}
    def list_emojis(self, guild_id): return []

    def list_guild_channels(self, guild_id):
        self.asked += 1
        return self.channels


class VoiceChannelTests(unittest.TestCase):
    def setUp(self):
        self.shared = open_shared(Path(tempfile.mkdtemp()) / "shared.db")
        self.addCleanup(self.shared.close)

    def rows(self):
        return self.shared.execute("SELECT channel_id, guild_id, name, category_id FROM voice_channels ORDER BY channel_id").fetchall()

    def test_only_the_recorded_channels_are_named(self):
        client = Client([{"id": "1", "name": "架空の通話", "parent_id": "9"}, {"id": "2", "name": "記録しない通話"}])
        record_server_facts(client, self.shared, "100", ("1",))
        self.assertEqual(self.rows(), [("1", "100", "架空の通話", "9")])

    def test_a_rename_is_followed_and_removed_channels_go(self):
        record_server_facts(Client([{"id": "1", "name": "前の名前"}]), self.shared, "100", ("1",))
        record_server_facts(Client([{"id": "1", "name": "新しい名前"}]), self.shared, "100", ("1",))
        self.assertEqual(self.rows()[0][2], "新しい名前")
        record_server_facts(Client([]), self.shared, "100", ("1",))
        self.assertEqual(self.rows(), [])

    def test_servers_do_not_touch_each_other(self):
        record_server_facts(Client([{"id": "1", "name": "片方"}]), self.shared, "100", ("1",))
        record_server_facts(Client([{"id": "2", "name": "もう片方"}]), self.shared, "200", ("2",))
        self.assertEqual(len(self.rows()), 2)

    def test_no_voice_asks_nothing(self):
        client = Client([])
        record_server_facts(client, self.shared, "100")
        self.assertEqual(client.asked, 0)

    def test_a_failure_keeps_the_names(self):
        record_server_facts(Client([{"id": "1", "name": "残る"}]), self.shared, "100", ("1",))

        class Broken(Client):
            def list_guild_channels(self, guild_id):
                raise DiscordError(403, {})
        record_server_facts(Broken([]), self.shared, "100", ("1",))
        self.assertEqual(len(self.rows()), 1)


if __name__ == "__main__":
    unittest.main()
