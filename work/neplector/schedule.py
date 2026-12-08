"""時刻の仕事の判定。30分ごとの1回の処理・1日1回の取り込み直し・サービスの時刻に使う。止まっていて時刻を過ぎていたら、1回だけ追いつく。"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, tzinfo


def last_slot(now: datetime, minute: int | Iterable[int], tz: tzinfo, hours: Iterable[int] | None = None) -> datetime | None:
    """now 以前（now ちょうどを含む）で最も新しい「tz の時刻で、hours のどれかの時の minute 分 0 秒」。
    minute は1つの分か、分の一覧（例：(0, 30) なら毎時0分と30分）。
    hours が None なら毎時。hours が空なら None。返す時刻は tz の時刻。"""
    minutes = (minute,) if isinstance(minute, int) else tuple(minute)
    allowed = None if hours is None else set(hours)   # 1回しか読めない一覧でも使えるよう、先に集合にする
    if (allowed is not None and not allowed) or not minutes:
        return None
    slots = [slot for slot in (_last_slot_at(now, m, tz, allowed) for m in minutes) if slot is not None]
    return max(slots) if slots else None


def _last_slot_at(now: datetime, minute: int, tz: tzinfo, allowed: set[int] | None) -> datetime | None:
    candidate = now.astimezone(tz).replace(minute=minute, second=0, microsecond=0)
    if candidate > now:
        candidate -= timedelta(hours=1)
    for _ in range(192):
        if allowed is None or candidate.hour in allowed:
            return candidate
        candidate -= timedelta(hours=1)
    return None


def is_due(now: datetime, last_run: datetime | None, minute: int | Iterable[int], tz: tzinfo,
           hours: Iterable[int] | None = None) -> bool:
    """last_slot があり、かつ（last_run が None か、last_run < last_slot）なら True。"""
    slot = last_slot(now, minute, tz, hours)
    if slot is None:
        return False
    if last_run is None:
        return True
    return last_run < slot
