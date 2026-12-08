"""ボイスチャンネルの出入りの記録（ADR 0014）。音声は聞かない。記録するのは設定で選んだチャンネルだけ。bot と外れた人は呼ぶ側で除く／excluded で除く。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .changes import VOICE_JOIN, VOICE_LEAVE, record_change


def _utc(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat()


def voice_update(shared: sqlite3.Connection, user_id: str, channel_id: str | None, at: datetime,
                 tracked: set[str], excluded: set[str]) -> None:
    """Discord の知らせ（VOICE_STATE_UPDATE）1つを記録する。channel_id：今居るチャンネル（出たときは None）。at：知らせを受けた時刻。"""
    if user_id in excluded:
        return
    at_str = _utc(at)
    with shared:
        row = shared.execute(
            "SELECT channel_id FROM voice_sessions WHERE user_id = ? AND ended_at IS NULL",
            (user_id,)).fetchone()
        if row is not None:
            if row[0] == channel_id:
                return
            if row[0] not in tracked and channel_id not in tracked:
                return   # ほかのサーバーのボイスの話。今の記録には関係ない（ADR 0035）
            shared.execute(
                "UPDATE voice_sessions SET ended_at = ? WHERE user_id = ? AND ended_at IS NULL",
                (at_str, user_id))
            record_change(shared, VOICE_LEAVE, at, channel_id=row[0], user_id=user_id)
        if channel_id is not None and channel_id in tracked:
            shared.execute(
                "INSERT INTO voice_sessions (user_id, channel_id, started_at, ended_at, cut) VALUES (?, ?, ?, NULL, 0)",
                (user_id, channel_id, at_str))
            record_change(shared, VOICE_JOIN, at, channel_id=channel_id, user_id=user_id)


def voice_resync(shared: sqlite3.Connection, present: dict[str, str], at: datetime, last_alive: datetime | None,
                 tracked: set[str], excluded: set[str]) -> None:
    """Discord につないだとき、今ボイスに居る人（present：人の ID → チャンネルの ID）と記録を突き合わせる。
    last_alive：bot が最後に生きていた時刻（無ければ None）。"""
    at_str = _utc(at)
    close_at = _utc(last_alive) if last_alive is not None else at_str
    with shared:
        open_rows = shared.execute(
            "SELECT user_id, channel_id, started_at FROM voice_sessions WHERE ended_at IS NULL").fetchall()
        for user_id, channel_id, started_at in open_rows:
            if present.get(user_id) == channel_id or channel_id not in tracked:   # ほかのサーバーの分は、そのサーバーの知らせで突き合わせる
                continue
            ended = close_at if close_at >= started_at else started_at
            shared.execute(
                "UPDATE voice_sessions SET ended_at = ?, cut = 1 WHERE user_id = ? AND started_at = ? AND ended_at IS NULL",
                (ended, user_id, started_at))
            record_change(shared, VOICE_LEAVE, at, channel_id=channel_id, user_id=user_id)
        # 閉じた行はもう「居る途中」ではないので、present に居て居る途中の行が無い人だけ足す
        open_users = {row[0] for row in shared.execute(
            "SELECT user_id FROM voice_sessions WHERE ended_at IS NULL").fetchall()}
        for user_id, channel_id in present.items():
            if user_id in excluded or channel_id not in tracked or user_id in open_users:
                continue
            shared.execute(
                "INSERT INTO voice_sessions (user_id, channel_id, started_at, ended_at, cut) VALUES (?, ?, ?, NULL, 0)",
                (user_id, channel_id, at_str))
            record_change(shared, VOICE_JOIN, at, channel_id=channel_id, user_id=user_id)
