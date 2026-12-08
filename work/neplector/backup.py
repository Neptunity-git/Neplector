"""毎日のバックアップ（ADR 0021）：2つの DB と設定の写しを暗号化し、Discord の管理者だけのチャンネルに置く。新しい7日分だけ残す。

- 写しは SQLite の backup で取る（書き込み中でも、ある時点のそろった中身になる）。zip にまとめ、AES-GCM で暗号化する
- 鍵（.env の NEPLECTOR_BACKUP_KEY）が無いと読めない。管理者や Discord に見られても、中身は読めない
- 1つのメッセージに1つのかけら（Discord の上限 10MB より小さく分ける）。本文は「印 日時 番号/数」だけで、会話の中身は入れない
- 古い写しは消す。外れた人・消された発言・1年たった本文は、7日以内に写しからも消える
- .env（秘密の値）は入れない。token は作り直せる

2か所目の写し（ADR 0050 判断3・0053）：同じ暗号化した写しを、機械の中の別のディスクのフォルダにも置く（設定の backup_dir）。
1回が1つのファイル（`neplector-backup-<日時>.bin`）。こちらも7日より古いものは消す。フォルダは作らない
（別のディスクがつながっていないときに、元のディスクへ黙って書かないため）
"""

from __future__ import annotations

import base64
import io
import os
import re
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_ENV = "NEPLECTOR_BACKUP_KEY"
MARK = "neplector-backup"
PART_BYTES = 9 * 1024 * 1024
KEEP_DAYS = 7
# 告知の「暗号化した写しからは1週間以内に消えます」を守るため、次の回まで待つと keep_days を過ぎる写しは今の回で消す（ADR 0067 判断1）。
# 回の間隔：Discord へは毎朝の取り込み直しのあと（1日ごと）、2か所目は毎時。回が少し遅れても間に合うよう、余裕を足す
DISCORD_EVERY = timedelta(days=1)
LOCAL_EVERY = timedelta(hours=1)
_SLACK = timedelta(hours=1)
DATABASES = ("private.db", "shared.db")
OTHER_FILES = ("neplector.toml",)
_ASSOCIATED = MARK.encode()   # 暗号文に結びつける印（ほかの用途の暗号文と取り違えない）
_LINE = re.compile(rf"^{MARK} (\S+) (\d+)/(\d+)$")
_LOCAL_NAME = re.compile(rf"^{MARK}-(\d{{8}}T\d{{6}}Z)\.bin$")   # フォルダに置く写しの名前
_PARTIAL = ".part"                                               # 書いている途中のファイルの、名前の終わり


def _expired(old_stamp: str, now: datetime, keep_days: int, every: timedelta) -> bool:
    """次の回（every のあと）まで残すと、作ってから keep_days を過ぎてしまう写しなら True。"""
    return _parse_stamp(old_stamp) <= now - (timedelta(days=keep_days) - every - _SLACK)


class BackupError(Exception):
    """写しを作れない・戻せない（鍵が違う・かけらが足りないなど）。"""


