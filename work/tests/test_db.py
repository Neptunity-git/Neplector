import tempfile
import unittest
from pathlib import Path

from neplector.db import SCHEMA_VERSION, open_private, open_shared


def tables(conn) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


class OpenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp()) / "data"

    def test_text_is_in_shared_and_the_exclusion_list_stays_private(self) -> None:   # ADR 0028 判断1
        private = open_private(self.dir / "private.db")
        shared = open_shared(self.dir / "shared.db")
        self.assertNotIn("texts", tables(private))
        self.assertIn("read_cursors", tables(private))
        self.assertIn("excluded", tables(private))
        self.assertNotIn("excluded", tables(shared))
        for name in ("texts", "messages", "threads", "reactions", "members", "labels", "daily_stats"):
            self.assertIn(name, tables(shared))
        tables_with_text = {table for table in tables(shared) for row in shared.execute(f"PRAGMA table_info({table})") if row[1] == "content"}
        self.assertEqual(tables_with_text, {"texts", "forward_texts"})   # 本文を入れる列は、ほかの表に無い（どちらも API の表の窓口に出さない）

    def test_reopen_keeps_data_and_version(self) -> None:
        shared = open_shared(self.dir / "shared.db")
        with shared:
            shared.execute("INSERT INTO channels (channel_id, kind, name) VALUES ('c1', 'text', 'general')")
        shared.close()
        again = open_shared(self.dir / "shared.db")
        self.assertEqual(again.execute("SELECT name FROM channels").fetchall(), [("general",)])
        self.assertEqual(again.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone(), (str(SCHEMA_VERSION),))
        self.assertEqual(again.execute("PRAGMA journal_mode").fetchone(), ("wal",))

    def test_old_runs_column_is_renamed(self) -> None:
        """タスク 0018：runs の windows_read（区切りの数）を conversations_read（読んだ会話の数）に名前を変える。値はそのまま。"""
        import sqlite3
        self.dir.mkdir(parents=True)
        old = sqlite3.connect(self.dir / "shared.db")
        old.executescript(
            "CREATE TABLE runs (run_id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, finished_at TEXT,"
            " status TEXT NOT NULL, windows_read INTEGER NOT NULL DEFAULT 0, ai_calls INTEGER NOT NULL DEFAULT 0, cost_usd REAL);"
            " INSERT INTO runs (started_at, status, windows_read) VALUES ('a', 'ok', 2);")
        old.close()
        shared = open_shared(self.dir / "shared.db")
        self.assertEqual([row[1] for row in shared.execute("PRAGMA table_info(runs)")],
                         ["run_id", "started_at", "finished_at", "status", "conversations_read", "ai_calls", "cost_usd"])
        self.assertEqual(shared.execute("SELECT conversations_read FROM runs").fetchall(), [(2,)])
        shared.close()
        open_shared(self.dir / "shared.db").close()                 # 2回目に開いても大丈夫

    def test_old_daily_stats_with_label_columns_is_replaced(self) -> None:
        """タスク 0014：印ごとの列を持つ古い daily_stats は、開くときに作り直す（集計は台帳から作り直せる）。ほかの表はそのまま。"""
        import sqlite3
        self.dir.mkdir(parents=True)
        old = sqlite3.connect(self.dir / "shared.db")
        old.executescript("""
            CREATE TABLE daily_stats (day TEXT NOT NULL, user_id TEXT NOT NULL, messages INTEGER NOT NULL DEFAULT 0,
                question INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, user_id));
            INSERT INTO daily_stats VALUES ('2026-10-01', 'u1', 3, 1);
            CREATE TABLE channels (channel_id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL);
            INSERT INTO channels (channel_id, kind, name) VALUES ('c1', 'text', 'general');
        """)
        old.close()
        shared = open_shared(self.dir / "shared.db")
        columns = [row[1] for row in shared.execute("PRAGMA table_info(daily_stats)")]
        self.assertEqual(columns, ["day", "user_id", "messages", "replies_sent", "replies_received", "reactions_given", "reactions_received"])
        self.assertEqual(shared.execute("SELECT COUNT(*) FROM daily_stats").fetchone(), (0,))
        self.assertEqual([row[1] for row in shared.execute("PRAGMA table_info(daily_labels)")], ["day", "user_id", "label", "count"])
        self.assertEqual(shared.execute("SELECT name FROM channels").fetchall(), [("general",)])
        shared.close()
        again = open_shared(self.dir / "shared.db")                 # 2回目に開いても、何も消さない
        with again:
            again.execute("INSERT INTO daily_stats (day, user_id, messages) VALUES ('2026-10-02', 'u1', 1)")
        again.close()
        self.assertEqual(open_shared(self.dir / "shared.db").execute("SELECT COUNT(*) FROM daily_stats").fetchone(), (1,))


class CurrentViewTests(unittest.TestCase):
    def test_views_use_the_last_reading_of_each_message(self) -> None:
        shared = open_shared(Path(tempfile.mkdtemp()) / "shared.db")
        with shared:
            # 読み取り1：m1・m2 を読んだ。読み取り2：m2 だけを読み直した
            shared.executemany("INSERT INTO readings VALUES (?, 'a', 'b', 'model', 'v1', 'c')", [(1,), (2,)])
            shared.executemany("INSERT INTO segments VALUES (?, ?, ?)", [(10, 1, "calm"), (20, 2, "lively")])
            shared.executemany("INSERT INTO segment_messages VALUES (?, ?)", [(10, "m1"), (10, "m2"), (20, "m2")])
            shared.executemany("INSERT INTO labels VALUES (?, ?, ?, NULL, NULL, 'r')",
                               [(1, "m1", "question"), (1, "m2", "insight"), (2, "m2", "livening")])
            shared.executemany("INSERT INTO topic_mentions VALUES (?, ?, ?)", [(10, "料理作り", "m1"), (10, "映画", "m2"), (20, "ゲーム", "m2")])
            shared.executemany("INSERT INTO event_mentions VALUES (?, ?, ?)", [(10, "welcome", "m2"), (20, "celebration", "m2")])
            shared.execute("INSERT INTO topic_names VALUES ('料理作り', '料理')")
        rows = lambda sql: sorted(shared.execute(sql).fetchall())  # noqa: E731
        self.assertEqual(rows("SELECT message_id, segment_id, reading_id, mood FROM current_segments"),
                         [("m1", 10, 1, "calm"), ("m2", 20, 2, "lively")])
        self.assertEqual(rows("SELECT message_id, label FROM current_labels"), [("m1", "question"), ("m2", "livening")])
        self.assertEqual(rows("SELECT message_id, raw_name, name FROM current_topics"), [("m1", "料理作り", "料理"), ("m2", "ゲーム", "ゲーム")])
        self.assertEqual(rows("SELECT message_id, kind FROM current_events"), [("m2", "celebration")])


if __name__ == "__main__":
    unittest.main()
