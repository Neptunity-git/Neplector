"""投票の問いと選択肢の文は、本文と一緒に1年で消える（ADR 0067 判断3）。架空のデータだけを使う。"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event
from neplector.private_state import expire_texts

NOW = datetime(2026, 11, 10, 3, 0, tzinfo=timezone.utc)
POLL = {"question": {"text": "架空の集まりはいつ？"},
        "answers": [{"answer_id": 1, "poll_media": {"text": "土曜"}},
                    {"answer_id": 2, "poll_media": {"text": "日曜", "emoji": {"name": "☀️"}}}],
        "expiry": "2026-11-10T00:00:00+00:00", "allow_multiselect": False}


def raw(message_id, timestamp):
    return {"id": message_id, "channel_id": "10", "guild_id": "1", "author": {"id": "u1"}, "type": 0, "content": "",
            "timestamp": timestamp, "attachments": [], "poll": POLL}


class PollExpiryTests(unittest.TestCase):
    def setUp(self):
        data = Path(tempfile.mkdtemp())
        self.private, self.shared = open_private(data / "private.db"), open_shared(data / "shared.db")
        self.addCleanup(self.private.close)
        self.addCleanup(self.shared.close)
        for message_id, timestamp in (("old", "2026-11-09T00:00:00+00:00"), ("new", "2027-06-01T00:00:00+00:00")):
            handle_event(self.private, self.shared, "MESSAGE_CREATE", raw(message_id, timestamp), NOW, guild_id="1", tracked=set(),
                         excluded=set(), last_alive=None, event_users=lambda event_id: [], channel_ids=("10",), forum_ids=())
        with self.shared:
            self.shared.execute("INSERT INTO poll_votes VALUES ('old', 1, 'u2')")

    def polls(self):
        return self.shared.execute("SELECT message_id, question FROM polls ORDER BY 1").fetchall()

    def answers(self):
        return self.shared.execute("SELECT message_id, answer_id, text, emoji FROM poll_answers ORDER BY 1, 2").fetchall()

    def test_the_texts_are_kept_within_a_year(self):
        expire_texts(self.shared, datetime(2027, 11, 1, tzinfo=timezone.utc))
        self.assertEqual(self.polls(), [("new", "架空の集まりはいつ？"), ("old", "架空の集まりはいつ？")])

    def test_the_texts_go_after_a_year_but_the_poll_and_votes_stay(self):
        expire_texts(self.shared, datetime(2027, 11, 10, tzinfo=timezone.utc))
        self.assertEqual(self.polls(), [("new", "架空の集まりはいつ？"), ("old", "")])
        self.assertEqual(self.answers(), [("new", 1, "土曜", None), ("new", 2, "日曜", "☀️"),
                                          ("old", 1, "", None), ("old", 2, "", "☀️")])
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM poll_votes").fetchone(), (1,))


if __name__ == "__main__":
    unittest.main()
