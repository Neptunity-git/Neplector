"""1つの導入で複数のサーバーを読む（ADR 0035 判断1・4・5）。架空のサーバーと人で確かめる。"""

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.api import holds_role
from neplector.commands import OPTED_OUT, WRONG_GUILD, handle_command
from neplector.config import Config, ConfigError, Server, load_config
from neplector.db import open_private, open_shared
from neplector.fetch import make_fetch
from neplector.members import record_members
from neplector.purge import purge_user
from neplector.reply_reader import read_settled_replies
from neplector.serve import Worker

UTC = timezone.utc
T0 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
A, B = "100", "200"


def member(user_id, *roles, nick=None, bot=False):
    return {"user": {"id": user_id, "username": f"名前{user_id}", "bot": bot}, "nick": nick, "roles": list(roles), "joined_at": T0.isoformat()}


def role(role_id, name, position=1):
    return {"id": role_id, "name": name, "position": position}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        self.private = open_private(self.directory / "private.db")
        self.shared = open_shared(self.directory / "shared.db")

    def rows(self, sql, *values):
        return self.shared.execute(sql, values).fetchall()


class RosterTests(Base):
    def record(self, at=T0):
        record_members(self.shared, [member("u1", "ra", nick="本拠点の名前"), member("u2", "ra")], [role("ra", "member")], A, set(), at)
        record_members(self.shared, [member("u1", "rb", nick="別拠点の名前"), member("u3", "rb")], [role("rb", "member")], B, set(), at, first_server=False)

    def test_recording_both_servers_every_time_adds_nothing_new(self) -> None:   # 片方を「抜けた」と見なさない
        self.record()
        before = (self.rows("SELECT COUNT(*) FROM membership_snapshots"), self.rows("SELECT COUNT(*) FROM role_snapshots"))
        self.record(T0 + timedelta(minutes=30))
        self.record(T0 + timedelta(minutes=60))
        self.assertEqual((self.rows("SELECT COUNT(*) FROM membership_snapshots"), self.rows("SELECT COUNT(*) FROM role_snapshots")), before)

    def test_roles_of_the_other_server_stay_active(self) -> None:
        self.record()
        self.assertEqual(self.rows("SELECT role_id, active, guild_id FROM roles ORDER BY role_id"), [("ra", 1, A), ("rb", 1, B)])

    def test_a_role_removed_from_one_server_only(self) -> None:
        self.record()
        record_members(self.shared, [member("u1")], [], A, set(), T0 + timedelta(minutes=30))
        self.assertEqual(self.rows("SELECT role_id, active FROM roles ORDER BY role_id"), [("ra", 0), ("rb", 1)])

    def test_names_per_server_and_the_first_server_wins_in_members(self) -> None:
        self.record()
        self.assertEqual(self.rows("SELECT guild_id, display_name FROM member_servers WHERE user_id = 'u1' ORDER BY guild_id"),
                         [(A, "本拠点の名前"), (B, "別拠点の名前")])
        self.assertEqual(self.rows("SELECT display_name FROM members WHERE user_id = 'u1'"), [("本拠点の名前",)])
        self.assertEqual(self.rows("SELECT user_id FROM members ORDER BY user_id"), [("u1",), ("u2",), ("u3",)])

    def test_leaving_one_server_is_only_that_server(self) -> None:
        self.record()
        record_members(self.shared, [member("u3", "rb")], [role("rb", "member")], B, set(), T0 + timedelta(minutes=30), first_server=False)
        self.assertEqual(self.rows("SELECT guild_id FROM member_servers WHERE user_id = 'u1'"), [(A,)])
        self.assertEqual(self.rows("SELECT user_id, ended_at FROM membership_periods WHERE guild_id = ? ORDER BY user_id", A),
                         [("u1", None), ("u2", None)])
        self.assertEqual(self.rows("SELECT user_id, ended_at FROM membership_periods WHERE guild_id = ? ORDER BY user_id", B),
                         [("u1", (T0 + timedelta(minutes=30)).isoformat()), ("u3", None)])

    def test_role_periods_do_not_break_when_the_other_server_changes(self) -> None:
        record_members(self.shared, [member("u1", "ra")], [role("ra", "member")], A, set(), T0)
        for minutes in (10, 20):       # 別のサーバーの記録だけが増える
            record_members(self.shared, [member("u3", *(["rb"] if minutes == 10 else []) ), member("u4", "rb")], [role("rb", "member")], B, set(),
                           T0 + timedelta(minutes=minutes), first_server=False)
        self.assertEqual(self.rows("SELECT user_id, role_id, ended_at FROM role_periods WHERE role_id = 'ra'"), [("u1", "ra", None)])

    def test_purge_removes_every_server(self) -> None:
        self.record()
        purge_user(self.private, self.shared, "u1")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM member_servers WHERE user_id = 'u1'"), [(0,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM membership_snapshots WHERE user_id = 'u1'"), [(0,)])


