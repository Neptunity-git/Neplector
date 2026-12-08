"""投票の票の記録（ADR 0039）。

票は入れた・外したときに知らせで受け取り、止まっていたあいだの分は取り込みで合わせる。
投票は最長32日続くので、取り込みの範囲（最長7日）より古い発言の投票も、開いているあいだは聞き直す。
Discord が数えた票の数は持たない。外れた人の票が混ざるので、数えるときは poll_votes の行を数える。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .changes import POLL_VOTE_ADD, POLL_VOTE_REMOVE, message_place, record_change
from .discord_requests import DiscordError

CLOSED_GRACE_DAYS = 1   # 締め切りのあとの集計を待って、この日数だけ聞き直す


def _note(shared: sqlite3.Connection, kind: str, message_id: str, answer_id: int, user_id: str, at: datetime) -> None:
    thread_id, channel_id = message_place(shared, message_id)
    record_change(shared, kind, at, message_id=message_id, thread_id=thread_id, channel_id=channel_id, user_id=user_id, answer_id=answer_id)


def vote_added(shared: sqlite3.Connection, message_id: str, answer_id: int, user_id: str, at: datetime, excluded: set[str]) -> None:
    """票が入った。外れた人の票と、台帳に無い投票の票は記録しない（台帳に無い投票は、取り込みで票ごと入る）。"""
    if user_id in excluded:
        return
    with shared:
        if shared.execute("SELECT 1 FROM polls WHERE message_id = ?", (message_id,)).fetchone() is None:
            return
        if shared.execute("INSERT OR IGNORE INTO poll_votes (message_id, answer_id, user_id) VALUES (?, ?, ?)",
                          (message_id, answer_id, user_id)).rowcount:
            _note(shared, POLL_VOTE_ADD, message_id, answer_id, user_id, at)


def vote_removed(shared: sqlite3.Connection, message_id: str, answer_id: int, user_id: str, at: datetime) -> None:
    with shared:
        if shared.execute("DELETE FROM poll_votes WHERE message_id = ? AND answer_id = ? AND user_id = ?",
                          (message_id, answer_id, user_id)).rowcount:
            _note(shared, POLL_VOTE_REMOVE, message_id, answer_id, user_id, at)


def refresh_open_polls(client: Any, shared: sqlite3.Connection, excluded: set[str], now: datetime, since: datetime) -> None:
    """取り込みの範囲より古い発言の、まだ開いている投票の票を聞き直す。読めない投票は飛ばす（次の回にまた試す）。"""
    cutoff = (now - timedelta(days=CLOSED_GRACE_DAYS)).astimezone(timezone.utc).isoformat()
    polls = shared.execute(
        "SELECT p.message_id, m.thread_id FROM polls p JOIN messages m ON m.message_id = p.message_id "
        "WHERE m.created_at < ? AND (p.expires_at IS NULL OR p.expires_at >= ?)",
        (since.astimezone(timezone.utc).isoformat(), cutoff)).fetchall()
    for message_id, thread_id in polls:
        answers = [row[0] for row in shared.execute("SELECT answer_id FROM poll_answers WHERE message_id = ?", (message_id,))]
        try:
            current = {(answer_id, str(user["id"])) for answer_id in answers
                       for user in client.iter_poll_voters(thread_id, message_id, answer_id)
                       if isinstance(user, dict) and user.get("id") is not None and not user.get("bot")}
        except DiscordError:
            continue
        current = {(answer_id, user_id) for answer_id, user_id in current if user_id not in excluded}
        stored = set(shared.execute("SELECT answer_id, user_id FROM poll_votes WHERE message_id = ?", (message_id,)).fetchall())
        for answer_id, user_id in sorted(stored - current):
            vote_removed(shared, message_id, answer_id, user_id, now)
        for answer_id, user_id in sorted(current - stored):
            vote_added(shared, message_id, answer_id, user_id, now, excluded)
