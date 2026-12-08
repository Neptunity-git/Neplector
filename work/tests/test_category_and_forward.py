"""カテゴリごとに読む・転送の中身（ADR 0040）。架空のデータだけを使う。"""

import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from neplector.api import Api
from neplector.api_guard import alerts_path
from neplector.api_keys import create_key, keys_path
from neplector.category_reading import ROLES_KEY, reconcile, with_auto_channels
from neplector.config import ApiSettings, Config, ConfigError, load_config
from neplector.db import open_private, open_shared
from neplector.discord_requests import DiscordError
from neplector.fetch import make_fetch
from neplector.gateway_events import handle_event
from neplector.ledger import UNKNOWN_USER, save_threads
from neplector.models import Thread, parse_message
from neplector.private_state import expire_texts, get_state, set_state
from neplector.purge import delete_messages, purge_user
from neplector.serve import Worker

NOW = datetime(2026, 11, 10, 3, 0, tzinfo=timezone.utc)
VIEW = 1 << 10
ROLES = [{"id": "1", "name": "@everyone", "permissions": str(VIEW)}, {"id": "2", "name": "member", "permissions": "0"}]
HIDDEN = [{"id": "1", "deny": str(VIEW), "allow": "0"}]


def channel(channel_id, parent="90", kind=0, overwrites=(), name=None, **extra):
    return {"id": channel_id, "guild_id": "1", "type": kind, "parent_id": parent, "name": name or f"架空{channel_id}",
            "permission_overwrites": list(overwrites), **extra}


class Client:
    def __init__(self, channels, roles=ROLES):
        self.channels, self.roles, self.asked = {item["id"]: item for item in channels}, roles, []

    def list_roles(self, guild_id): return self.roles
    def list_guild_channels(self, guild_id): return list(self.channels.values())

    def get_channel(self, channel_id):
        if channel_id in self.channels:
            return self.channels[channel_id]
        if channel_id == "90":
            return {"name": "架空カテゴリ", "position": 1}
        raise DiscordError(404, {"code": 10003})

    def get_forum_tags(self, forum_id): return {}

    def iter_messages(self, channel_id):
        self.asked.append(channel_id)
        return [{"id": f"{channel_id}{n}", "channel_id": channel_id, "author": {"id": "u1"}, "type": 0, "content": "架空",
                 "timestamp": when, "attachments": []} for n, when in enumerate(("2026-11-10T00:00:00+00:00", "2026-03-20T00:00:00+00:00"))]

    def list_active_threads(self, guild_id): return []
    def list_archived_threads(self, channel_id): return []


CONFIG = Config(guild_id="1", channel_ids=("10",), category_ids=("90",), api=ApiSettings(role="member"))


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        self.private = open_private(self.data / "private.db")
        self.shared = open_shared(self.data / "shared.db")
        self.addCleanup(self.private.close)
        self.addCleanup(self.shared.close)
        self.told = []

    def rows(self, sql, *args):
        return self.shared.execute(sql, args).fetchall()

    def auto(self):
        return [row[0] for row in self.private.execute("SELECT channel_id FROM auto_channels ORDER BY channel_id")]

    def reconcile(self, channels, config=CONFIG, roles=ROLES):
        return reconcile(Client(channels, roles), self.private, self.shared, config, NOW, lambda text: None, self.told.append)