class ApiRoleTests(Base):
    def holds(self, user):
        return holds_role(self.shared, user, "member")

    def test_member_of_either_server_can_enter(self) -> None:       # ADR 0035 判断5
        record_members(self.shared, [member("u1", "ra"), member("u2")], [role("ra", "member")], A, set(), T0)
        record_members(self.shared, [member("u3", "rb"), member("u2")], [role("rb", "member")], B, set(), T0 + timedelta(minutes=1), first_server=False)
        self.assertTrue(self.holds("u1"))                            # もう一方のサーバーの記録のほうが新しくても入れる
        self.assertTrue(self.holds("u3"))
        self.assertFalse(self.holds("u2"))

    def test_losing_the_role_closes_the_door_even_if_the_other_server_is_older(self) -> None:
        record_members(self.shared, [member("u3", "rb"), member("u4", "rb")], [role("rb", "member")], B, set(), T0, first_server=False)
        record_members(self.shared, [member("u1", "ra"), member("u2", "ra")], [role("ra", "member")], A, set(), T0)
        record_members(self.shared, [member("u1"), member("u2", "ra")], [role("ra", "member")], A, set(), T0 + timedelta(minutes=30))
        self.assertFalse(self.holds("u1"))                           # 古い記録では入れない
        self.assertTrue(self.holds("u2"))
        self.assertTrue(self.holds("u3"))

    def test_a_role_with_another_name_does_not_count(self) -> None:
        record_members(self.shared, [member("u1", "rb")], [role("rb", "Member")], B, set(), T0, first_server=False)
        self.assertFalse(self.holds("u1"))                           # 大文字は別の名前

    def test_records_made_before_the_marks_still_work(self) -> None:
        with self.shared:
            self.shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('ra', 'member', 1, 1)")
            self.shared.execute("INSERT INTO role_snapshots VALUES (?, 'u1', 'ra')", (T0.isoformat(),))
        self.assertTrue(self.holds("u1"))


