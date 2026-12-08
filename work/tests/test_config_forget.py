"""タスク 0027 の受け入れのテスト（Claude が書いた。実装担当は変えない）。サービスの「忘れるコマンド」の設定（ADR 0019 判断4）。"""

import tempfile
import unittest
from pathlib import Path

from neplector.config import ConfigError, Service, load_config

BASE = 'guild_id = "1001"\nchannel_ids = ["3001"]\n'


def write(text: str) -> Path:
    path = Path(tempfile.mkdtemp()) / "neplector.toml"
    path.write_text(text, encoding="utf-8")
    return path


class ForgetSettingTests(unittest.TestCase):
    def test_forget_command(self) -> None:
        config = load_config(write(BASE + '[[services]]\nname = "a"\ncommand = ["python3", "-m", "a", "update"]\nhours = [10]\n'
                                          'forget = ["python3", "-m", "a", "forget"]\n'))
        self.assertEqual(config.services, (Service("a", ("python3", "-m", "a", "update"), (10,), 10, ("python3", "-m", "a", "forget")),))

    def test_forget_is_optional(self) -> None:          # データを自分で持たないサービスは、置かなくてよい
        config = load_config(write(BASE + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [1]\n'))
        self.assertEqual(config.services[0].forget, ())
        self.assertEqual(Service("b", ("echo",), (1,)).forget, ())          # 今までの作り方も、そのまま使える

    def test_mistakes_name_the_key(self) -> None:
        for text in ('forget = []\n', 'forget = "python3 -m a forget"\n', 'forget = ["python3", 1]\n'):
            with self.subTest(text=text), self.assertRaises(ConfigError) as caught:
                load_config(write(BASE + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [1]\n' + text))
            self.assertIn("services.forget", str(caught.exception))

    def test_unknown_keys_still_fail_and_list_forget(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            load_config(write(BASE + '[[services]]\nname = "a"\ncommand = ["echo"]\nhours = [1]\nforget_command = ["x"]\n'))
        self.assertIn("forget_command", str(caught.exception))
        self.assertIn("forget", str(caught.exception).replace("forget_command", ""))     # 使えるキーの一覧に forget が入っている


if __name__ == "__main__":
    unittest.main()
