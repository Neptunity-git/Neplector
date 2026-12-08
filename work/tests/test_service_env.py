"""サービスに渡す環境変数から、秘密の値を除く（ADR 0023）。架空の値で確かめる。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from neplector import cli
from neplector.env import env_for_services


class ServiceEnvTests(unittest.TestCase):
    def test_names_in_dotenv_and_known_secrets_are_removed(self) -> None:
        path = Path(tempfile.mkdtemp()) / ".env"
        path.write_text("# メモ\nDISCORD_BOT_TOKEN=x\nOTHER_SECRET = y\n\nNOT_A_LINE\n", encoding="utf-8")
        environ = {"DISCORD_BOT_TOKEN": "x", "OTHER_SECRET": "y", "ANTHROPIC_API_KEY": "z", "NEPLECTOR_BACKUP_KEY": "k",
                   "PATH": "/bin", "LANG": "ja_JP.UTF-8"}
        self.assertEqual(env_for_services(path, environ), {"PATH": "/bin", "LANG": "ja_JP.UTF-8"})

    def test_without_dotenv_the_known_secrets_are_still_removed(self) -> None:
        environ = {"ANTHROPIC_API_KEY": "z", "PATH": "/bin"}
        self.assertEqual(env_for_services(Path(tempfile.mkdtemp()) / "none", environ), {"PATH": "/bin"})

    def test_a_service_command_does_not_see_the_token(self) -> None:
        code = "import os, sys; sys.exit(3 if 'DISCORD_BOT_TOKEN' in os.environ else 0)"
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "架空の値"}):
            self.assertEqual(cli.run_service_command([sys.executable, "-c", code], timeout=60).returncode, 0)


if __name__ == "__main__":
    unittest.main()
