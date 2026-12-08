import unittest

from neplector.collector import collect_text_channel
from neplector.discord_requests import DiscordError


def raw_message(mid, author, ts, reactions=None):
    return {"id": mid, "author": {"id": author, "global_name": "名" + author}, "type": 0, "content": "本文",
            "timestamp": ts, "reactions": reactions or []}


class FakeClient:
    def __init__(self, archived_error=False):
        self.archived_error = archived_error
        self.messages = {
            "100": [raw_message("3", "u2", "2026-09-02T00:00:00+00:00"), raw_message("1", "u1", "2026-09-01T00:00:00+00:00",
                    [{"count": 1, "emoji": {"name": "👍", "id": None}}])],
            "200": [raw_message("5", "u1", "2026-09-03T00:00:00+00:00")],
        }

    def get_channel(self, channel_id):
        return {"id": channel_id, "name": "ざつだん"}

    def iter_messages(self, channel_id):
        yield from self.messages.get(channel_id, [])

    def iter_reactors(self, channel_id, message_id, emoji):
        yield {"id": "u9"}
        yield {"id": "bot", "bot": True}

    def list_active_threads(self, guild_id):
        return [{"id": "200", "parent_id": "100", "name": "スレ", "thread_metadata": {}}, {"id": "300", "parent_id": "999", "name": "よそ"}]

    def list_archived_threads(self, channel_id):
        if self.archived_error:
            raise DiscordError(403, "Missing Access")
        return iter([])


class CollectTextChannelTests(unittest.TestCase):
    def test_channel_body_and_its_threads(self) -> None:
        notes = []
        threads = collect_text_channel(FakeClient(), "g", "100", progress=notes.append)
        body = next(t for t in threads if t.id == "100")
        self.assertEqual(body.title, "#ざつだん")
        self.assertEqual([m.id for m in body.messages], ["1", "3"])   # 古い順
        self.assertEqual(body.messages[0].reactions[0].user_ids, ("u9",))  # bot は除く
        self.assertEqual([t.id for t in threads if t.id != "100"], ["200"])   # よそのチャンネルのスレッドは入らない
        self.assertTrue(any("#ざつだん" in n for n in notes))

    def test_unreadable_archive_is_skipped(self) -> None:
        threads = collect_text_channel(FakeClient(archived_error=True), "g", "100")
        self.assertEqual(sorted(t.id for t in threads), ["100", "200"])


if __name__ == "__main__":
    unittest.main()
