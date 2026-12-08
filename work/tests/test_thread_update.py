"""タスク 0026 の受け入れのテスト（Claude が書いた。実装担当は変えない）。スレッドの題名が変わったら、台帳の題名も直す。架空のデータで確かめる。"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.gateway_events import handle_event

T1 = datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc)


class ThreadUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")
        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES ('t1', 'c1', 'u1', '2026-10-01T00:00:00+00:00', '料理', '[\"相談\"]')")
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags) VALUES ('t2', 'c1', NULL, '2026-10-01T00:00:00+00:00', NULL, '[]')")   # 立てた人が外れた

    def handle(self, data, excluded=frozenset({"u9"})):
        handle_event(self.private, self.shared, "THREAD_UPDATE", data, T1, guild_id="g1", tracked=set(), excluded=set(excluded),
                     last_alive=None, event_users=lambda event_id: [])

    def threads(self):
        return self.shared.execute("SELECT thread_id, channel_id, owner_id, title, tags FROM threads ORDER BY thread_id").fetchall()

    def test_rename(self) -> None:
        self.handle({"id": "t1", "guild_id": "g1", "parent_id": "c1", "owner_id": "u1", "name": "料理と買い物", "applied_tags": ["999"]})
        self.assertEqual(self.threads()[0], ("t1", "c1", "u1", "料理と買い物", '["相談"]'))   # 題名だけを直す。札は取り込みで直る

    def test_ids_may_be_numbers(self) -> None:
        self.handle({"id": 1, "guild_id": "g1", "owner_id": 5, "name": "x"})
        self.assertEqual(len(self.threads()), 2)                                             # 台帳に無いスレッドは足さない

    def test_other_guild_and_unknown_threads_are_ignored(self) -> None:
        before = self.threads()
        self.handle({"id": "t1", "guild_id": "g2", "owner_id": "u1", "name": "別のサーバー"})
        self.handle({"id": "t3", "guild_id": "g1", "owner_id": "u1", "name": "台帳に無い"})
        self.handle({"id": "t1", "guild_id": "g1", "owner_id": "u1"})                        # 題名が無い知らせ
        self.assertEqual(self.threads(), before)

    def test_excluded_owner_keeps_an_empty_title(self) -> None:
        self.handle({"id": "t2", "guild_id": "g1", "owner_id": "u9", "name": "外れた人の題名"})
        self.handle({"id": "t1", "guild_id": "g1", "owner_id": "u1", "name": "外れた人の題名"}, excluded={"u1"})
        self.assertEqual([row[3] for row in self.threads()], ["料理", None])                 # 外れた人のスレッドの題名は入れない


if __name__ == "__main__":
    unittest.main()
