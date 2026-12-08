"""変更の記録（ADR 0036）：発言・リアクション・スレッドで変わったことを、起きた順に番号を付けて shared.db の changes に残す。

- 知らせ（ゲートウェイ）で知った分も、取り込みで知った分も、同じ1本の記録に入れる。サービスは番号の続きから読めば、止まっていた分も順に受け取れる
- 本文は入れない（ID と種類だけ）
- 消された発言・外れた人の行は残さない。止まっていたサービスが、後から消えた発言を受け取らないようにする
- 書く関数は、呼ぶ側の `with shared:` の中で呼ぶ。データと記録を同時に確定するため
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

KEEP_DAYS = 30   # 忘れるものの一覧（ADR 0031）と同じ長さ

MESSAGE_CREATE = "message.create"
MESSAGE_UPDATE = "message.update"
MESSAGE_DELETE = "message.delete"
REACTION_ADD = "reaction.add"
REACTION_REMOVE = "reaction.remove"
REACTION_CLEAR = "reaction.clear"     # emoji が空なら、その発言のリアクション全部
THREAD_CREATE = "thread.create"
THREAD_UPDATE = "thread.update"
THREAD_DELETE = "thread.delete"
REPLY_SET = "reply.set"               # 発言の応答先が決まった（reply_links。ADR 0030 判断4）
POLL_VOTE_ADD = "poll.vote.add"       # answer_id に選択肢（ADR 0039）
POLL_VOTE_REMOVE = "poll.vote.remove"
CHANNEL_UPDATE = "channel.update"     # 名前・カテゴリ・タグの一覧が変わった
CHANNEL_DELETE = "channel.delete"
CHANNEL_CREATE = "channel.create"     # 読み始めた（カテゴリに新しくできた、など。ADR 0040）
CHANNEL_STOP = "channel.stop"         # 読むのをやめた。記録は残っている
EVENT_CREATE = "event.create"         # event_id に Discord のイベント
EVENT_UPDATE = "event.update"
VOICE_JOIN = "voice.join"
VOICE_LEAVE = "voice.leave"


def record_change(shared: sqlite3.Connection, kind: str, at: datetime | None = None, *, message_id: str | None = None,
                  thread_id: str | None = None, channel_id: str | None = None, user_id: str | None = None,
                  emoji: str | None = None, counted: int | None = None, burst: int | None = None,
                  answer_id: int | None = None, event_id: str | None = None) -> None:
    moment = (at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    shared.execute(
        "INSERT INTO changes (at, kind, message_id, thread_id, channel_id, user_id, emoji, counted, burst, answer_id, event_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (moment, kind, message_id, thread_id, channel_id, user_id, emoji, counted, burst, answer_id, event_id),
    )


def message_place(shared: sqlite3.Connection, message_id: str) -> tuple[str | None, str | None]:
    """その発言の (スレッド, チャンネル)。台帳に無ければ両方とも空。"""
    row = shared.execute("SELECT thread_id, channel_id FROM messages WHERE message_id = ?", (message_id,)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def prune_changes(shared: sqlite3.Connection, now: datetime, days: int = KEEP_DAYS) -> int:
    cutoff = (now - timedelta(days=days)).astimezone(timezone.utc).isoformat()
    with shared:
        return shared.execute("DELETE FROM changes WHERE at < ?", (cutoff,)).rowcount
