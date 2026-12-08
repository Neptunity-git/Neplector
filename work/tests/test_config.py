"""タスク 0010・0018・0020 の受け入れのテスト（Claude が書いた。実装担当は変えない）。"""

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from neplector.config import AdminSettings, ApiSettings, Config, ConfigError, ImageSettings, Service, load_config

FULL = """
guild_id = "1001"
forum_ids = ["2001", "2002"]
channel_ids = ["3001"]
utc_offset_hours = 9
cycle_minutes = [45, 15]
recheck_hour = 5
text_days = 180
settle_hours = 3
max_span_hours = 12
max_messages = 50
log_channel_id = "4001"
backup_channel_id = "4002"
backup_dir = "/srv/example-backup"
admin_ids = ["5001"]
excluded_ids = ["6001"]
excluded_ids_file = "../other/excluded.json"
voice_channel_ids = ["7001", "7002"]

[models]
read = "claude-haiku-5-5"
names = "claude-sonnet-5-5"

[[services]]
name = "service-a"
command = ["python3", "-m", "service", "update"]
hours = [22, 10]
timeout_minutes = 30

[[services]]
name = "service-b"
command = ["echo", "done"]
hours = [3]
"""


def write(text: str) -> Path:
    path = Path(tempfile.mkdtemp()) / "neplector.toml"
    path.write_text(text, encoding="utf-8")
    return path


