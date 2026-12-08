"""応答先の記録（ADR 0030 判断1）：発言ごとに、種類（new・continuation・reply）と、受けた発言（親）を1つ持つ。

- 返信ボタンは事実なので、発言を記録するときに決まる（source = button）。AI は上書きしない
- AI が読んだ分（source = ai）は、速報か確定で決まる（reply_reader.py）
- 1つの発言に1回だけ決める。発言が消されたら、それを親にしていた発言の親は空になる（purge.py）
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .changes import REPLY_SET, record_change

NEW, CONTINUATION, REPLY = "new", "continuation", "reply"
UNKNOWN = "unknown"   # AI が答えなかった・読めなかった。読み直さない


def record_reply(shared: sqlite3.Connection, message_id: str, kind: str, parent_id: str | None, source: str, at: datetime,
                 thread_id: str, channel_id: str, author_id: str, model: str | None = None, prompt_version: str | None = None) -> bool:
    """呼ぶ側の `with shared:` の中で呼ぶ。もう決まっていれば何もせず False。"""
    moment = at.astimezone(timezone.utc).isoformat()
    inserted = shared.execute(
        "INSERT OR IGNORE INTO reply_links (message_id, kind, parent_id, source, decided_at, model, prompt_version) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (message_id, kind, parent_id, source, moment, model, prompt_version),
    ).rowcount
    if inserted:
        record_change(shared, REPLY_SET, at, message_id=message_id, thread_id=thread_id, channel_id=channel_id, user_id=author_id)
    return bool(inserted)


def save_ai_reply(shared: sqlite3.Connection, message_id: str, kind: str, parent_id: str | None, at: datetime, model: str, prompt_version: str) -> bool:
    """AI の答えを書く。AI を待つあいだに消された発言（外れた人の発言を含む）は書かない。親が消えていれば、親は空にする。"""
    with shared:
        row = shared.execute("SELECT thread_id, channel_id, author_id FROM messages WHERE message_id = ?", (message_id,)).fetchone()
        if row is None:
            return False
        if parent_id is not None and shared.execute("SELECT 1 FROM messages WHERE message_id = ?", (parent_id,)).fetchone() is None:
            parent_id = None
        return record_reply(shared, message_id, kind, parent_id, "ai", at, row[0], row[1], row[2], model, prompt_version)
