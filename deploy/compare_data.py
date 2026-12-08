"""2つの data のフォルダの中身が同じかを確かめる（機械を移すとき。docs/design/cutover.md）。

   python compare_data.py <data のフォルダ>            1つの指紋を表示する
   python compare_data.py <A のフォルダ> <B のフォルダ>  2つを比べる

表ごとの行数と、中身から作った指紋（SHA-256）だけを出す。**本文や ID は表示しない**ので、結果を貼っても中身は漏れない。
読み取り専用で開く。動いている本体のファイルに対しても書き込まない。
"""

from __future__ import annotations

import hashlib
import sqlite3
import sys
from pathlib import Path


def fingerprint(path: Path) -> dict[str, tuple[int, str]]:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        result = {}
        tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for table in tables:
            digest = hashlib.sha256()
            columns = sorted(row[1] for row in connection.execute(f'PRAGMA table_info("{table}")'))
            names = ", ".join(f'"{column}"' for column in columns)
            count = 0
            for row in connection.execute(f'SELECT {names} FROM "{table}" ORDER BY {names}'):   # 列と行の並びに左右されない
                digest.update(repr(row).encode("utf-8"))
                count += 1
            result[table] = (count, digest.hexdigest()[:16])
        return result
    finally:
        connection.close()


def data_fingerprint(folder: Path) -> dict[str, tuple[int, str]]:
    prints: dict[str, tuple[int, str]] = {}
    for name in ("private.db", "shared.db"):
        file = folder / name
        if not file.is_file():
            raise SystemExit(f"{file} がありません")
        for table, value in fingerprint(file).items():
            prints[f"{name}:{table}"] = value
    return prints


def main(argv: list[str]) -> int:
    if len(argv) == 1:
        for table, (count, digest) in data_fingerprint(Path(argv[0])).items():
            print(f"{table:40} {count:>8} {digest}")
        return 0
    if len(argv) != 2:
        print(__doc__)
        return 2
    first, second = data_fingerprint(Path(argv[0])), data_fingerprint(Path(argv[1]))
    different = 0
    for table in sorted(set(first) | set(second)):
        if first.get(table) != second.get(table):
            different += 1
            print(f"違う：{table}（{first.get(table, ('無し', ''))[0]} 行 と {second.get(table, ('無し', ''))[0]} 行）")
    print("すべて同じです" if not different else f"{different} 個の表が違います")
    return 0 if not different else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