class EventRoutingTests(Base):
    def worker(self):
        config = Config(guild_id=A, channel_ids=("1000000000000000000",), voice_channel_ids=("va",),
                        extra_servers=(Server(B, forum_ids=("2000000000000000000",), channel_ids=("3000000000000000000",), voice_channel_ids=("vb",)),))
        return Worker(self.private, self.shared, config, self.directory, run_cycle_job=lambda cfg, now, days: None,
                      roster_job=lambda excluded, now: None, event_users=lambda event_id: [], log=lambda text: None)

    def message(self, message_id, guild, channel, author="u1"):
        return {"id": message_id, "guild_id": guild, "channel_id": channel, "author": {"id": author}, "content": "架空", "type": 0, "timestamp": T0.isoformat()}

    def test_messages_of_both_servers_get_their_mark(self) -> None:
        worker = self.worker()
        worker.handle("MESSAGE_CREATE", self.message("m1", A, "1000000000000000000"), T0)
        worker.handle("MESSAGE_CREATE", self.message("m2", B, "3000000000000000000"), T0)
        self.assertEqual(self.rows("SELECT message_id, guild_id FROM messages ORDER BY message_id"), [("m1", A), ("m2", B)])
        self.assertEqual(self.rows("SELECT thread_id, guild_id FROM threads ORDER BY thread_id"),
                         [("1000000000000000000", A), ("3000000000000000000", B)])

    def test_a_channel_of_the_other_server_is_not_read_through_this_server(self) -> None:
        worker = self.worker()
        worker.handle("MESSAGE_CREATE", self.message("m1", A, "3000000000000000000"), T0)   # 設定と違うサーバーからの知らせ
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages"), [(0,)])

    def test_a_server_not_in_the_settings_and_direct_messages_leave_nothing(self) -> None:
        worker = self.worker()
        worker.handle("MESSAGE_CREATE", self.message("m1", "999", "1000000000000000000"), T0)
        direct = self.message("m2", A, "1000000000000000000")
        del direct["guild_id"]
        worker.handle("MESSAGE_CREATE", direct, T0)
        worker.handle("GUILD_CREATE", {"id": "999", "threads": [], "voice_states": []}, T0)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages"), [(0,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM listening_periods"), [(0,)])

    def test_leaving_voice_in_one_server_does_not_close_the_other(self) -> None:
        worker = self.worker()
        worker.handle("VOICE_STATE_UPDATE", {"guild_id": A, "user_id": "u1", "channel_id": "va"}, T0)
        worker.handle("VOICE_STATE_UPDATE", {"guild_id": B, "user_id": "u1", "channel_id": None}, T0 + timedelta(minutes=1))
        self.assertEqual(self.rows("SELECT channel_id, ended_at FROM voice_sessions"), [("va", None)])
        worker.handle("VOICE_STATE_UPDATE", {"guild_id": A, "user_id": "u1", "channel_id": None}, T0 + timedelta(minutes=2))
        self.assertEqual(self.rows("SELECT ended_at FROM voice_sessions"), [((T0 + timedelta(minutes=2)).isoformat(),)])

    def test_connecting_resyncs_voice_per_server(self) -> None:
        worker = self.worker()
        worker.handle("GUILD_CREATE", {"id": A, "voice_states": [{"user_id": "u1", "channel_id": "va"}]}, T0)
        worker.handle("GUILD_CREATE", {"id": B, "voice_states": [{"user_id": "u2", "channel_id": "vb"}]}, T0)
        self.assertEqual(self.rows("SELECT user_id, channel_id, ended_at FROM voice_sessions ORDER BY user_id"),
                         [("u1", "va", None), ("u2", "vb", None)])
        self.assertEqual(worker.resynced, {A, B})

    def test_events_ask_the_right_server(self) -> None:
        asked = []
        worker = self.worker()
        worker.guild_event_users = lambda guild, event: asked.append((guild, event)) or []
        worker.handle("GUILD_SCHEDULED_EVENT_CREATE", {"id": "e1", "guild_id": B, "scheduled_start_time": T0.isoformat(), "status": 1, "name": "架空"}, T0)
        self.assertEqual(asked, [(B, "e1")])
        self.assertEqual(self.rows("SELECT event_id, guild_id FROM scheduled_events"), [("e1", B)])


