"""リアクションを付けた時刻の記録（ADR 0019 判断1）。

Discord はリアクションを付けた時刻を後から返さないので、bot が知らせを受けた時刻を残す。
台帳（shared の messages）にその発言がまだ無いときは、private の pending_reactions に待たせ、
取り込みで台帳に入ってから reactions と reaction_times へ移す。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from .changes import REACTION_ADD, REACTION_CLEAR, REACTION_REMOVE, message_place, record_change
from .models import emoji_key  # noqa: F401（知らせの処理が使う。書き方は取り込みと同じ）


def _note(shared: sqlite3.Connection, kind: str, message_id: str, at: datetime | None = None,
          user_id: str | None = None, emoji: str | None = None, burst: int | None = None) -> None:
    """変更の記録に1行足す（ADR 0036）。台帳にある発言の分だけ呼ぶ。"""
    thread_id, channel_id = message_place(shared, message_id)
    record_change(shared, kind, at, message_id=message_id, thread_id=thread_id, channel_id=channel_id, user_id=user_id, emoji=emoji, burst=burst)


def _in_ledger(shared: sqlite3.Connection, message_id: str) -> bool:
    return shared.execute("SELECT 1 FROM messages WHERE message_id = ?", (message_id,)).fetchone() is not None


def reaction_added(private: sqlite3.Connection, shared: sqlite3.Connection, message_id: str, emoji: str, user_id: str,
                   at: datetime, excluded: set[str], burst: bool = False) -> None:
    """リアクションの知らせを受けた。台帳にあれば reactions と reaction_times へ、無ければ pending_reactions へ。
    burst：スーパーリアクション。待たせた分は普通として移り、次の取り込みで直る。"""
    if user_id in excluded:
        return
    reacted_at = at.astimezone(timezone.utc).isoformat()
    if _in_ledger(shared, message_id):
        with shared:
            if shared.execute("INSERT OR IGNORE INTO reactions (message_id, emoji, user_id, burst) VALUES (?, ?, ?, ?)",
                              (message_id, emoji, user_id, int(burst))).rowcount:
                _note(shared, REACTION_ADD, message_id, at, user_id, emoji, int(burst))
            shared.execute("INSERT OR IGNORE INTO reaction_times VALUES (?, ?, ?, ?)",
                           (message_id, emoji, user_id, reacted_at))
    else:
        with private:
            private.execute("INSERT OR IGNORE INTO pending_reactions VALUES (?, ?, ?, ?)",
                            (message_id, emoji, user_id, reacted_at))


def reaction_removed(private: sqlite3.Connection, shared: sqlite3.Connection, message_id: str, emoji: str,
                     user_id: str) -> None:
    """その組（発言・絵文字・人）を、reactions・reaction_times・pending_reactions から消す。"""
    with shared:
        if shared.execute("DELETE FROM reactions WHERE message_id = ? AND emoji = ? AND user_id = ?",
                          (message_id, emoji, user_id)).rowcount:
            _note(shared, REACTION_REMOVE, message_id, None, user_id, emoji)
        shared.execute("DELETE FROM reaction_times WHERE message_id = ? AND emoji = ? AND user_id = ?",
                       (message_id, emoji, user_id))
    with private:
        private.execute("DELETE FROM pending_reactions WHERE message_id = ? AND emoji = ? AND user_id = ?",
                        (message_id, emoji, user_id))


def reactions_cleared(private: sqlite3.Connection, shared: sqlite3.Connection, message_id: str,
                      emoji: str | None) -> None:
    """emoji が None ならその発言の全部を、そうでなければその絵文字の分を、3つの表から消す。"""
    if emoji is None:
        with shared:
            if shared.execute("DELETE FROM reactions WHERE message_id = ?", (message_id,)).rowcount:
                _note(shared, REACTION_CLEAR, message_id)
            shared.execute("DELETE FROM reaction_times WHERE message_id = ?", (message_id,))
        with private:
            private.execute("DELETE FROM pending_reactions WHERE message_id = ?", (message_id,))
    else:
        with shared:
            if shared.execute("DELETE FROM reactions WHERE message_id = ? AND emoji = ?", (message_id, emoji)).rowcount:
                _note(shared, REACTION_CLEAR, message_id, None, None, emoji)
            shared.execute("DELETE FROM reaction_times WHERE message_id = ? AND emoji = ?", (message_id, emoji))
        with private:
            private.execute("DELETE FROM pending_reactions WHERE message_id = ? AND emoji = ?", (message_id, emoji))


def settle_pending_reactions(private: sqlite3.Connection, shared: sqlite3.Connection, now: datetime,
                             excluded: set[str]) -> int:
    """1回の処理の後に呼ぶ。pending_reactions を台帳・期限・除外で整理し、移した数を返す。"""
    now = now.astimezone(timezone.utc)
    cutoff = (now - timedelta(days=2)).isoformat()
    moved = 0
    rows = private.execute("SELECT message_id, emoji, user_id, reacted_at FROM pending_reactions").fetchall()
    for message_id, emoji, user_id, reacted_at in rows:
        if user_id in excluded:
            with private:
                private.execute("DELETE FROM pending_reactions WHERE message_id = ? AND emoji = ? AND user_id = ?",
                                (message_id, emoji, user_id))
            continue
        if _in_ledger(shared, message_id):
            with shared:
                if shared.execute("INSERT OR IGNORE INTO reactions (message_id, emoji, user_id) VALUES (?, ?, ?)", (message_id, emoji, user_id)).rowcount:
                    _note(shared, REACTION_ADD, message_id, now, user_id, emoji)
                shared.execute("INSERT OR IGNORE INTO reaction_times VALUES (?, ?, ?, ?)",
                               (message_id, emoji, user_id, reacted_at))
            with private:
                private.execute("DELETE FROM pending_reactions WHERE message_id = ? AND emoji = ? AND user_id = ?",
                                (message_id, emoji, user_id))
            moved += 1
        elif reacted_at < cutoff:
            with private:
                private.execute("DELETE FROM pending_reactions WHERE message_id = ? AND emoji = ? AND user_id = ?",
                                (message_id, emoji, user_id))
    with shared:
        shared.execute("""
            DELETE FROM reaction_times
            WHERE NOT EXISTS (
                SELECT 1 FROM reactions r
                WHERE r.message_id = reaction_times.message_id
                  AND r.emoji = reaction_times.emoji
                  AND r.user_id = reaction_times.user_id
            )
        """)
    return moved
