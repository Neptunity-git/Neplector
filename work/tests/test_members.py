"""タスク 0013 の受け入れのテスト（Claude が書いた。実装担当は変えない）。メンバーとロールの記録（ADR 0014）。"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.db import open_shared
from neplector.members import MemberChanges, record_members

UTC = timezone.utc
T1 = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
T2 = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
T3 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
T4 = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)

ROLES = [
    {"id": "g1", "name": "@everyone", "position": 0},   # サーバーの ID と同じ ID のロールは @everyone。入れない
    {"id": "r1", "name": "運営", "position": 3},
    {"id": "r2", "name": "1年", "position": 1},
]


def member(user_id, roles=(), nick=None, global_name=None, username=None, avatar=None, guild_avatar=None, bot=False,
           joined_at="2026-04-01T03:00:00.000000+00:00"):
    return {
        "user": {"id": user_id, "username": username or f"user-{user_id}", "global_name": global_name, "avatar_url": avatar, "bot": bot},
        "nick": nick, "avatar_url": guild_avatar, "joined_at": joined_at, "roles": list(roles),
    }


MEMBERS = [
    member("u1", ["r1", "r2"], nick="ありす", global_name="Alice", avatar="https://cdn.example/avatars/u1/ah1.png"),
    member("u2", ["r2"], username="bob", guild_avatar="https://cdn.example/guilds/g1/users/u2/gh2.png", joined_at="2026-05-10T00:00:00+00:00"),
    member("b1", ["r1"], username="helper", bot=True),
    member("u9", ["r1"], username="gone"),                                            # 除外した人
]


class RecordMembersTests(unittest.TestCase):
    def setUp(self) -> None:
        self.shared = open_shared(Path(tempfile.mkdtemp()) / "shared.db")
        with self.shared:
            self.shared.executemany("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES (?, 't1', 'c1', ?, ?, NULL, ?, 0, 2)", [
                ("m1", "u1", "2026-06-01T00:00:00+00:00", 0),   # 数えない発言（最初の発言にしない）
                ("m2", "u1", "2026-06-02T00:00:00+00:00", 1),
                ("m3", "u1", "2026-06-03T00:00:00+00:00", 1),
            ])

    def record(self, members, roles, now):
        return record_members(self.shared, members, roles, "g1", {"u9"}, now)

    def rows(self, sql):
        return self.shared.execute(sql).fetchall()

    def test_first_record(self) -> None:
        changes = self.record(MEMBERS, ROLES, T1)
        self.assertEqual(changes, MemberChanges(members=2, roles=2, membership_recorded=True, roles_recorded=True))
        self.assertEqual(self.rows("SELECT * FROM members ORDER BY user_id"), [
            ("b1", "helper", None, 1, "2026-04-01T03:00:00+00:00", None),                     # bot も名簿には載せる
            ("u1", "ありす", "https://cdn.example/avatars/u1/ah1.png", 0,               # 名前：ニックネーム → 表示名 → ユーザー名
             "2026-04-01T03:00:00+00:00", "2026-06-02T00:00:00+00:00"),                       # 数える発言のうち最初のもの
            ("u2", "bob", "https://cdn.example/guilds/g1/users/u2/gh2.png", 0,  # サーバー用のアイコンを優先
             "2026-05-10T00:00:00+00:00", None),
        ])
        self.assertEqual(self.rows("SELECT role_id, name, position, active FROM roles ORDER BY role_id"), [("r1", "運営", 3, 1), ("r2", "1年", 1, 1)])
        self.assertEqual(self.rows("SELECT recorded_at, user_id FROM membership_snapshots ORDER BY user_id"),
                         [("2026-10-30T12:00:00+00:00", "u1"), ("2026-10-30T12:00:00+00:00", "u2")])     # bot と除外した人は入れない
        self.assertEqual(self.rows("SELECT * FROM role_snapshots ORDER BY user_id, role_id"), [
            ("2026-10-30T12:00:00+00:00", "u1", "r1"), ("2026-10-30T12:00:00+00:00", "u1", "r2"),
            ("2026-10-30T12:00:00+00:00", "u2", "r2"),
        ])

    def test_nothing_changed(self) -> None:
        self.record(MEMBERS, ROLES, T1)
        changes = self.record(MEMBERS, ROLES, T2)
        self.assertEqual(changes, MemberChanges(members=2, roles=2, membership_recorded=False, roles_recorded=False))
        self.assertEqual(self.rows("SELECT DISTINCT recorded_at FROM membership_snapshots"), [("2026-10-30T12:00:00+00:00",)])
        self.assertEqual(self.rows("SELECT DISTINCT recorded_at FROM role_snapshots"), [("2026-10-30T12:00:00+00:00",)])

    def test_changes_over_time(self) -> None:
        self.record(MEMBERS, ROLES, T1)

        # T2：r2 の名前が変わり、r3 ができ、r1 が消えた。u1 の名前が変わった。u3 が入った（ロールなし）
        roles = [{"id": "g1", "name": "@everyone", "position": 0}, {"id": "r2", "name": "1年生", "position": 1},
                 {"id": "r3", "name": "広報", "position": 2}]
        members = [member("u1", ["r2"], nick="ありすん", avatar="https://cdn.example/avatars/u1/ah1.png"), MEMBERS[1], member("u3", [], username="carol")]
        changes = self.record(members, roles, T2)
        self.assertEqual(changes, MemberChanges(members=3, roles=2, membership_recorded=True, roles_recorded=True))
        self.assertEqual(self.rows("SELECT role_id, name, position, active FROM roles ORDER BY role_id"),
                         [("r1", "運営", 3, 0), ("r2", "1年生", 1, 1), ("r3", "広報", 2, 1)])   # 消えたロールは名前を残し、active = 0
        self.assertEqual(self.rows("SELECT display_name FROM members WHERE user_id = 'u1'"), [("ありすん",)])
        self.assertEqual(self.rows("SELECT user_id, role_id FROM role_snapshots WHERE recorded_at = '2026-10-31T12:00:00+00:00' "
                                   "ORDER BY user_id, role_id"), [("u1", "r2"), ("u2", "r2")])

        # T3：u3 が抜けた。ロールの組は変わらない
        changes = self.record(members[:2], roles, T3)
        self.assertEqual(changes, MemberChanges(members=2, roles=2, membership_recorded=True, roles_recorded=False))
        self.assertEqual(self.rows("SELECT user_id FROM membership_snapshots WHERE recorded_at = '2026-11-01T12:00:00+00:00' "
                                   "ORDER BY user_id"), [("u1",), ("u2",)])
        self.assertEqual(self.rows("SELECT user_id FROM members WHERE user_id = 'u3'"), [("u3",)])   # 抜けた人も名簿に残す

    def test_unknown_role_ids_are_ignored(self) -> None:
        self.record([member("u1", ["r1", "r404", "g1"])], ROLES, T1)
        self.assertEqual(self.rows("SELECT user_id, role_id FROM role_snapshots"), [("u1", "r1")])

    def test_first_message_keeps_the_earlier_value(self) -> None:
        self.record(MEMBERS, ROLES, T1)
        with self.shared:
            self.shared.execute("DELETE FROM messages WHERE message_id = 'm2'")              # 最初の発言が消された
        self.record(MEMBERS, ROLES, T2)
        self.assertEqual(self.rows("SELECT first_message_at FROM members WHERE user_id = 'u1'"), [("2026-06-02T00:00:00+00:00",)])
        with self.shared:
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length) VALUES ('m0', 't1', 'c1', 'u2', '2026-05-20T00:00:00+00:00', NULL, 1, 0, 2)")
        self.record(MEMBERS, ROLES, T3)
        self.assertEqual(self.rows("SELECT first_message_at FROM members WHERE user_id = 'u2'"), [("2026-05-20T00:00:00+00:00",)])

    def test_no_people_means_no_snapshot(self) -> None:
        self.record(MEMBERS, ROLES, T1)
        changes = self.record([member("b1", bot=True)], ROLES, T4)                          # 取れなかったときなど
        self.assertEqual(changes, MemberChanges(members=0, roles=2, membership_recorded=False, roles_recorded=False))
        self.assertEqual(self.rows("SELECT DISTINCT recorded_at FROM membership_snapshots"), [("2026-10-30T12:00:00+00:00",)])


if __name__ == "__main__":
    unittest.main()
