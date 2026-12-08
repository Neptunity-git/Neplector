import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.db import open_shared
from neplector.reading import Label
from neplector.reading_store import save_reading, save_topic_names
from neplector.scene import EventMention, Scene, TopicMention

UTC = timezone.utc


def add_message(shared, message_id, author_id):
    with shared:
        shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES (?, 't1', 'c1', ?, '2026-10-01T03:00:00+00:00', NULL, 1, 0, 5)",
                       (message_id, author_id))


SCENES = [
    Scene("calm", ("m1", "m2", "m9"), (TopicMention("料理作り", ("m1", "m9")),), (EventMention("welcome", ("m2",)),)),
    Scene("lively", ("m9",), (TopicMention("映画", ("m9",)),), ()),
]
LABELS = [
    Label("m1", "question"),
    Label("m2", "answer", target_message_id="m1", reason="{user:u2} が答えた"),
    Label("m2", "gratitude", target_user_id="u3"),
    Label("m3", "insight"),
    Label("m1", "bogus"),
    Label("m1", "answer", target_message_id="m8"),
    Label("m1", "question", reason="2つ目"),
]


class SaveReadingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.shared = open_shared(Path(tempfile.mkdtemp()) / "shared.db")
        for message_id, author_id in (("m1", "u1"), ("m2", "u2"), ("m3", "u1")):
            add_message(self.shared, message_id, author_id)

    def save(self) -> int:
        return save_reading(self.shared, datetime(2026, 10, 1, 1, 0, tzinfo=UTC), datetime(2026, 10, 1, 13, 0, tzinfo=UTC),
                            "claude-haiku-5-5", "1", datetime(2026, 10, 1, 13, 5, tzinfo=UTC), SCENES, LABELS, {"u3"})

    def rows(self, sql: str) -> list:
        return self.shared.execute(sql).fetchall()

    def test_only_messages_in_the_ledger_are_written(self) -> None:
        self.assertEqual(self.save(), 1)
        self.assertEqual(self.rows("SELECT * FROM readings"), [
            (1, "2026-10-01T01:00:00+00:00", "2026-10-01T13:00:00+00:00", "claude-haiku-5-5", "1", "2026-10-01T13:05:00+00:00")])
        self.assertEqual(self.rows("SELECT * FROM segments"), [(1, 1, "calm")])   # m9 だけのまとまりは書かない
        self.assertEqual(self.rows("SELECT * FROM segment_messages ORDER BY message_id"), [(1, "m1"), (1, "m2")])
        self.assertEqual(self.rows("SELECT * FROM topic_mentions"), [(1, "料理作り", "m1")])
        self.assertEqual(self.rows("SELECT * FROM event_mentions"), [(1, "welcome", "m2")])

    def test_labels_are_checked(self) -> None:
        self.save()
        self.assertEqual(self.rows("SELECT * FROM labels ORDER BY rowid"), [
            (1, "m1", "question", None, None, ""),            # 2つ目の question は書かない
            (1, "m2", "answer", None, "m1", "{user:u2} が答えた"),
            (1, "m2", "gratitude", None, None, ""),           # u3 は除外
            (1, "m1", "answer", None, None, ""),              # m8 は台帳に無い
        ])                                                    # m3 は読んでいない、bogus は語彙に無い

    def test_each_call_is_a_new_reading(self) -> None:
        self.save()
        self.assertEqual(self.save(), 2)
        self.assertEqual(len(self.rows("SELECT * FROM segments")), 2)


class SaveTopicNamesTests(unittest.TestCase):
    def test_names_are_rebuilt_from_mentions(self) -> None:
        shared = open_shared(Path(tempfile.mkdtemp()) / "shared.db")
        with shared:
            shared.executemany("INSERT INTO topic_mentions VALUES (1, ?, ?)",
                               [("料理作り", "m1"), ("日常のこと", "m2"), ("映画", "m3"), ("映画", "m4")])
        rows = lambda: shared.execute("SELECT * FROM topic_names ORDER BY raw_name").fetchall()  # noqa: E731
        save_topic_names(shared, {"料理作り": "料理"})
        # 並びは文字コードの順（料 < 日 < 映）
        self.assertEqual(rows(), [("料理作り", "料理"), ("日常のこと", "日常の雑談"), ("映画", "映画")])
        save_topic_names(shared, {})
        self.assertEqual(rows(), [("料理作り", "料理作り"), ("日常のこと", "日常の雑談"), ("映画", "映画")])


if __name__ == "__main__":
    unittest.main()