class FetchTests(Base):
    def test_every_server_is_fetched_with_its_own_id_and_old_rows_get_marks(self) -> None:
        asked = []

        class Client:
            def get_channel(self, channel_id):
                return {"name": f"ch{channel_id}", "parent_id": "cat1"}

            def get_forum_tags(self, forum_id):
                return {}

            def list_active_threads(self, guild_id):
                asked.append(guild_id)
                return []

            def list_archived_threads(self, channel_id):
                return []

            def iter_messages(self, channel_id):
                return iter(())

        with self.shared:
            self.shared.execute("INSERT INTO threads (thread_id, channel_id, created_at) VALUES ('t0', '5', ?)", (T0.isoformat(),))
            self.shared.execute("INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                                "VALUES ('old', 't0', '5', 'u1', '2026-01-01T00:00:00+00:00', 1, 0, 2)")
        config = Config(guild_id=A, channel_ids=("5",), extra_servers=(Server(B, forum_ids=("6",)),))
        make_fetch(Client(), config, T0)(self.private, self.shared, set())
        self.assertEqual(set(asked), {A, B})
        self.assertEqual(self.rows("SELECT channel_id, guild_id, category_id FROM channels ORDER BY channel_id"), [("5", A, "cat1"), ("6", B, "cat1")])
        self.assertEqual(self.rows("SELECT DISTINCT guild_id FROM threads"), [(A,)])
        self.assertEqual(self.rows("SELECT guild_id FROM messages"), [(A,)])


class CommandTests(Base):
    def test_opting_out_from_either_server_works_everywhere(self) -> None:
        with self.shared:
            self.shared.execute("INSERT INTO member_servers VALUES (?, 'u1', '架空', NULL, NULL)", (A,))
            self.shared.execute("INSERT INTO member_servers VALUES (?, 'u1', '架空', NULL, NULL)", (B,))
        self.assertEqual(handle_command("optout", B, "u1", (A, B), self.private, self.shared, T0), OPTED_OUT)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM member_servers"), [(0,)])

    def test_a_server_not_in_the_settings_is_refused(self) -> None:
        self.assertEqual(handle_command("optout", "999", "u1", (A, B), self.private, self.shared, T0), WRONG_GUILD)

    # すべてのサーバーへの登録は、test_bot.py の RegisterTests（discord.py でまるごと登録する。ADR 0046 判断6）


class ReplyTests(Base):
    def test_settled_replies_read_every_server(self) -> None:
        config = Config(guild_id=A, channel_ids=("5",), extra_servers=(Server(B, channel_ids=("6",)),))
        calls = []
        read_settled_replies(self.private, self.shared, lambda prompt: calls.append(prompt) or "{}", config, T0 - timedelta(minutes=1), set())
        from neplector.ledger import save_threads
        from neplector.models import Message, Thread
        for channel, message_id in (("5", "m1"), ("6", "m2")):
            message = Message(message_id, "u1", False, 0, "架空", T0, None, (), False)
            save_threads(self.private, self.shared, [Thread(channel, channel, "#架空", (), T0, (message,))], set(), T0)
        read_settled_replies(self.private, self.shared, lambda prompt: calls.append(prompt) or '{"messages": []}', config, T0 + timedelta(hours=3), set())
        self.assertEqual(len(calls), 2)


class MigrationTests(unittest.TestCase):
    def old_file(self) -> Path:
        path = Path(tempfile.mkdtemp()) / "shared.db"
        old = sqlite3.connect(path)
        old.executescript("""
            CREATE TABLE channels (channel_id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL);
            INSERT INTO channels VALUES ('5', 'text', '架空');
            CREATE TABLE threads (thread_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, owner_id TEXT, created_at TEXT NOT NULL, title TEXT, tags TEXT NOT NULL DEFAULT '[]');
            INSERT INTO threads VALUES ('5', '5', NULL, '2026-01-01T00:00:00+00:00', '#架空', '[]');
            CREATE TABLE messages (message_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, channel_id TEXT NOT NULL, author_id TEXT NOT NULL, created_at TEXT NOT NULL,
                reply_to_id TEXT, counted INTEGER NOT NULL, has_attachments INTEGER NOT NULL, length INTEGER NOT NULL);
            INSERT INTO messages VALUES ('m1', '5', '5', 'u1', '2026-01-01T00:00:00+00:00', NULL, 1, 0, 2);
            CREATE TABLE membership_snapshots (recorded_at TEXT NOT NULL, user_id TEXT NOT NULL, PRIMARY KEY (recorded_at, user_id));
            INSERT INTO membership_snapshots VALUES ('2026-01-01T00:00:00+00:00', 'u1');
            CREATE TABLE roles (role_id TEXT PRIMARY KEY, name TEXT NOT NULL, position INTEGER NOT NULL, active INTEGER NOT NULL);
            INSERT INTO roles VALUES ('ra', 'member', 1, 1);
            CREATE TABLE role_snapshots (recorded_at TEXT NOT NULL, user_id TEXT NOT NULL, role_id TEXT NOT NULL, PRIMARY KEY (recorded_at, user_id, role_id));
            INSERT INTO role_snapshots VALUES ('2026-01-01T00:00:00+00:00', 'u1', 'ra');
            CREATE VIEW membership_periods AS SELECT user_id FROM membership_snapshots;
            CREATE VIEW role_periods AS SELECT user_id FROM role_snapshots;
        """)
        old.commit()
        old.close()
        return path

    def test_an_old_file_keeps_its_data_and_gets_the_new_shape(self) -> None:
        path = self.old_file()
        for _ in range(2):                                           # 2回開いても同じ
            shared = open_shared(path)
            self.assertEqual(shared.execute("SELECT recorded_at, user_id, guild_id FROM membership_snapshots").fetchall(),
                             [("2026-01-01T00:00:00+00:00", "u1", "")])
            self.assertEqual(shared.execute("SELECT message_id, author_id, guild_id FROM messages").fetchall(), [("m1", "u1", None)])
            self.assertEqual(shared.execute("SELECT role_id, guild_id FROM roles").fetchall(), [("ra", None)])
            self.assertEqual(shared.execute("SELECT channel_id, guild_id, category_id FROM channels").fetchall(), [("5", None, None)])
            self.assertEqual(shared.execute("SELECT user_id, ended_at, guild_id FROM membership_periods").fetchall(), [("u1", None, "")])
            self.assertEqual(shared.execute("SELECT user_id, role_id, ended_at FROM role_periods").fetchall(), [("u1", "ra", None)])
            shared.close()

    def test_a_failure_in_the_middle_leaves_the_old_file_as_it_was(self) -> None:
        path = self.old_file()
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE membership_snapshots_old (x)")     # 途中の文を失敗させる
        old.commit()
        old.close()
        with self.assertRaises(sqlite3.OperationalError):
            open_shared(path)
        check = sqlite3.connect(path)
        self.assertEqual([row[1] for row in check.execute("PRAGMA table_info(membership_snapshots)")], ["recorded_at", "user_id"])
        self.assertEqual(check.execute("SELECT COUNT(*) FROM membership_snapshots").fetchone()[0], 1)
        self.assertIsNotNone(check.execute("SELECT 1 FROM sqlite_master WHERE name = 'membership_periods'").fetchone())
        check.close()

    def test_the_first_recording_claims_the_old_rows_without_a_new_snapshot(self) -> None:
        shared = open_shared(self.old_file())
        changes = record_members(shared, [member("u1", "ra")], [role("ra", "member")], A, set(), T0)
        self.assertFalse(changes.membership_recorded)                # 同じ顔ぶれなので、増やさない
        self.assertFalse(changes.roles_recorded)
        self.assertEqual(shared.execute("SELECT guild_id FROM membership_snapshots").fetchall(), [(A,)])
        self.assertEqual(shared.execute("SELECT guild_id FROM roles").fetchall(), [(A,)])
        self.assertTrue(holds_role(shared, "u1", "member"))
        shared.close()

    def test_other_servers_do_not_claim_old_rows(self) -> None:
        shared = open_shared(self.old_file())
        record_members(shared, [member("u9", "rb")], [role("rb", "member")], B, set(), T0, first_server=False)
        self.assertEqual(shared.execute("SELECT guild_id FROM roles WHERE role_id = 'ra'").fetchall(), [(None,)])
        self.assertEqual(shared.execute("SELECT DISTINCT guild_id FROM membership_snapshots ORDER BY guild_id").fetchall(), [("",), (B,)])
        shared.close()


class ConfigTests(unittest.TestCase):
    def load(self, text):
        path = Path(tempfile.mkdtemp()) / "neplector.toml"
        path.write_text('guild_id = "1"\nchannel_ids = ["2"]\nvoice_channel_ids = ["3"]\n' + text, encoding="utf-8")
        return load_config(path)

    def test_without_servers_it_is_one_server(self) -> None:
        config = self.load("")
        self.assertEqual(config.servers, (Server("1", (), ("2",), ("3",)),))
        self.assertEqual(config.guild_ids, ("1",))

    def test_extra_servers(self) -> None:
        config = self.load('quick_channel_ids = ["6"]\n[[servers]]\nguild_id = "4"\nforum_ids = ["5"]\nchannel_ids = ["6"]\nvoice_channel_ids = ["7"]\n')
        self.assertEqual(config.guild_ids, ("1", "4"))
        self.assertEqual(config.all_forum_ids, ("5",))
        self.assertEqual(config.all_channel_ids, ("2", "6"))
        self.assertEqual(config.server_of("4").voice_channel_ids, ("7",))
        self.assertIsNone(config.server_of("9"))

    def test_mistakes_are_refused(self) -> None:
        for text in ('[[servers]]\nforum_ids = ["5"]\n',                        # サーバーが無い
                     '[[servers]]\nguild_id = "1"\n',                           # 同じサーバー
                     '[[servers]]\nguild_id = "4"\nchannel_ids = ["2"]\n',      # 同じチャンネル
                     '[[servers]]\nguild_id = "4"\nname = "x"\n',               # 知らないキー
                     'servers = "x"\n',
                     'quick_channel_ids = ["9"]\n[[servers]]\nguild_id = "4"\n'):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                self.load(text)


if __name__ == "__main__":
    unittest.main()
