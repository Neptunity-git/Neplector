"""日ごと・人ごとの集計（daily_stats）を、台帳と読み取りから作り直す。数え方は Neptalyst の統計と同じ。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, tzinfo


def _day_of(created_at: str, tz: tzinfo) -> str:
    return datetime.fromisoformat(created_at).astimezone(tz).date().isoformat()


def rebuild_daily_stats(shared: sqlite3.Connection, tz: tzinfo, days: list[str] | None = None) -> None:
    """daily_stats を、台帳（messages・reactions）と読み取り（current_labels）から作り直す。

    days が None のときは全部作り直す。days があれば、その日だけ作り直す。
    """
    if days is not None and not days:
        return
    columns = ("messages", "replies_sent", "replies_received", "reactions_given",
               "reactions_received")
    counts: dict[tuple[str, str], dict[str, int]] = {}
    label_counts: dict[tuple[str, str, str], int] = {}

    def add(day: str, user_id: str, column: str) -> None:
        if day is None or user_id is None:
            return
        if days is not None and day not in days:
            return
        row = counts.setdefault((day, user_id), {c: 0 for c in columns})
        row[column] += 1

    def add_label(day: str, user_id: str, label: str) -> None:
        if day is None or user_id is None:
            return
        if days is not None and day not in days:
            return
        label_counts[(day, user_id, label)] = label_counts.get((day, user_id, label), 0) + 1

    # 発言ごとに、その発言の日（タイムゾーン換算）
    message_days: dict[str, str] = {}
    for message_id, created_at in shared.execute("SELECT message_id, created_at FROM messages"):
        message_days[message_id] = _day_of(created_at, tz)

    # messages：counted = 1 の発言の数（投稿者に）
    for message_id, author_id, counted in shared.execute(
            "SELECT message_id, author_id, counted FROM messages"):
        if counted == 1:
            add(message_days[message_id], author_id, "messages")

    # replies_sent・replies_received：返信先が counted = 1 の人の発言で、投稿者と違うとき
    for message_id, author_id, counted, reply_to_id, reply_author, reply_counted in shared.execute(
            """SELECT m.message_id, m.author_id, m.counted, m.reply_to_id, r.author_id, r.counted
             FROM messages m LEFT JOIN messages r ON r.message_id = m.reply_to_id"""):
        if counted == 1 and reply_to_id is not None and reply_author is not None \
                and reply_counted == 1 and reply_author != author_id:
            day = message_days[message_id]
            add(day, author_id, "replies_sent")
            add(day, reply_author, "replies_received")

    # reactions：その発言が messages にあるとき（付けた人が投稿者と違う）
    for message_id, user_id, author_id, counted in shared.execute(
            """SELECT r.message_id, r.user_id, m.author_id, m.counted
             FROM reactions r JOIN messages m ON m.message_id = r.message_id"""):
        if user_id != author_id:
            day = message_days[message_id]
            add(day, user_id, "reactions_given")
            if counted == 1:
                add(day, author_id, "reactions_received")

    # 印（current_labels：最後に読んだ読み取りだけ）。その発言が messages にあるとき
    for message_id, label, author_id in shared.execute(
            """SELECT c.message_id, c.label, m.author_id
             FROM current_labels c JOIN messages m ON m.message_id = c.message_id"""):
        add_label(message_days[message_id], author_id, label)

    with shared:
        if days is None:
            shared.execute("DELETE FROM daily_stats")
            shared.execute("DELETE FROM daily_labels")
        else:
            placeholders = ",".join("?" * len(days))
            shared.execute(f"DELETE FROM daily_stats WHERE day IN ({placeholders})", days)
            shared.execute(f"DELETE FROM daily_labels WHERE day IN ({placeholders})", days)
        for (day, user_id), row in counts.items():
            if all(row[c] == 0 for c in columns):
                continue
            shared.execute(
                "INSERT INTO daily_stats (day, user_id, messages, replies_sent, replies_received, "
                "reactions_given, reactions_received) VALUES (?,?,?,?,?,?,?)",
                (day, user_id, row["messages"], row["replies_sent"], row["replies_received"],
                 row["reactions_given"], row["reactions_received"]))
        for (day, user_id, label), count in label_counts.items():
            if count == 0:
                continue
            shared.execute(
                "INSERT INTO daily_labels (day, user_id, label, count) VALUES (?,?,?,?)",
                (day, user_id, label, count))