def new_key() -> str:
    """新しい鍵（32バイトを base64 にした文字列）。"""
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def _key_bytes(key: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(key.encode())
    except ValueError as error:
        raise BackupError("バックアップの鍵の形が違います") from error
    if len(raw) != 32:
        raise BackupError("バックアップの鍵の形が違います")
    return raw


def make_archive(connections: dict[str, sqlite3.Connection], data_dir: Path) -> bytes:
    """DB（名前 → 開いている接続）の写しと、設定のファイルを、zip の中身にする。"""
    buffer = io.BytesIO()
    with tempfile.TemporaryDirectory() as work, zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, connection in connections.items():
            copy_path = Path(work) / name
            copy = sqlite3.connect(copy_path)
            try:
                connection.backup(copy)
            finally:
                copy.close()
            archive.write(copy_path, name)
        for name in OTHER_FILES:
            if (data_dir / name).is_file():
                archive.write(data_dir / name, name)
    return buffer.getvalue()


def encrypt(archive: bytes, key: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(_key_bytes(key)).encrypt(nonce, archive, _ASSOCIATED)


def decrypt(blob: bytes, key: str) -> bytes:
    try:
        return AESGCM(_key_bytes(key)).decrypt(blob[:12], blob[12:], _ASSOCIATED)
    except Exception as error:  # noqa: BLE001（鍵の違い・壊れたかけら）
        raise BackupError("写しを開けません（鍵が違うか、写しが壊れています）") from error


def split(blob: bytes, size: int = PART_BYTES) -> list[bytes]:
    return [blob[i:i + size] for i in range(0, len(blob), size)] or [b""]


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _parse_stamp(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def _backup_messages(client, channel_id: str, bot_id: str) -> dict[str, dict[int, dict]]:
    """チャンネルにある、この bot の写しのメッセージを、日時 → 番号 → メッセージ にまとめる。"""
    found: dict[str, dict[int, dict]] = {}
    for message in client.iter_messages(channel_id):
        match = _LINE.match(message.get("content") or "")
        if not match or str((message.get("author") or {}).get("id")) != bot_id:
            continue
        found.setdefault(match.group(1), {})[int(match.group(2))] = message
    return found


def run_backup(connections: dict[str, sqlite3.Connection], data_dir: Path, client, channel_id: str, key: str,
               now: datetime, keep_days: int = KEEP_DAYS) -> str:
    """写しを作って送り、次の回まで待つと keep_days を過ぎる古い写しを消す。ログの1行を返す。"""
    blob = encrypt(make_archive(connections, data_dir), key)
    parts = split(blob, PART_BYTES)
    stamp = _stamp(now)
    for index, part in enumerate(parts, 1):
        client.post_file(channel_id, f"{MARK} {stamp} {index}/{len(parts)}", (f"{MARK}-{stamp}-{index}.bin", part))
    bot_id = client.get_own_user_id()
    removed = 0
    for old_stamp, messages in _backup_messages(client, channel_id, bot_id).items():
        if old_stamp != stamp and _expired(old_stamp, now, keep_days, DISCORD_EVERY):
            for message in messages.values():
                client.delete_message(channel_id, str(message["id"]))
            removed += 1
    return f"バックアップを送りました（{len(blob) / 1024 / 1024:.1f}MB・{len(parts)}つ）。古い写し {removed}つを消しました"


def restore(client, channel_id: str, key: str, out_dir: Path, stamp: str | None = None) -> str:
    """チャンネルの写し（stamp が無ければ、そろっている中でいちばん新しいもの）を out_dir に戻す。out_dir は空であること。"""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise BackupError(f"戻す先のフォルダが空ではありません: {out_dir}")
    found = _backup_messages(client, channel_id, client.get_own_user_id())

    def complete(messages: dict[int, dict]) -> bool:
        total = int(_LINE.match(next(iter(messages.values()))["content"]).group(3))
        return set(messages) == set(range(1, total + 1))

    candidates = sorted(s for s, messages in found.items() if complete(messages) and (stamp is None or s == stamp))
    if not candidates:
        raise BackupError("そろった写しが見つかりません")
    chosen = candidates[-1]
    parts = [found[chosen][i] for i in sorted(found[chosen])]
    blob = b"".join(client.read_attachment(channel_id, str(part["id"]), str(part["attachments"][0]["id"])) for part in parts)
    names = _unpack(decrypt(blob, key), out_dir)
    return f"{chosen} の写しを {out_dir} に戻しました（{'・'.join(names)}）"


def _unpack(archive: bytes, out_dir: Path) -> list[str]:
    """zip の中身を out_dir に広げ、入っていたファイルの名前を返す。"""
    with zipfile.ZipFile(io.BytesIO(archive)) as opened:
        names = opened.namelist()
        for name in names:
            if name not in DATABASES + OTHER_FILES:
                raise BackupError(f"写しに知らないファイルがあります: {name}")
        out_dir.mkdir(parents=True, exist_ok=True)
        opened.extractall(out_dir)
    return names


# ---- 2か所目の写し（機械の中の別のディスク。ADR 0053） ----

def _local_copies(directory: Path) -> dict[str, Path]:
    """フォルダにある写しを、日時 → ファイル にまとめる。書きかけと、ほかのファイルは数えない。"""
    found: dict[str, Path] = {}
    for path in directory.iterdir():
        match = _LOCAL_NAME.match(path.name)
        if match and path.is_file():
            found[match.group(1)] = path
    return found


def store_local(blob: bytes, directory: Path, now: datetime, keep_days: int = KEEP_DAYS) -> int:
    """暗号化した写しを directory に1つ置き、次の回まで待つと keep_days を過ぎる古い写しを消す。消した数を返す。
    別の名前で書き終えてから名前を変えるので、途中で止まっても、書きかけが写しに見えることは無い。読めるのは持ち主だけ。"""
    for leftover in directory.glob(f"{MARK}-*.bin{_PARTIAL}"):   # 前に途中で止まった書きかけ
        leftover.unlink()
    stamp = _stamp(now)
    target = directory / f"{MARK}-{stamp}.bin"
    partial = directory / (target.name + _PARTIAL)
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(blob)
        file.flush()
        os.fsync(file.fileno())   # 名前を変える前に、ディスクまで書き切る
    os.replace(partial, target)
    removed = 0
    for old_stamp, path in _local_copies(directory).items():
        if old_stamp != stamp and _expired(old_stamp, now, keep_days, LOCAL_EVERY):
            path.unlink()
            removed += 1
    return removed


def run_local_backup(connections: dict[str, sqlite3.Connection], data_dir: Path, directory: Path, key: str,
                     now: datetime, keep_days: int = KEEP_DAYS) -> str:
    """写しを作って directory に置き、次の回まで待つと keep_days を過ぎる古い写しを消す。ログの1行を返す。"""
    if not directory.is_dir():
        raise BackupError(f"写しを置くフォルダがありません: {directory}")
    blob = encrypt(make_archive(connections, data_dir), key)
    removed = store_local(blob, directory, now, keep_days)
    return f"写しを {directory} に置きました（{len(blob) / 1024 / 1024:.1f}MB）。古い写し {removed}つを消しました"


def restore_local(directory: Path, key: str, out_dir: Path, stamp: str | None = None) -> str:
    """フォルダの写し（stamp が無ければ、いちばん新しいもの）を out_dir に戻す。out_dir は空であること。"""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise BackupError(f"戻す先のフォルダが空ではありません: {out_dir}")
    if not directory.is_dir():
        raise BackupError(f"写しのフォルダがありません: {directory}")
    found = _local_copies(directory)
    candidates = sorted(s for s in found if stamp is None or s == stamp)
    if not candidates:
        raise BackupError("写しが見つかりません")
    chosen = candidates[-1]
    names = _unpack(decrypt(found[chosen].read_bytes(), key), out_dir)
    return f"{chosen} の写しを {out_dir} に戻しました（{'・'.join(names)}）"