class ReconcileTests(Base):
    def test_every_readable_channel_in_the_category_is_read(self):
        result = self.reconcile([channel("10"), channel("11"), channel("12", kind=15), channel("13", kind=5), channel("14", kind=16)])
        self.assertEqual(self.auto(), ["11", "12", "13", "14"])
        self.assertEqual(set(result.channel_ids), {"10", "11", "13"})
        self.assertEqual(set(result.forum_ids), {"12", "14"})

    def test_what_is_not_read(self):
        config = Config(guild_id="1", channel_ids=("10",), category_ids=("90",), api=ApiSettings(role="member"),
                        exclude_channel_ids=("15",), log_channel_id="16", backup_channel_id="17")
        self.reconcile([channel("11", parent="99"),                  # ほかのカテゴリ
                        channel("12", parent=None),                  # カテゴリ無し
                        channel("13", kind=2),                       # ボイス
                        channel("14", overwrites=HIDDEN),            # member に見えない
                        channel("15"), channel("16"), channel("17")], config)
        self.assertEqual(self.auto(), [])

    def test_a_channel_open_only_to_the_role_is_read(self):
        overwrites = [HIDDEN[0], {"id": "2", "deny": "0", "allow": str(VIEW)}]
        self.reconcile([channel("11", overwrites=overwrites)])
        self.assertEqual(self.auto(), ["11"])

    def test_nothing_is_read_when_visibility_cannot_be_checked(self):
        self.reconcile([channel("11")], roles=[ROLES[0]])            # そのサーバーに member がまだ無い
        self.assertEqual(self.auto(), [])
        self.reconcile([channel("11")], Config(guild_id="1", channel_ids=("10",), category_ids=("90",)))   # 設定にロールが無い
        self.assertEqual(self.auto(), [])

    def test_starting_is_recorded_and_told_once(self):
        self.reconcile([channel("11", kind=15, available_tags=[{"id": "t1", "name": "タグ"}])])
        self.reconcile([channel("11", kind=15, available_tags=[{"id": "t1", "name": "タグ"}])])
        self.assertEqual(self.rows("SELECT channel_id, kind, name, category_id, reading FROM channels"), [("11", "forum", "架空11", "90", 1)])
        self.assertEqual(self.rows("SELECT name FROM forum_tags"), [("タグ",)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM changes WHERE kind = 'channel.create'"), [(1,)])
        self.assertEqual(len(self.told), 1)

    def test_a_channel_that_becomes_hidden_stops_and_keeps_its_records(self):
        self.reconcile([channel("11")])
        save_threads(self.private, self.shared, [Thread("11", "11", "#架空", (), NOW, (parse_message(raw()),))], set(), NOW)
        self.reconcile([channel("11", overwrites=HIDDEN)])
        self.assertEqual(self.auto(), [])
        self.assertEqual(self.rows("SELECT reading FROM channels WHERE channel_id = '11'"), [(0,)])
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [("1",)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM changes WHERE kind = 'channel.stop'"), [(1,)])
        self.assertEqual(len(self.told), 2)

    def test_moving_out_of_the_category_stops(self):
        self.reconcile([channel("11")])
        self.reconcile([channel("11", parent="99")])
        self.assertEqual(self.auto(), [])

    def test_coming_back_starts_again(self):
        self.reconcile([channel("11")])
        self.reconcile([channel("11", overwrites=HIDDEN)])
        self.reconcile([channel("11")])
        self.assertEqual(self.auto(), ["11"])
        self.assertEqual(self.rows("SELECT reading FROM channels"), [(1,)])

    def test_an_unreadable_server_keeps_the_list(self):
        self.reconcile([channel("11")])

        class Broken(Client):
            def list_guild_channels(self, guild_id):
                raise DiscordError(403, {"code": 50001})
        reconcile(Broken([]), self.private, self.shared, CONFIG, NOW, lambda text: None, None)
        self.assertEqual(self.auto(), ["11"])

    def test_no_categories_changes_nothing_and_asks_nothing(self):
        config = Config(guild_id="1", channel_ids=("10",))

        class NoCalls:
            pass
        self.assertIs(reconcile(NoCalls(), self.private, self.shared, config, NOW, lambda text: None, None), config)

    def test_each_server_has_its_own_channels(self):
        from neplector.config import Server
        config = Config(guild_id="1", channel_ids=("10",), category_ids=("90",), api=ApiSettings(role="member"),
                        extra_servers=(Server("2", category_ids=("80",)),))
        with self.private:
            self.private.execute("INSERT INTO auto_channels (channel_id, guild_id, kind, since) VALUES ('11', '1', 'text', 'x'), ('21', '2', 'forum', 'x')")
        grown = with_auto_channels(config, self.private)
        self.assertEqual(grown.server_of("1").channel_ids, ("10", "11"))
        self.assertEqual(grown.server_of("2").forum_ids, ("21",))


def raw(message_id="1", channel_id="11", **extra):
    return {"id": message_id, "channel_id": channel_id, "guild_id": "1", "author": {"id": "u1", "username": "架空"}, "type": 0,
            "content": "架空の発言", "timestamp": "2026-11-09T00:00:00+00:00", "attachments": [], **extra}


class FetchTests(Base):
    def fetch(self, client):
        make_fetch(client, CONFIG, NOW, recheck_days=1, log=lambda text: None, tell=self.told.append)(self.private, self.shared, set())

    def test_a_new_channel_is_fetched_from_the_beginning_once(self):
        client = Client([channel("10"), channel("11")])
        self.fetch(client)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages WHERE channel_id = '11'"), [(2,)])      # 3月の発言も
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages WHERE channel_id = '10'"), [(1,)])      # 前から読むものは、ふだんの範囲
        self.fetch(client)
        self.assertEqual(self.private.execute("SELECT fetched_whole FROM auto_channels").fetchall(), [(1,)])

    def test_old_messages_of_a_whole_fetch_are_not_seen_as_deleted_later(self):
        client = Client([channel("11")])
        self.fetch(client)
        self.fetch(client)                                                                                 # 次はふだんの範囲
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages WHERE channel_id = '11'"), [(2,)])

    def test_the_category_name_is_recorded(self):
        self.fetch(Client([channel("11")]))
        self.assertEqual(self.rows("SELECT category_id, name FROM categories"), [("90", "架空カテゴリ")])


class LiveTests(Base):
    def worker(self):
        return Worker(self.private, self.shared, CONFIG, self.data, run_cycle_job=lambda cfg, now, days: None, roster_job=lambda excluded, now: None,
                      event_users=lambda event_id: [], log=lambda text: None)

    def remember_roles(self):
        set_state(self.private, ROLES_KEY.format("1"), json.dumps(ROLES))

    def test_a_new_channel_is_read_from_its_first_message(self):
        self.remember_roles()
        worker = self.worker()
        worker.handle("CHANNEL_CREATE", channel("11"), NOW)
        worker.handle("MESSAGE_CREATE", raw(), NOW)
        self.assertEqual(self.auto(), ["11"])
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [("1",)])
        self.assertEqual(self.rows("SELECT name FROM channels"), [("架空11",)])                            # 名前もすぐ分かる
        self.assertEqual(self.rows("SELECT COUNT(*) FROM changes WHERE kind = 'channel.create'"), [(1,)])

    def test_a_forum_thread_in_a_new_forum_is_read(self):
        self.remember_roles()
        worker = self.worker()
        worker.handle("CHANNEL_CREATE", channel("12", kind=15), NOW)
        worker.handle("THREAD_CREATE", {"id": "31", "guild_id": "1", "parent_id": "12", "name": "架空", "type": 11, "owner_id": "u1"}, NOW)
        worker.handle("MESSAGE_CREATE", raw("2", channel_id="31"), NOW)
        self.assertEqual(self.rows("SELECT message_id, channel_id FROM messages"), [("2", "12")])

    def test_a_hidden_new_channel_leaves_nothing(self):
        self.remember_roles()
        worker = self.worker()
        worker.handle("CHANNEL_CREATE", channel("11", overwrites=HIDDEN), NOW)
        worker.handle("MESSAGE_CREATE", raw(), NOW)
        self.assertEqual(self.auto(), [])
        self.assertEqual(self.rows("SELECT * FROM messages"), [])
        self.assertEqual(self.rows("SELECT * FROM channels"), [])

    def test_hiding_stops_right_away(self):
        self.remember_roles()
        worker = self.worker()
        worker.handle("CHANNEL_CREATE", channel("11"), NOW)
        worker.handle("CHANNEL_UPDATE", channel("11", overwrites=HIDDEN), NOW)
        worker.handle("MESSAGE_CREATE", raw(), NOW)
        self.assertEqual(self.auto(), [])
        self.assertEqual(self.rows("SELECT * FROM messages"), [])

    def test_moving_into_the_category_starts(self):
        self.remember_roles()
        worker = self.worker()
        worker.handle("CHANNEL_UPDATE", channel("11", parent="99"), NOW)
        self.assertEqual(self.auto(), [])
        worker.handle("CHANNEL_UPDATE", channel("11"), NOW)
        self.assertEqual(self.auto(), ["11"])

    def test_without_the_saved_roles_it_waits_for_the_next_cycle(self):      # 確かめられないあいだは読まない
        worker = self.worker()
        worker.handle("CHANNEL_CREATE", channel("11"), NOW)
        self.assertEqual(self.auto(), [])

    def test_deleting_forgets_it(self):
        self.remember_roles()
        worker = self.worker()
        worker.handle("CHANNEL_CREATE", channel("11"), NOW)
        worker.handle("MESSAGE_CREATE", raw(), NOW)
        worker.handle("CHANNEL_DELETE", channel("11"), NOW)
        self.assertEqual(self.auto(), [])
        self.assertEqual(self.rows("SELECT * FROM messages") + self.rows("SELECT * FROM channels"), [])


class ConfigTests(unittest.TestCase):
    def load(self, text):
        path = Path(tempfile.mkdtemp()) / "neplector.toml"
        path.write_text(text, encoding="utf-8")
        return load_config(path)

    def test_values(self):
        config = self.load('guild_id = "1"\ncategory_ids = ["90"]\nexclude_channel_ids = ["15"]\n[[servers]]\nguild_id = "2"\ncategory_ids = ["80"]\n')
        self.assertEqual(config.servers[0].category_ids, ("90",))
        self.assertEqual(config.server_of("2").category_ids, ("80",))
        self.assertEqual(config.exclude_channel_ids, ("15",))

    def test_something_to_read_is_still_required(self):
        with self.assertRaises(ConfigError):
            self.load('guild_id = "1"\n')

    def test_ids_must_be_strings(self):
        with self.assertRaises(ConfigError):
            self.load('guild_id = "1"\ncategory_ids = [90]\n')


class ForwardBase(Base):
    def setUp(self):
        super().setUp()
        with self.shared:
            self.shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            self.shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', 'k1', 'r1')")
        self.key, _ = create_key(keys_path(self.data), "k1", "架空")

    def event(self, kind, data, excluded=frozenset()):
        handle_event(self.private, self.shared, kind, {"guild_id": "1", **data}, NOW, guild_id="1", tracked=set(), excluded=set(excluded),
                     last_alive=None, event_users=lambda event_id: [], channel_ids=("11",), forum_ids=())

    def forward(self, message_id="1", source="m9", text="架空の転送の中身 <@9>", **extra):
        self.event("MESSAGE_CREATE", raw(message_id, content="", message_reference={"type": 1, "message_id": source, "channel_id": "c9", "guild_id": "g9"},
                                         message_snapshots=[{"message": {
                                             "content": text, "timestamp": "2026-11-01T00:00:00+00:00",
                                             "attachments": [{"id": "a1", "filename": "SPOILER_元.png", "content_type": "image/png", "size": 5, "url": "https://x/a1"}],
                                             "sticker_items": [{"id": "s1", "name": "架空"}]}}], **extra), **{})

    def api(self, opened=True, texts=1000):
        settings = ApiSettings(role="member", bodies_from=date(2026, 1, 1) if opened else None, hourly_text_alert=texts)
        return Api(Config(guild_id="1", channel_ids=("11",), api=settings), self.data)

    def get(self, api, path):
        return api.handle(path, f"Bearer {self.key}", NOW)


class ForwardTests(ForwardBase):
    def test_the_contents_are_kept(self):
        self.forward()
        self.assertEqual(self.rows("SELECT content FROM forward_texts"), [("架空の転送の中身 <@9>",)])
        self.assertEqual(self.rows("SELECT source_message_id, source_created_at FROM forwards"), [("m9", "2026-11-01T00:00:00+00:00")])
        self.assertEqual(self.rows("SELECT attachment_id, spoiler, from_forward FROM attachment_files"), [("a1", 1, 1)])
        self.assertEqual(self.rows("SELECT sticker_id FROM message_stickers"), [("s1",)])

    def test_it_is_not_treated_as_the_forwarders_own_words(self):
        self.forward()
        self.assertEqual(self.rows("SELECT length, has_attachments, counted FROM messages"), [(0, 0, 1)])  # AI は読まない（length が 0）
        self.assertEqual(self.rows("SELECT * FROM texts"), [])
        self.assertEqual(self.rows("SELECT * FROM attachments"), [])

    def test_given_only_after_the_bodies_are_open(self):
        self.forward()
        body = self.get(self.api(opened=False), "/v1/messages?ids=1")[1]
        self.assertIsNone(body["messages"][0]["forward"]["content"])
        self.assertNotIn("架空の転送の中身", json.dumps(body, ensure_ascii=False))
        body = self.get(self.api(), "/v1/messages?ids=1")[1]
        self.assertEqual(body["messages"][0]["forward"]["content"], "架空の転送の中身 <@9>")
        self.assertEqual(body["messages"][0]["forward"]["source_channel_id"], "c9")

    def test_not_available_as_a_table(self):
        api = self.api()
        self.assertNotIn("forward_texts", self.get(api, "/v1/meta")[1]["tables"])
        self.assertEqual(self.get(api, "/v1/tables/forward_texts")[0], 404)

    def test_counted_as_text(self):
        self.forward()
        api = self.api(texts=1)
        self.get(api, "/v1/messages?ids=1")
        self.assertFalse(alerts_path(self.data).exists())
        self.assertEqual(self.get(api, "/v1/messages?ids=1")[0], 200)
        self.assertTrue(alerts_path(self.data).exists())

    def test_a_bots_forward_keeps_no_text_and_an_excluded_persons_leaves_nothing(self):
        self.event("MESSAGE_CREATE", raw("2", author={"id": "b1", "bot": True}, content="", message_reference={"type": 1}, message_snapshots=[{"message": {"content": "架空"}}]))
        self.assertEqual(self.rows("SELECT * FROM forward_texts"), [])
        self.event("MESSAGE_CREATE", raw("3", author={"id": "u9"}, content="", message_reference={"type": 1}, message_snapshots=[{"message": {"content": "架空"}}]), excluded={"u9"})
        self.assertEqual(self.rows("SELECT * FROM forward_texts"), [])

    def test_mentions_of_excluded_people_are_hidden(self):
        self.event("MESSAGE_CREATE", raw(content="", message_reference={"type": 1}, message_snapshots=[{"message": {"content": "<@9> 架空"}}]), excluded={"9"})
        self.assertEqual(self.rows("SELECT content FROM forward_texts"), [(f"{UNKNOWN_USER} 架空",)])
        self.event("MESSAGE_CREATE", raw("2", content="", message_reference={"type": 1}, message_snapshots=[{"message": {"content": "<@8> 架空"}}]))
        purge_user(self.private, self.shared, "8")
        self.assertIn((f"{UNKNOWN_USER} 架空",), self.rows("SELECT content FROM forward_texts WHERE message_id = '2'"))

    def test_deleting_the_forward_removes_its_contents(self):
        self.forward()
        delete_messages(self.private, self.shared, ["1"])
        self.assertEqual(self.rows("SELECT * FROM forward_texts") + self.rows("SELECT * FROM forwards") + self.rows("SELECT * FROM attachment_files"), [])

    def test_expiring_takes_it_after_a_year(self):
        self.forward()
        expire_texts(self.shared, datetime(2028, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(self.rows("SELECT * FROM forward_texts"), [])
        self.assertEqual(self.rows("SELECT source_message_id FROM forwards"), [("m9",)])                   # 本文の無い事実は残る

    def test_when_the_original_author_opts_out_the_contents_go(self):
        self.event("MESSAGE_CREATE", raw("m9", author={"id": "u5"}))                                        # 外れる人の元の発言
        self.forward("1", source="m9")
        purge_user(self.private, self.shared, "u5")
        self.assertEqual(self.rows("SELECT * FROM forward_texts"), [])
        self.assertEqual(self.rows("SELECT * FROM attachment_files WHERE from_forward = 1"), [])
        self.assertEqual(self.rows("SELECT message_id FROM messages"), [("1",)])                            # 転送した事実は、転送した人のもの

    def test_another_persons_forward_is_untouched_when_someone_else_opts_out(self):
        self.forward("1", source="m8")
        purge_user(self.private, self.shared, "u5")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM forward_texts"), [(1,)])

    def test_a_normal_reply_has_no_forward_contents(self):
        self.event("MESSAGE_CREATE", raw(message_reference={"message_id": "0"}))
        self.assertEqual(self.rows("SELECT * FROM forward_texts") + self.rows("SELECT * FROM forwards"), [])


class CliStateTests(Base):
    def test_told_key_is_kept_between_runs(self):
        self.reconcile([channel("11")])
        self.assertEqual(json.loads(get_state(self.private, "category.told")), ["11"])


if __name__ == "__main__":
    unittest.main()
