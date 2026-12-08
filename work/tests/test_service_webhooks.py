"""サービスの Webhook の発言を、名前の末尾の <ID> の人の発言として扱う（ADR 0061）。会話はすべて架空。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector import db
from neplector.cli import main
from neplector.config import ConfigError, load_config
from neplector.ledger import import_webhook_authors, save_threads
from neplector.models import Thread, parse_message, service_webhook_author

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
HOOK = "900000000000000001"
OTHER_HOOK = "900000000000000002"
ALICE = "100000000000000001"
BOB = "100000000000000002"
M1 = "200000000000000009"


def webhook_raw(message_id: str, username: str, webhook_id: str = HOOK, content: str = "今日は晴れ") -> dict:
    return {"id": message_id, "channel_id": "t1", "type": 0, "content": content, "timestamp": "2026-11-21T03:00:00+00:00",
            "webhook_id": webhook_id, "author": {"id": webhook_id, "username": username, "bot": True}}


def thread_of(*raws: dict) -> Thread:
    return Thread(id="t1", parent_id="f1", title="times", tags=(), created_at=NOW, messages=tuple(parse_message(raw) for raw in raws))


class AttributeTests(unittest.TestCase):
    def test_suffix_id_becomes_author(self) -> None:
        message = service_webhook_author(parse_message(webhook_raw(M1, f"ありす<{ALICE}>")), {HOOK})
        self.assertEqual((message.author_id, message.author_is_bot, message.author_name), (ALICE, False, "ありす"))
        self.assertEqual(message.webhook_id, HOOK)   # 流し直さない目印は残す

    def test_unregistered_webhook_is_not_read(self) -> None:
        message = service_webhook_author(parse_message(webhook_raw(M1, f"ありす<{ALICE}>", OTHER_HOOK)), {HOOK})
        self.assertTrue(message.author_is_bot)
        self.assertEqual(message.author_id, OTHER_HOOK)

    def test_only_the_end_counts(self) -> None:
        wide = ALICE.translate(str.maketrans("0123456789", "０１２３４５６７８９"))
        for name in ("SERVICE", f"<{ALICE}>ありす", f"ありす<{ALICE}> ", f"ありす<{ALICE}>\n", "ありす<12345>", f"ありす<{wide}>"):
            with self.subTest(name=name):
                self.assertTrue(service_webhook_author(parse_message(webhook_raw(M1, name)), {HOOK}).author_is_bot)

    def test_impersonation_in_display_name_loses_to_suffix(self) -> None:
        message = service_webhook_author(parse_message(webhook_raw(M1, f"<{BOB}><{ALICE}>")), {HOOK})
        self.assertEqual(message.author_id, ALICE)

    def test_known_list_for_old_messages(self) -> None:
        message = service_webhook_author(parse_message(webhook_raw(M1, "ありす")), {HOOK}, {M1: ALICE})
        self.assertEqual((message.author_id, message.author_is_bot), (ALICE, False))


class SaveTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.private = db.open_private(self.dir / "private.db")
        self.shared = db.open_shared(self.dir / "shared.db")

    def tearDown(self) -> None:
        self.private.close()
        self.shared.close()
        self._tmp.cleanup()

    def row(self, message_id: str):
        return self.shared.execute("SELECT author_id, counted, webhook_id FROM messages WHERE message_id = ?", (message_id,)).fetchone()

    def text(self, message_id: str):
        return self.shared.execute("SELECT content FROM texts WHERE message_id = ?", (message_id,)).fetchone()

    def test_counted_as_the_person(self) -> None:
        save_threads(self.private, self.shared, [thread_of(webhook_raw(M1, f"ありす<{ALICE}>"))], set(), NOW, service_webhooks=(HOOK,))
        self.assertEqual(self.row(M1), (ALICE, 1, HOOK))
        self.assertEqual(self.text(M1), ("今日は晴れ",))

    def test_without_setting_stays_bot(self) -> None:
        save_threads(self.private, self.shared, [thread_of(webhook_raw(M1, f"ありす<{ALICE}>"))], set(), NOW)
        self.assertEqual(self.row(M1), (HOOK, 0, HOOK))
        self.assertIsNone(self.text(M1))

    def test_excluded_person_leaves_nothing(self) -> None:
        save_threads(self.private, self.shared, [thread_of(webhook_raw(M1, f"ありす<{ALICE}>"))], {ALICE}, NOW, service_webhooks=(HOOK,))
        self.assertIsNone(self.row(M1))

    def test_old_bot_row_of_excluded_person_is_removed(self) -> None:
        save_threads(self.private, self.shared, [thread_of(webhook_raw(M1, "ありす"))], {ALICE}, NOW, service_webhooks=(HOOK,))
        self.assertEqual(self.row(M1), (HOOK, 0, HOOK))
        import_webhook_authors(self.private, [(M1, ALICE)])
        save_threads(self.private, self.shared, [thread_of(webhook_raw(M1, "ありす"))], {ALICE}, NOW, service_webhooks=(HOOK,))
        self.assertIsNone(self.row(M1))

    def test_imported_list_fixes_old_message_on_next_fetch(self) -> None:
        save_threads(self.private, self.shared, [thread_of(webhook_raw(M1, "ありす"))], set(), NOW, service_webhooks=(HOOK,))
        self.assertEqual(self.row(M1), (HOOK, 0, HOOK))
        import_webhook_authors(self.private, [(M1, ALICE)])
        save_threads(self.private, self.shared, [thread_of(webhook_raw(M1, "ありす"))], set(), NOW, service_webhooks=(HOOK,))
        self.assertEqual(self.row(M1), (ALICE, 1, HOOK))
        self.assertEqual(self.text(M1), ("今日は晴れ",))

    def test_import_rejects_non_digits(self) -> None:
        with self.assertRaises(ValueError):
            import_webhook_authors(self.private, [(M1, "ありす")])


class ConfigTests(unittest.TestCase):
    def write(self, text: str) -> Path:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        path = Path(self._tmp.name) / "neplector.toml"
        path.write_text('guild_id = "1001"\nchannel_ids = ["3001"]\n' + text, encoding="utf-8")
        return path

    def test_default_empty(self) -> None:
        self.assertEqual(load_config(self.write("")).service_webhook_ids, ())

    def test_ids(self) -> None:
        self.assertEqual(load_config(self.write(f'service_webhook_ids = ["{HOOK}"]\n')).service_webhook_ids, (HOOK,))

    def test_bad_value(self) -> None:
        with self.assertRaises(ConfigError):
            load_config(self.write(f'service_webhook_ids = [{HOOK}]\n'))


class CliTests(unittest.TestCase):
    def test_import_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv = Path(tmp) / "list.csv"
            csv.write_text(f"message_id,thread_id,discord_user_id,written_at\n200000000000000001,t1,{ALICE},2026-11-20T10:00:00+09:00\n",
                           encoding="utf-8")
            self.assertEqual(main(["--data", tmp, "webhook-authors", str(csv)]), 0)
            private = db.open_private(Path(tmp) / "private.db")
            try:
                self.assertEqual(private.execute("SELECT message_id, user_id FROM webhook_authors").fetchall(), [("200000000000000001", ALICE)])
            finally:
                private.close()

    def test_missing_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv = Path(tmp) / "list.csv"
            csv.write_text("id,user\n1,2\n", encoding="utf-8")
            self.assertEqual(main(["--data", tmp, "webhook-authors", str(csv)]), 2)


if __name__ == "__main__":
    unittest.main()
