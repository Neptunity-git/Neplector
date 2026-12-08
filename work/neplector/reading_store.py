"""読み取りの結果を shared.db に書く（ADR 0010）。台帳に無い発言（消された・外れた人の発言）の結果は書かない。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .reading import LABELS, Label
from .topics import canonical


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def save_reading(
    shared: sqlite3.Connection,
    window_start: datetime,
    window_end: datetime,
    model: str,
    prompt_version: str,
    read_at: datetime,
    scenes: list,
    labels: list,
    excluded: set[str],
) -> int:
    """読み取りの結果を shared.db に書く（ADR 0010）。台帳に無い発言（消された・外れた人の発言）の結果は書かない。"""
    with shared:
        cur = shared.execute(
            "INSERT INTO readings (window_start, window_end, model, prompt_version, read_at) VALUES (?, ?, ?, ?, ?)",
            (_iso(window_start), _iso(window_end), model, prompt_version, _iso(read_at)),
        )
        reading_id = cur.lastrowid

        known = {row[0] for row in shared.execute("SELECT message_id FROM messages")}

        kept_all: set[str] = set()
        for scene in scenes:
            kept: list[str] = []
            for message_id in scene.message_ids:
                if message_id in known and message_id not in kept:
                    kept.append(message_id)
            if not kept:
                continue
            kept_all.update(kept)
            seg = shared.execute("INSERT INTO segments (reading_id, mood) VALUES (?, ?)", (reading_id, scene.mood))
            segment_id = seg.lastrowid
            for message_id in kept:
                shared.execute("INSERT INTO segment_messages (segment_id, message_id) VALUES (?, ?)", (segment_id, message_id))
            for topic in scene.topics:
                for message_id in topic.evidence:
                    if message_id in kept:
                        shared.execute(
                            "INSERT INTO topic_mentions (segment_id, raw_name, message_id) VALUES (?, ?, ?)",
                            (segment_id, topic.name, message_id),
                        )
            for event in scene.events:
                for message_id in event.evidence:
                    if message_id in kept:
                        shared.execute(
                            "INSERT INTO event_mentions (segment_id, kind, message_id) VALUES (?, ?, ?)",
                            (segment_id, event.kind, message_id),
                        )

        written: set[tuple[str, str]] = set()
        for label in labels:
            if not isinstance(label, Label):
                continue
            if label.label not in LABELS:
                continue
            if label.message_id not in kept_all:
                continue
            key = (label.message_id, label.label)
            if key in written:
                continue
            written.add(key)
            target_user_id = None if (label.target_user_id is not None and label.target_user_id in excluded) else label.target_user_id
            target_message_id = label.target_message_id if (label.target_message_id is not None and label.target_message_id in known) else None
            shared.execute(
                "INSERT INTO labels (reading_id, message_id, label, target_user_id, target_message_id, reason) VALUES (?, ?, ?, ?, ?, ?)",
                (reading_id, label.message_id, label.label, target_user_id, target_message_id, label.reason),
            )

    return reading_id


def save_topic_names(shared: sqlite3.Connection, aliases: dict[str, str]) -> None:
    """話題の名前の表（topic_names）を作り直す。"""
    with shared:
        shared.execute("DELETE FROM topic_names")
        rows = shared.execute("SELECT DISTINCT raw_name FROM topic_mentions ORDER BY raw_name").fetchall()
        for (raw_name,) in rows:
            shared.execute(
                "INSERT INTO topic_names (raw_name, name) VALUES (?, ?)",
                (raw_name, canonical(raw_name, aliases)),
            )
