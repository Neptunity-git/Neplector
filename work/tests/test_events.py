"""Discord のイベントの記録（ADR 0014）。架空のイベントで確かめる。"""

import tempfile
import unittest
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.events import record_events
from neplector.purge import purge_user


def event(event_id, status=1, creator="u1", channel=None, location=None, end=None, name="もくもく会"):
    return {"id": event_id, "guild_id": "g1", "channel_id": channel, "creator_id": creator, "name": name,
            "description": "説明文は入れない", "scheduled_start_time": "2026-11-03T19:00:00+09:00", "scheduled_end_time": end,
            "status": status, "entity_type": 2 if channel else 3,
            "entity_metadata": {"location": location} if location else None}


def users(*ids):
    return [{"guild_scheduled_event_id": "x", "user": {"id": i}} for i in ids]


class RecordEventsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")

    def rows(self, sql):
        return self.shared.execute(sql).fetchall()

    def test_events_and_interests(self) -> None:
        count = record_events(self.shared, [
            event("e1", channel="v1"),
            event("e2", status=2, location="駅前のカフェ", end="2026-11-03T21:00:00+09:00", name="読書会"),
        ], {"e1": users("u1", "u2"), "e2": users("u2")}, excluded=set())
        self.assertEqual(count, 2)
        self.assertEqual(self.rows("SELECT event_id, channel_id, location, creator_id, name, start_at, end_at, status, interested FROM scheduled_events ORDER BY event_id"), [
            ("e1", "v1", None, "u1", "もくもく会", "2026-11-03T10:00:00+00:00", None, "scheduled", 2),
            ("e2", None, "駅前のカフェ", "u1", "読書会", "2026-11-03T10:00:00+00:00", "2026-11-03T12:00:00+00:00", "active", 1),
        ])
        self.assertEqual(self.rows("SELECT * FROM event_interests ORDER BY event_id, user_id"),
                         [("e1", "u1"), ("e1", "u2"), ("e2", "u2")])

    def test_later_records_update_the_status_and_interests(self) -> None:
        record_events(self.shared, [event("e1")], {"e1": users("u1", "u2")}, excluded=set())
        record_events(self.shared, [event("e1", status=4)], {"e1": users("u2")}, excluded=set())
        self.assertEqual(self.rows("SELECT status, interested FROM scheduled_events"), [("canceled", 1)])
        self.assertEqual(self.rows("SELECT user_id FROM event_interests"), [("u2",)])

    def test_events_gone_from_discord_are_kept(self) -> None:
        record_events(self.shared, [event("e1", status=2)], {}, excluded=set())
        record_events(self.shared, [], {}, excluded=set())
        self.assertEqual(self.rows("SELECT event_id, status FROM scheduled_events"), [("e1", "active")])

    def test_excluded_people_are_left_out(self) -> None:
        record_events(self.shared, [event("e1", creator="u9")], {"e1": users("u1", "u9")}, excluded={"u9"})
        self.assertEqual(self.rows("SELECT creator_id, name, interested FROM scheduled_events"), [(None, None, 1)])
        self.assertEqual(self.rows("SELECT user_id FROM event_interests"), [("u1",)])

    def test_purge_user_clears_events(self) -> None:
        record_events(self.shared, [event("e1", creator="u9"), event("e2")], {"e2": users("u1", "u9")}, excluded=set())
        purge_user(self.private, self.shared, "u9")
        self.assertEqual(self.rows("SELECT event_id, creator_id, name, interested FROM scheduled_events ORDER BY event_id"),
                         [("e1", None, None, 0), ("e2", "u1", "もくもく会", 1)])   # 人数にも数えない
        self.assertEqual(self.rows("SELECT user_id FROM event_interests"), [("u1",)])


if __name__ == "__main__":
    unittest.main()
