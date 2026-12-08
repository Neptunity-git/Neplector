"""Discord のイベントの記録：サーバーのイベント（題名・日時・場所・状態）と「興味あり」を押した人を、shared.db に書く（ADR 0014）。

終わったイベントは、しばらくすると Discord から返ってこなくなるので、後から取れない。こまめに動かす。
説明文は入れない（本文と同じ扱い）。除外した人は「興味あり」にも人数にも入れず、その人が作ったイベントは作った人と題名を空にする。
Discord から返ってこなくなったイベントは、行を残し、最後に見た状態のままにする。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .changes import EVENT_CREATE, EVENT_UPDATE, record_change

STATUSES = {1: "scheduled", 2: "active", 3: "completed", 4: "canceled"}


def _utc(raw: str | None) -> str | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw).astimezone(timezone.utc).isoformat()


def record_events(shared: sqlite3.Connection, events: list[dict], interested: dict[str, list[dict]], excluded: set[str]) -> int:
    """events：Discord の GET /guilds/{id}/scheduled-events の返事。interested：イベントの ID → 「興味あり」の人（users の返事）。
    書いたイベントの数を返す。"""
    with shared:
        for event in events:
            event_id = str(event["id"])
            creator_id = str(event["creator_id"]) if event.get("creator_id") else None
            name = event.get("name")
            if creator_id in excluded:
                creator_id, name = None, None
            metadata = event.get("entity_metadata") or {}
            user_ids = {str(row["user"]["id"]) for row in interested.get(event_id, [])} - excluded
            facts = (str(event["channel_id"]) if event.get("channel_id") else None, metadata.get("location"), creator_id, name,
                     _utc(event["scheduled_start_time"]), _utc(event.get("scheduled_end_time")), STATUSES.get(event.get("status"), str(event.get("status"))))
            before = shared.execute("SELECT channel_id, location, creator_id, name, start_at, end_at, status FROM scheduled_events WHERE event_id = ?", (event_id,)).fetchone()
            if before != facts:   # 興味ありの数の増減は、変わったことに入れない
                record_change(shared, EVENT_CREATE if before is None else EVENT_UPDATE, channel_id=facts[0], user_id=creator_id, event_id=event_id)
            shared.execute(
                "INSERT OR REPLACE INTO scheduled_events (event_id, channel_id, location, creator_id, name, start_at, end_at, status, interested, guild_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (event_id, *facts, len(user_ids),
                 str(event["guild_id"]) if event.get("guild_id") else None),
            )
            shared.execute("DELETE FROM event_interests WHERE event_id = ?", (event_id,))
            shared.executemany("INSERT INTO event_interests VALUES (?, ?)", [(event_id, u) for u in sorted(user_ids)])
    return len(events)
