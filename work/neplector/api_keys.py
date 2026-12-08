"""データの API のキー（ADR 0028 判断3）。キーそのものは残さず、SHA-256 のハッシュと、見分けるための先頭7文字だけを残す。

キーの一覧は data/api/keys.json に置く。Neplector の本体（コマンド・のちに `/neplector key` の画面）が書き、API は読むだけ。
API は bot の token を持たない（0025 判断4）。
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

MARK = "npk_"        # キーの目印。GitHub などで、うっかり上げたキーを見つけやすくする
PREFIX_LENGTH = 7    # 見分けるために見せる、目印より後ろの先頭の文字数
LABEL_LIMIT = 50


@dataclass(frozen=True)
class ApiKey:
    prefix: str       # 目印より後ろの先頭7文字
    sha256: str       # キー全体の SHA-256（16進）
    user_id: str      # 持ち主
    label: str        # 何のためのキーか（本人が付ける）
    created_at: str   # UTC の ISO 8601


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def keys_path(data: Path) -> Path:
    return Path(data) / "api" / "keys.json"


def load_keys(path: Path) -> list[ApiKey]:
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [ApiKey(**item) for item in raw.get("keys", [])]


def save_keys(path: Path, keys: list[ApiKey]) -> None:
    """書きかけのファイルを API が読まないよう、別の名前に書いてから置き換える。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"keys": [asdict(k) for k in keys]}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def create_key(path: Path, user_id: str, label: str, now: datetime | None = None) -> tuple[str, ApiKey]:
    """キーを作って一覧に足す。キーそのもの（1回だけ見せる）と、残した記録を返す。"""
    label = label.strip()
    if not label or len(label) > LABEL_LIMIT:
        raise ValueError(f"ラベルは1〜{LABEL_LIMIT}文字で付けてください")
    keys = load_keys(path)
    used = {k.prefix for k in keys}
    while True:
        secret = secrets.token_urlsafe(32)   # 256ビットのランダムな文字列
        if secret[:PREFIX_LENGTH] not in used:
            break
    key = MARK + secret
    record = ApiKey(secret[:PREFIX_LENGTH], hash_key(key), user_id, label,
                    (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat())
    save_keys(path, keys + [record])
    return key, record


def delete_key(path: Path, prefix: str, user_id: str | None = None) -> ApiKey | None:
    """先頭7文字が合うキーを消す。user_id を渡すと、その人のキーだけを消す。消したものを返す（無ければ None）。"""
    keys = load_keys(path)
    target = next((k for k in keys if k.prefix == prefix and (user_id is None or k.user_id == user_id)), None)
    if target is not None:
        save_keys(path, [k for k in keys if k is not target])
    return target


def relabel_key(path: Path, prefix: str, label: str, user_id: str | None = None) -> ApiKey | None:
    label = label.strip()
    if not label or len(label) > LABEL_LIMIT:
        raise ValueError(f"ラベルは1〜{LABEL_LIMIT}文字で付けてください")
    keys = load_keys(path)
    for i, k in enumerate(keys):
        if k.prefix == prefix and (user_id is None or k.user_id == user_id):
            keys[i] = ApiKey(k.prefix, k.sha256, k.user_id, label, k.created_at)
            save_keys(path, keys)
            return keys[i]
    return None


def find_key(keys: list[ApiKey], presented: str) -> ApiKey | None:
    """見せられたキーに合う記録を返す。目印の無いもの・知らないものは None。"""
    if not presented.startswith(MARK):
        return None
    digest = hash_key(presented)
    for k in keys:
        if secrets.compare_digest(k.sha256, digest):
            return k
    return None
