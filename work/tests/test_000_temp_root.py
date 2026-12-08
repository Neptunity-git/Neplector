"""テストの一時フォルダを、1回の実行ごとに1つの親フォルダにまとめ、実行が終わったら親フォルダごと消す。

多くのテストが `tempfile.mkdtemp()` で一時フォルダを作り、消さずに残す（40ファイルに81か所）。Linux の `/tmp` は
メモリの上にあって小さい（WSL で 449MB）ので、全体を数回流すと満杯になり、データベースを使うテストが一斉に落ちた（2026-11-10）。

`python3 -m unittest discover -s tests` は、テストのファイルを名前の順に読み込んでから動かす。このファイルは名前が最初に来るので、
読み込まれた時点で一時フォルダの置き場所を差し替えれば、ほかのテストの一時フォルダはすべて親フォルダの中にできる。
動かしたプログラム（コマンドのテストなど）にも届くよう、環境変数も差し替える。

1つのファイルだけを動かしたとき（`python3 -m unittest tests.test_foo`）は、このファイルが読み込まれないので、今までどおり残る。
Windows では、開いたままのデータベースのファイルは消せないので、一部が残る。次の実行の始めに、前の実行の親フォルダ
（名前が `neplector-tests-` で始まり、1時間以上触られていないものだけ）を消す。1時間待つのは、同時に動いているほかの実行
（オーケストレーターの確かめなど。全体で2分ほど）の親フォルダを消さないため。
"""

import atexit
import gc
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

PREFIX = "neplector-tests-"
STALE_SECONDS = 60 * 60


def _remove(path: str) -> None:
    gc.collect()   # 使い終わったデータベースの接続を閉じさせる。Windows は、開いているファイルを消せない
    shutil.rmtree(path, ignore_errors=True)


for _old in Path(tempfile.gettempdir()).glob(PREFIX + "*"):
    try:
        if time.time() - _old.stat().st_mtime > STALE_SECONDS:
            shutil.rmtree(_old, ignore_errors=True)
    except OSError:
        pass

RUN_ROOT = tempfile.mkdtemp(prefix=PREFIX)
tempfile.tempdir = RUN_ROOT
for _name in ("TMPDIR", "TEMP", "TMP"):
    os.environ[_name] = RUN_ROOT
atexit.register(_remove, RUN_ROOT)


class TempRootTest(unittest.TestCase):
    def test_temporary_folders_are_made_inside_the_run_folder(self):
        made = Path(tempfile.mkdtemp())
        self.assertEqual(made.parent, Path(RUN_ROOT))


if __name__ == "__main__":
    unittest.main()