class LoadConfigTests(unittest.TestCase):
    def test_full_file(self) -> None:
        config = load_config(write(FULL))
        self.assertEqual(config, Config(
            guild_id="1001",
            forum_ids=("2001", "2002"),
            channel_ids=("3001",),
            utc_offset_hours=9,
            cycle_minutes=(15, 45),                    # 小さい順に並べ直す
            recheck_hour=5,
            text_days=180,
            settle_hours=3,
            max_span_hours=12,
            max_messages=50,
            log_channel_id="4001",
            backup_channel_id="4002",
            backup_dir="/srv/example-backup",
            admin_ids=("5001",),
            excluded_ids=("6001",),
            excluded_ids_file="../other/excluded.json",
            voice_channel_ids=("7001", "7002"),
            read_model="claude-haiku-5-5",
            names_model="claude-sonnet-5-5",
            services=(Service("service-a", ("python3", "-m", "service", "update"), (10, 22), 30),   # 時刻は小さい順に並べ直す
                      Service("service-b", ("echo", "done"), (3,), 10)),   # 時間の上限の既定は10分
        ))
        self.assertEqual(config.tz.utcoffset(None), timedelta(hours=9))

    def test_defaults(self) -> None:
        config = load_config(write('guild_id = "1001"\nchannel_ids = ["3001"]\n'))
        self.assertEqual(config, Config(guild_id="1001", forum_ids=(), channel_ids=("3001",)))
        self.assertEqual(
            (config.utc_offset_hours, config.cycle_minutes, config.recheck_hour, config.text_days, config.log_channel_id,
             config.admin_ids, config.excluded_ids, config.excluded_ids_file, config.voice_channel_ids,
             config.read_model, config.names_model, config.services,
             config.settle_hours, config.max_span_hours, config.max_messages),
            (9, (0, 30), 4, 365, None, (), (), None, (), "claude-haiku-5-5", "claude-sonnet-5-5", (), 2, 24, 100),   # 会話の区切りは ADR 0015
        )

    def test_missing_file(self) -> None:
        path = Path(tempfile.mkdtemp()) / "none.toml"
        with self.assertRaises(ConfigError) as caught:
            load_config(path)
        self.assertIn("none.toml", str(caught.exception))

    def test_broken_toml(self) -> None:
        with self.assertRaises(ConfigError):
            load_config(write('guild_id = "1001\n'))

    def test_each_mistake_names_its_key(self) -> None:
        base = 'guild_id = "1001"\nchannel_ids = ["3001"]\n'
        cases = {
            "guild_id": 'guild_id = 1001\nchannel_ids = ["3001"]\n',              # 数で書いた
            "channel_ids": 'guild_id = "1001"\nchannel_ids = ["#general"]\n',     # 数字でない ID
            "forum_ids": 'guild_id = "1001"\n',                                    # どちらも無い
            "utc_offset_hours": base + "utc_offset_hours = 15\n",
            "update_hours": base + "update_hours = [10, 22]\n",                 # もう使わないキー（ADR 0015）
            "cycle_minutes": base + "cycle_minutes = [0, 60]\n",                 # 0〜59
            "cycle_minute": base + "cycle_minute = 40\n",                         # もう使わないキー（ADR 0029。cycle_minutes になった）
            "recheck_hour": base + "recheck_hour = 24\n",                        # 0〜23
            "voice_channel_ids": base + "voice_channel_ids = [7001]\n",
            "excluded_ids_file": base + 'excluded_ids_file = ""\n',
            "text_days": base + "text_days = 400\n",
            "settle_hours": base + "settle_hours = 0\n",                          # 1〜24
            "max_span_hours": base + "max_span_hours = 200\n",                    # 1〜168
            "max_messages": base + "max_messages = 5\n",                          # 10〜1000
            "log_channel_id": base + 'log_channel_id = ""\n',
            "backup_channel_id": base + "backup_channel_id = 4002\n",
            "backup_dir": base + 'backup_dir = ""\n',
            "admin_ids": base + "admin_ids = [5001]\n",
            "models.read": base + '[models]\nread = ""\n',
            "after_cycle": base + '[[after_cycle]]\nname = "a"\ncommand = ["echo"]\n',            # もう使わないキー（services になった）
            "services.command": base + '[[services]]\nname = "a"\ncommand = []\nhours = [1]\n',
            "services.name": base + '[[services]]\ncommand = ["echo"]\nhours = [1]\n',                        # 名前が無い
            "services.hours": base + '[[services]]\nname = "a"\ncommand = ["echo"]\n',                       # 時刻が無い
            "services.timeout_minutes": base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [1]\ntimeout_minutes = 0\n',
            "timeout": base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [1]\ntimeout = 5\n',     # 中の知らないキー
            "gild_id": base + 'gild_id = "1"\n',                                   # 知らないキー
        }
        for key, text in cases.items():
            with self.subTest(key=key):
                with self.assertRaises(ConfigError) as caught:
                    load_config(write(text))
                self.assertIn(key, str(caught.exception))

    def test_more_bad_values(self) -> None:
        base = 'guild_id = "1001"\nchannel_ids = ["3001"]\n'
        for text in (
            base + "utc_offset_hours = true\n",      # 真偽は数ではない
            base + "cycle_minutes = [-1]\n",
            base + "cycle_minutes = [1.5]\n",
            base + "cycle_minutes = []\n",                    # 空
            base + "cycle_minutes = 30\n",                    # 配列でない
            base + "cycle_minutes = [0, 0]\n",                # 重なり
            base + "cycle_minutes = [true]\n",                # 真偽は数ではない
            base + "recheck_hour = true\n",
            base + "excluded_ids_file = 5\n",
            base + 'voice_channel_ids = "7001"\n',
            base + "text_days = 0\n",
            base + "settle_hours = 25\n",
            base + "max_span_hours = 0\n",
            base + "max_messages = 1001\n",
            base + "settle_hours = 1.5\n",                     # 整数だけ
            base + 'models = "x"\n',
            base + '[[services]]\nname = "a"\ncommand = ["echo", 1]\nhours = [1]\n',
            base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [1]\n[[services]]\nname = "a"\ncommand = ["ls"]\nhours = [2]\n',   # 名前の重なり
            base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [1]\ntimeout_minutes = 121\n',
            base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = []\n',          # 時刻が空
            base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [24]\n',        # 範囲の外
            base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [1, 1]\n',      # 重なり
            base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [true]\n',      # 真偽は数ではない
            base + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = 1\n',           # 配列でない
        ):
            with self.subTest(text=text):
                with self.assertRaises(ConfigError):
                    load_config(write(text))


