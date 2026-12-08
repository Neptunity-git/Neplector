"""知らせで取りこぼした発言・スレッドを数える（ADR 0066 判断1・2）。

1回の処理の取り込みのあとに、前の確認から増えた changes の message.create・thread.create を見る。
記録した時刻が、作られた時刻より LATE 以上遅く、作られた時刻が知らせを受けていた期間の中（始まりから SETTLE は除く）で、
前の確認のときに既に読んでいたチャンネルのもので、前の確認のときに外していた人のものではないものを「取りこぼした」と数える。
どこまで確かめたかは private.db の state に残し、1件は1回だけ数える。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from .private_state import get_state, set_state

CHECKED_SEQ_KEY = "missed.checked_seq"   # どこまで確かめたか（changes の seq）
CHANNELS_KEY = "missed.channels"         # 前の確認のときに読んでいたチャンネル（JSON の文字列の一覧）
EXCLUDED_KEY = "missed.excluded"         # 前の確認のときに外していた人（JSON の文字列の一覧）
LATE = timedelta(minutes=2)
SETTLE = timedelta(minutes=1)
MAX_PLACES = 10


@dataclass(frozen=True)
class Missed:
    kind: str
    channel_id: str
    thread_id: str
    message_id: str | None
    delay: timedelta


def find_missed(private: sqlite3.Connection, shared: sqlite3.Connection, excluded: Collection[str]) -> list[Missed]:
    last = shared.execute("SELECT COALESCE(MAX(seq), 0) FROM changes").fetchone()[0]
    reading = [row[0] for row in shared.execute("SELECT channel_id FROM channels WHERE reading = 1 ORDER BY channel_id")]

    if get_state(private, CHECKED_SEQ_KEY) is None:
        _remember(private, last, reading, excluded)
        return []

    checked = int(get_state(private, CHECKED_SEQ_KEY) or 0)
    prev_channels = set(json.loads(get_state(private, CHANNELS_KEY) or "[]"))
    prev_excluded = set(json.loads(get_state(private, EXCLUDED_KEY) or "[]"))

    periods = [(datetime.fromisoformat(row[0]), datetime.fromisoformat(row[1]))
               for row in shared.execute("SELECT started_at, ended_at FROM listening_periods")]

    rows = shared.execute(
        "SELECT seq, at, kind, message_id, thread_id, channel_id, user_id FROM changes "
        "WHERE seq > ? AND seq <= ? AND kind IN ('message.create', 'thread.create') ORDER BY seq",
        (checked, last),
    ).fetchall()

    missed: list[Missed] = []
    for seq, at, kind, message_id, thread_id, channel_id, user_id in rows:
        if kind == "message.create":
            row = shared.execute("SELECT created_at FROM messages WHERE message_id = ?", (message_id,)).fetchone()
            if row is None:
                continue
            created = datetime.fromisoformat(row[0])
            mid: str | None = message_id
        else:
            row = shared.execute("SELECT created_at FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
            if row is None:
                continue
            created = datetime.fromisoformat(row[0])
            mid = None

        delay = datetime.fromisoformat(at) - created
        if delay < LATE:
            continue
        if not any(start + SETTLE <= created <= end for start, end in periods):
            continue
        if channel_id not in prev_channels:
            continue
        if user_id is not None and user_id in prev_excluded:
            continue

        missed.append(Missed(kind, channel_id, thread_id, mid, delay))

    _remember(private, last, reading, excluded)
    return missed


def _remember(private: sqlite3.Connection, last: int, reading: list[str], excluded: Collection[str]) -> None:
    set_state(private, CHECKED_SEQ_KEY, str(last))
    set_state(private, CHANNELS_KEY, json.dumps(reading))
    set_state(private, EXCLUDED_KEY, json.dumps(sorted(excluded)))


def describe_missed(missed: list[Missed]) -> tuple[str, str] | None:
    if not missed:
        return None

    messages = sum(1 for m in missed if m.kind == "message.create")
    threads = sum(1 for m in missed if m.kind == "thread.create")
    max_minutes = int(max(m.delay for m in missed).total_seconds() // 60)

    places: list[tuple[str, str]] = []
    counts: dict[tuple[str, str], int] = {}
    for m in missed:
        key = (m.channel_id, m.thread_id)
        if key not in counts:
            places.append(key)
        counts[key] = counts.get(key, 0) + 1

    parts: list[str] = []
    for channel_id, thread_id in places[:MAX_PLACES]:
        count = counts[(channel_id, thread_id)]
        if thread_id == channel_id:
            parts.append(f"チャンネル {channel_id}（{count}件）")
        else:
            parts.append(f"チャンネル {channel_id} のスレッド {thread_id}（{count}件）")
    if len(places) > MAX_PLACES:
        parts.append(f"ほか {len(places) - MAX_PLACES}か所")

    text = (f"知らせで取りこぼした記録がありました（1回の処理で、遅れて記録しました。ADR 0066）："
            f"発言 {messages}件・スレッド {threads}件。いちばん長い遅れ {max_minutes}分。"
            f"場所：{'、'.join(parts)}")
    return ("⚠️", text)
