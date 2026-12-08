"""タスク 0021 の受け入れのテスト（Claude が書いた。実装担当は変えない）。Discord の知らせの振り分け（design/serve.md の1・3）。"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event

UTC = timezone.utc
T1 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
T2 = datetime(2026, 11, 1, 10, 30, tzinfo=UTC)
T3 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
GUILD = "g1"


def scheduled_event(event_id="e1", status=1, creator="u1"):
    return {"id": event_id, "guild_id": GUILD, "channel_id": "v1", "creator_id": creator, "name": "もくもく会",
            "scheduled_start_time": "2026-11-03T10:00:00+00:00", "scheduled_end_time": None, "status": status,
            "entity_type": 2, "entity_metadata": None}


class HandleEventTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        self.user_calls = []
        with self.shared:
            self.shared.execute("INSERT INTO members VALUES ('b1', 'helper', NULL, 1, NULL, NULL)")   # bot
            self.shared.execute("INSERT INTO members VALUES ('u1', 'ありす', NULL, 0, NULL, NULL)")
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES ('t1', 'c1', 'u1', '2026-10-01T00:00:00+00:00', '料理', '[]')")
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES ('t2', 'c1', 'u1', '2026-10-01T00:00:00+00:00', '映画', '[]')")
        for message_id, thread_id in (("m1", "t1"), ("m2", "t1"), ("m3", "t2"), ("m4", "t2")):
            with self.shared:
                self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES (?, ?, 'c1', 'u1', '2026-10-01T02:00:00+00:00', NULL, 1, 0, 2)",
                                    (message_id, thread_id))
            with self.private:
                self.shared.execute("INSERT INTO texts VALUES (?, ?, '2026-10-01T02:00:00+00:00', 'テキスト', NULL)", (message_id, thread_id))
        with self.private:
            self.private.execute("INSERT INTO read_cursors VALUES ('t1', '2026-10-01T02:00:00+00:00')")
            self.private.execute("INSERT INTO read_cursors VALUES ('t2', '2026-10-01T02:00:00+00:00')")

    def handle(self, kind, data, at=T1, last_alive=None):
        handle_event(self.private, self.shared, kind, data, at, guild_id=GUILD, tracked={"v1"}, excluded={"u9"},
                     last_alive=last_alive, event_users=self.event_users)

    def event_users(self, event_id):
        self.user_calls.append(event_id)
        return [{"user": {"id": "u1"}}, {"user": {"id": "u2"}}, {"user": {"id": "u9"}}]

    def rows(self, sql, db=None):
        return (db or self.shared).execute(sql).fetchall()

    def sessions(self):
        return self.rows("SELECT user_id, channel_id, started_at, ended_at, cut FROM voice_sessions ORDER BY user_id, started_at")

    # 発言・スレッドの削除

    def test_message_delete(self) -> None:
        self.handle("MESSAGE_DELETE", {"id": "m1", "channel_id": "t1", "guild_id": GUILD})
        self.assertEqual(self.rows("SELECT message_id FROM messages ORDER BY message_id"), [("m2",), ("m3",), ("m4",)])
        self.assertEqual(self.rows("SELECT message_id FROM texts ORDER BY message_id", self.shared), [("m2",), ("m3",), ("m4",)])

    def test_message_delete_bulk(self) -> None:
        self.handle("MESSAGE_DELETE_BULK", {"ids": ["m1", "m3", "zz"], "channel_id": "t1", "guild_id": GUILD})   # 台帳に無い ID もある
        self.assertEqual(self.rows("SELECT message_id FROM messages ORDER BY message_id"), [("m2",), ("m4",)])

    def test_thread_delete_also_forgets_the_reading_cursor(self) -> None:
        self.handle("THREAD_DELETE", {"id": "t2", "guild_id": GUILD, "parent_id": "c1", "type": 11})
        self.assertEqual(self.rows("SELECT thread_id FROM threads"), [("t1",)])
        self.assertEqual(self.rows("SELECT message_id FROM texts ORDER BY message_id", self.shared), [("m1",), ("m2",)])
        self.assertEqual(self.rows("SELECT thread_id FROM read_cursors", self.private), [("t1",)])

    def test_other_servers_are_ignored(self) -> None:
        self.handle("MESSAGE_DELETE", {"id": "m1", "channel_id": "t1", "guild_id": "other"})
        self.handle("VOICE_STATE_UPDATE", {"guild_id": "other", "user_id": "u1", "channel_id": "v1"})
        self.assertEqual(len(self.rows("SELECT * FROM messages")), 4)
        self.assertEqual(self.sessions(), [])

    def test_unknown_kinds_are_ignored(self) -> None:
        self.handle("TYPING_START", {"guild_id": GUILD, "user_id": "u1"})
        self.handle("PRESENCE_UPDATE", {"guild_id": GUILD, "id": "m9"})

    # ボイス

    def test_voice_join_and_leave(self) -> None:
        self.handle("VOICE_STATE_UPDATE", {"guild_id": GUILD, "user_id": "u1", "channel_id": "v1",
                                           "member": {"user": {"id": "u1"}}}, at=T1)
        self.handle("VOICE_STATE_UPDATE", {"guild_id": GUILD, "user_id": "u1", "channel_id": None,
                                           "member": {"user": {"id": "u1"}}}, at=T2)
        self.assertEqual(self.sessions(), [("u1", "v1", "2026-11-01T10:00:00+00:00", "2026-11-01T10:30:00+00:00", 0)])

    def test_voice_of_bots_and_excluded_people_is_not_recorded(self) -> None:
        self.handle("VOICE_STATE_UPDATE", {"guild_id": GUILD, "user_id": "b9", "channel_id": "v1",
                                           "member": {"user": {"id": "b9", "bot": True}}})          # 名簿に無くても、知らせに bot と書いてある
        self.handle("VOICE_STATE_UPDATE", {"guild_id": GUILD, "user_id": "u9", "channel_id": "v1"})
        self.assertEqual(self.sessions(), [])

    def test_guild_create_resyncs_voice_and_events(self) -> None:
        self.handle("VOICE_STATE_UPDATE", {"guild_id": GUILD, "user_id": "u3", "channel_id": "v1"}, at=T1)
        self.handle("GUILD_CREATE", {
            "id": GUILD,
            "voice_states": [{"user_id": "u1", "channel_id": "v1"}, {"user_id": "b1", "channel_id": "v1"}],   # b1 は名簿で bot
            "guild_scheduled_events": [scheduled_event("e1")],
        }, at=T3, last_alive=T2)
        self.assertEqual(self.sessions(), [
            ("u1", "v1", "2026-11-01T12:00:00+00:00", None, 0),
            ("u3", "v1", "2026-11-01T10:00:00+00:00", "2026-11-01T10:30:00+00:00", 1),
        ])
        self.assertEqual(self.rows("SELECT event_id, status, interested FROM scheduled_events"), [("e1", "scheduled", 2)])
        self.assertEqual(self.user_calls, ["e1"])

    def test_guild_create_of_another_server_is_ignored(self) -> None:
        self.handle("GUILD_CREATE", {"id": "other", "voice_states": [{"user_id": "u1", "channel_id": "v1"}]})
        self.assertEqual(self.sessions(), [])

    # Discord のイベント

    def test_scheduled_event_create_and_update(self) -> None:
        self.handle("GUILD_SCHEDULED_EVENT_CREATE", scheduled_event("e1"))
        self.handle("GUILD_SCHEDULED_EVENT_UPDATE", scheduled_event("e1", status=3))
        self.assertEqual(self.rows("SELECT event_id, status, interested FROM scheduled_events"), [("e1", "completed", 2)])
        self.assertEqual(self.rows("SELECT user_id FROM event_interests ORDER BY user_id"), [("u1",), ("u2",)])
        self.assertEqual(self.user_calls, ["e1", "e1"])

    def test_scheduled_event_delete_keeps_the_interests(self) -> None:
        self.handle("GUILD_SCHEDULED_EVENT_CREATE", scheduled_event("e1"))
        self.handle("GUILD_SCHEDULED_EVENT_DELETE", scheduled_event("e1", status=1))   # 消されたイベントは、Discord に問い合わせられない
        self.assertEqual(self.rows("SELECT event_id, status, interested FROM scheduled_events"), [("e1", "canceled", 2)])
        self.assertEqual(self.rows("SELECT user_id FROM event_interests ORDER BY user_id"), [("u1",), ("u2",)])
        self.assertEqual(self.user_calls, ["e1"])

    def test_completed_event_delete_stays_completed(self) -> None:
        self.handle("GUILD_SCHEDULED_EVENT_DELETE", scheduled_event("e1", status=3))
        self.assertEqual(self.rows("SELECT status, interested FROM scheduled_events"), [("completed", 0)])

    def test_interest_changes_wait_for_the_regular_record(self) -> None:   # ADR 0046 判断5：知らせでは更新しない
        self.handle("GUILD_SCHEDULED_EVENT_CREATE", scheduled_event("e1"))
        self.handle("GUILD_SCHEDULED_EVENT_USER_ADD", {"guild_scheduled_event_id": "e1", "user_id": "u5", "guild_id": GUILD})
        self.handle("GUILD_SCHEDULED_EVENT_USER_REMOVE", {"guild_scheduled_event_id": "e1", "user_id": "u1", "guild_id": GUILD})
        self.assertEqual(self.rows("SELECT user_id FROM event_interests ORDER BY user_id"), [("u1",), ("u2",)])
        self.assertEqual(self.rows("SELECT interested FROM scheduled_events"), [(2,)])


if __name__ == "__main__":
    unittest.main()
