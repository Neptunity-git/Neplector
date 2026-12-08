"""タスク 0025 の受け入れのテスト（Claude が書いた。実装担当は変えない）。ロールの期間・在籍期間のビュー（before-backfill.md の4）。架空のデータで確かめる。"""

import tempfile
import unittest
from pathlib import Path

from neplector.db import open_shared

A, B, C, D = ("2026-10-30T00:00:00+00:00", "2026-11-01T00:00:00+00:00",
              "2026-11-03T00:00:00+00:00", "2026-11-05T00:00:00+00:00")


class PeriodViewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.shared = open_shared(Path(tempfile.mkdtemp()) / "shared.db")

    def snapshot(self, table, at, pairs):
        with self.shared:
            if table == "role_snapshots":
                self.shared.executemany("INSERT INTO role_snapshots VALUES (?, ?, ?)", [(at, user, role) for user, role in pairs])
            else:
                self.shared.executemany("INSERT INTO membership_snapshots (recorded_at, user_id) VALUES (?, ?)", [(at, user) for user in pairs])

    def rows(self, sql):
        return self.shared.execute(sql).fetchall()

    def test_empty(self) -> None:
        self.assertEqual(self.rows("SELECT * FROM role_periods"), [])
        self.assertEqual(self.rows("SELECT * FROM membership_periods"), [])

    def test_role_periods(self) -> None:
        self.snapshot("role_snapshots", A, [("u1", "r1"), ("u2", "r1")])
        self.snapshot("role_snapshots", B, [("u1", "r1"), ("u1", "r2")])           # u2 が r1 から外れ、u1 に r2 が付いた
        self.snapshot("role_snapshots", C, [("u1", "r2"), ("u2", "r1")])           # u1 が r1 から外れ、u2 に r1 がまた付いた
        self.snapshot("role_snapshots", D, [("u1", "r2"), ("u2", "r1"), ("u3", "r1")])
        self.assertEqual(self.rows("SELECT user_id, role_id, started_at, ended_at FROM role_periods ORDER BY user_id, role_id, started_at"),
                         [("u1", "r1", A, C),          # ended_at：その組が無くなった最初の記録の時刻
                          ("u1", "r2", B, None),       # 最後の記録まで続いている → 空
                          ("u2", "r1", A, B),
                          ("u2", "r1", C, None),       # 途切れたら、別の期間
                          ("u3", "r1", D, None)])

    def test_membership_periods(self) -> None:
        self.snapshot("membership_snapshots", A, ["u1", "u2"])
        self.snapshot("membership_snapshots", B, ["u1"])
        self.snapshot("membership_snapshots", C, ["u1", "u2", "u3"])
        self.assertEqual(self.rows("SELECT user_id, started_at, ended_at FROM membership_periods ORDER BY user_id, started_at"),
                         [("u1", A, None), ("u2", A, B), ("u2", C, None), ("u3", C, None)])

    def test_role_count_at_a_message(self) -> None:           # 使い方の例：発言したとき、その人がどのロールだったか
        self.snapshot("role_snapshots", A, [("u1", "r1")])
        self.snapshot("role_snapshots", B, [("u1", "r2")])
        with self.shared:
            for message_id, at in (("m1", "2026-10-31T00:00:00+00:00"), ("m2", "2026-11-02T00:00:00+00:00"),
                                   ("m3", "2026-11-04T00:00:00+00:00")):
                self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, "
                                    "counted, has_attachments, length) VALUES (?, 't1', 'c1', 'u1', ?, NULL, 1, 0, 3)", (message_id, at))
        self.assertEqual(self.rows("""SELECT p.role_id, COUNT(*) FROM messages m
                                      JOIN role_periods p ON p.user_id = m.author_id AND m.created_at >= p.started_at
                                           AND (p.ended_at IS NULL OR m.created_at < p.ended_at)
                                      GROUP BY p.role_id ORDER BY p.role_id"""),
                         [("r1", 1), ("r2", 2)])


if __name__ == "__main__":
    unittest.main()
