import unittest
from datetime import datetime, timedelta, timezone

from neplector.collector import collect_text_channel
from neplector.models import Message

UTC = timezone.utc
T = datetime(2026, 9, 30, tzinfo=UTC)


def msg(mid, minutes, reactions=()):
    return Message(mid, "u1", False, 0, "本文", T + timedelta(minutes=minutes), None, reactions, False, "名")


class SinceClient:
    def __init__(self):
        self.asked = []

    def get_channel(self, cid):
        return {"name": "ch"}

    def iter_messages(self, cid):   # 新しい順
        for mid, minutes in [("3", 120), ("2", 60), ("1", 0)]:
            self.asked.append(mid)
            yield {"id": mid, "author": {"id": "u"}, "type": 0, "content": "x", "timestamp": (T + timedelta(minutes=minutes)).isoformat()}

    def list_active_threads(self, gid):
        return []

    def list_archived_threads(self, cid):
        return iter([])


class SinceTests(unittest.TestCase):
    def test_stops_at_the_first_message_older_than_since(self) -> None:
        client = SinceClient()
        threads = collect_text_channel(client, "g", "100", since=T + timedelta(minutes=30))
        self.assertEqual([m.id for m in threads[0].messages], ["2", "3"])
        self.assertEqual(client.asked, ["3", "2", "1"])   # 古い発言が1件見えたところで止まる


if __name__ == "__main__":
    unittest.main()