class ApiConfigTests(unittest.TestCase):                           # ADR 0031・0032・0033
    base = 'guild_id = "1001"\nchannel_ids = ["3001"]\n'

    def test_port_and_role(self) -> None:
        config = load_config(write(self.base + '[api]\nport = 9000\nrole = "member"\n'))
        self.assertEqual(config.api, ApiSettings(9000, "member"))

    def test_no_api_section(self) -> None:
        config = load_config(write(self.base))
        self.assertEqual(config.api, ApiSettings())
        self.assertEqual((config.api.port, config.api.role), (8787, ""))   # ロールが無ければ、誰も入れない

    def test_mistakes(self) -> None:
        for text in (
            "[api]\nport = 80\n",                                           # 1024 未満
            "[api]\nhost = \"0.0.0.0\"\n",                                  # 外に開く設定は無い
            "[[api.people]]\nuser_id = \"11\"\n",                           # 人ごとの許可は、やめた（0033）
            "[api]\nrole = 5\n",
            "[api]\nrole = \"  \"\n",
            "api = 1\n",
        ):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                load_config(write(self.base + text))


class AdminConfigTests(unittest.TestCase):                          # ADR 0054
    base = 'guild_id = "1001"\nchannel_ids = ["3001"]\n'

    def test_values(self) -> None:
        config = load_config(write(self.base + '[admin]\ntailscale_login = "owner@example.com"\norigin = "https://host.example.ts.net/"\n'
                                   'services = ["neplector", "neplector-api"]\n'))
        self.assertEqual(config.admin, AdminSettings(8788, "owner@example.com", "https://host.example.ts.net", ("neplector", "neplector-api")))
        self.assertEqual(config.admin.rp_id, "host.example.ts.net")

    def test_no_admin_section_lets_nobody_in(self) -> None:
        config = load_config(write(self.base))
        self.assertEqual((config.admin.tailscale_login, config.admin.origin), ("", ""))

    def test_mistakes(self) -> None:
        for text in (
            "[admin]\nport = 8787\n",                                       # API と同じ入り口は使わない
            "[admin]\norigin = \"http://host.example.ts.net\"\n",           # https だけ
            "[admin]\norigin = \"https://host.example.ts.net/admin\"\n",    # 道は付けない
            "[admin]\ntailscale_login = \" owner@example.com\"\n",
            "[admin]\nservices = [\"neplector; reboot\"]\n",
            "[admin]\nhost = \"0.0.0.0\"\n",                                # 外に開く設定は無い
            "admin = 1\n",
        ):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                load_config(write(self.base + text))


class ImageConfigTests(unittest.TestCase):                          # ADR 0063 判断3
    base = 'guild_id = "1001"\nchannel_ids = ["3001"]\n'

    def test_values(self) -> None:
        config = load_config(write(self.base + '[images]\nworker_url = "http://192.0.2.10:8100/"\ntext_model = "ocr-x"\n'
                                   'describe_model = "vision-y"\ntimeout_seconds = 120\nread_from = 2027-03-10\n'))
        self.assertEqual(config.images, ImageSettings("http://192.0.2.10:8100", "ocr-x", "vision-y", 120, date(2027, 3, 10)))

    def test_no_images_section_reads_no_images(self) -> None:
        config = load_config(write(self.base))
        self.assertEqual(config.images, ImageSettings("", "paddleocr", "qwen3.5:4b", 600))

    def test_mistakes(self) -> None:
        for text in (
            "[images]\nworker_url = \"192.0.2.10:8100\"\n",                 # http:// が無い
            "[images]\nworker_url = \" http://192.0.2.10:8100\"\n",
            "[images]\nworker_url = 8100\n",
            "[images]\ntext_model = \"\"\n",
            "[images]\ndescribe_model = 4\n",
            "[images]\ntimeout_seconds = 5\n",
            "[images]\nnum_thread = 4\n",                                   # 箱の都合は受付の設定に書く
            "[images]\nworker_url = \"http://192.0.2.10:8100\"\n",          # read_from が無い
            "[images]\nread_from = \"2027-03-10\"\n",                      # 日付でなく文字列
            "[images]\nread_from = 2027-03-10T00:00:00\n",                 # 日時でなく日付で書く
            "images = 1\n",
        ):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                load_config(write(self.base + text))


if __name__ == "__main__":
    unittest.main()
