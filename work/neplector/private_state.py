"""private.db の内部の記録：除外の一覧・取り込みの進み具合・状態。本文の保存の期限（ADR 0005）。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


def add_excluded(private: sqlite3.Connection, user_id: str, source: str, now: datetime) -> bool:
    if source not in ("command", "config", "deleted_account"):
        raise ValueError(f"source must be one of 'command', 'config', 'deleted_account', got {source!r}")
    since = now.astimezone(timezone.utc).isoformat()
    with private:
        cur = private.execute(
            "INSERT OR IGNORE INTO excluded (user_id, source, since) VALUES (?, ?, ?)",
            (user_id, source, since),
        )
    if cur.rowcount > 0:
        queue_forget(private, "user", [user_id], now)
    return cur.rowcount > 0


def queue_forget(private: sqlite3.Connection, kind: str, ids: list[str], now: datetime | None = None) -> None:
    if kind not in ("user", "message", "thread"):
        raise ValueError(f"kind must be one of 'user', 'message', 'thread', got {kind!r}")
    if not ids:
        return
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    with private:
        for item in ids:
            private.execute(
                "INSERT INTO forget_queue (kind, target_id, queued_at) VALUES (?, ?, ?)",
                (kind, str(item), stamp),
            )


def remove_excluded(private: sqlite3.Connection, user_id: str) -> bool:
    with private:
        cur = private.execute(
            "DELETE FROM excluded WHERE user_id = ? AND source = 'command'",
            (user_id,),
        )
    return cur.rowcount > 0


def excluded_ids(private: sqlite3.Connection) -> set[str]:
    rows = private.execute("SELECT user_id FROM excluded").fetchall()
    return {row[0] for row in rows}


def read_excluded_file(path: Path) -> set[str]:
    """ID の一覧の JSON（ADR 0018 判断2）：["123", ...] か {"users": ["123", ...]}。読めなければ例外（外れた人を取りこぼさないため、黙って空にしない）。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("users")
    if not isinstance(data, list) or not all(isinstance(item, (str, int)) for item in data):
        raise ValueError(f"{path} は ID の一覧の JSON ではありません")
    return {str(item) for item in data}


def get_state(private: sqlite3.Connection, key: str) -> str | None:
    row = private.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row[0] if row is not None else None


def set_state(private: sqlite3.Connection, key: str, value: str) -> None:
    with private:
        private.execute(
            "INSERT INTO state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def expire_texts(shared: sqlite3.Connection, now: datetime, days: int = 365) -> int:
    if days < 1:
        raise ValueError(f"days must be >= 1, got {days!r}")
    cutoff = (now - timedelta(days=days)).astimezone(timezone.utc).isoformat()
    with shared:
        cur = shared.execute("DELETE FROM texts WHERE created_at < ?", (cutoff,))
        count = cur.rowcount
        shared.execute("DELETE FROM forward_texts WHERE created_at < ?", (cutoff,))
        shared.execute("DELETE FROM attachment_names WHERE created_at < ?", (cutoff,))
        shared.execute("DELETE FROM image_texts WHERE created_at < ?", (cutoff,))   # 種類（image_readings）は印と同じく残す（ADR 0063 判断5）
        # 投票の問いと選択肢は、人が書いた文なので本文と一緒に消す。投票があったこと・選択肢の数・絵文字・票は残す（ADR 0067 判断3）
        old = "SELECT message_id FROM messages WHERE created_at < ?"
        shared.execute(f"UPDATE polls SET question = '' WHERE question != '' AND message_id IN ({old})", (cutoff,))
        shared.execute(f"UPDATE poll_answers SET text = '' WHERE text != '' AND message_id IN ({old})", (cutoff,))
    return count
