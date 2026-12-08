"""`.env` ファイルの読み込み（標準ライブラリだけ）。秘密の値は、表示にも戻り値にも出さない。"""

from __future__ import annotations

import os
from pathlib import Path


def load_env(path: str | Path = ".env") -> list[str]:
    """`KEY=VALUE` の行を読んで、環境変数に入れる。入れたキーの名前だけを返す（値は返さない）。

    - 空行と `#` で始まる行は無視する。値が空の行も無視する
    - すでに環境変数にあるキーは上書きしない
    - 値の前後の空白と、一組の引用符（"..." か '...'）は取り除く
    - ファイルが無いときは何もせず、空のリストを返す
    """
    file = Path(path)
    if not file.is_file():
        return []
    loaded: list[str] = []
    for line in file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not key or not value or key in os.environ:
            continue
        os.environ[key] = value
        loaded.append(key)
    return loaded


# .env に書いていなくても、サービスに渡さない名前（環境変数に直接置かれていたときのため）
SECRET_NAMES = ("DISCORD_BOT_TOKEN", "ANTHROPIC_API_KEY", "NEPLECTOR_BACKUP_KEY")


def env_for_services(path: str | Path = ".env", environ: dict[str, str] | None = None) -> dict[str, str]:
    """サービスのコマンドに渡す環境変数：今の環境変数から、.env に書いてある名前と SECRET_NAMES を除いたもの。

    サービスは Neplector の秘密の値（bot の token・AI の鍵・バックアップの鍵）を持たない（ADR 0023）。
    """
    names = set(SECRET_NAMES)
    file = Path(path)
    if file.is_file():
        for line in file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                names.add(line.partition("=")[0].strip())
    source = os.environ if environ is None else environ
    return {key: value for key, value in source.items() if key not in names}
