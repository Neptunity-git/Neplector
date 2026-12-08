"""管理画面の集計（ADR 0054 判断3・4）。API の問い合わせの記録から、人ごと・時間ごと・日ごとの量を出す。中身（本文）は扱わない。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path


def read_jsonl(path: Path) -> list[dict]:
    """ファイルを1行ずつ JSON として読み、辞書の行だけを、ファイルの順に返す。"""
    if not path.exists():
        return []
    result: list[dict] = []
    with path.open(encoding="utf-8", errors="replace") as f:   # 壊れた文字があっても落ちない
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(obj, dict):
                result.append(obj)
    return result


def amount_of(entry: dict) -> tuple[int, int]:
    """1行が取った量を (行数, 本文の件数) で返す。"""
    path = entry.get("path") or ""
    rows = entry.get("rows")
    texts = entry.get("texts")
    rows = rows if isinstance(rows, int) and rows is not None else 0
    texts = texts if isinstance(texts, int) and texts is not None else 0
    if path.startswith("/v1/texts"):
        texts = entry.get("texts")
        return (0, texts if texts is not None else rows)
    return (rows, texts)


@dataclass
class Amount:
    rows: int = 0
    texts: int = 0
    bytes: int | None = None
    requests: int = 0


@dataclass
class PersonUsage:
    user_id: str
    hour: Amount
    today: Amount
    days: list[tuple[date, Amount]]
    last_used: datetime | None
    failures_today: int


def _parse_at(entry: dict) -> datetime | None:
    at = entry.get("at")
    if not isinstance(at, str):
        return None
    try:
        parsed = datetime.fromisoformat(at)
    except (ValueError, TypeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)   # 時差の無い行は UTC（API は UTC で書く）


def _add_amount(amount: Amount, entry: dict) -> None:
    rows, texts = amount_of(entry)
    amount.rows += rows
    amount.texts += texts
    b = entry.get("bytes")
    if isinstance(b, int) and b is not None:
        amount.bytes = (amount.bytes or 0) + b
    amount.requests += 1


def summarize(entries: list[dict], now: datetime, tz: tzinfo, days: int = 30) -> dict[str, PersonUsage]:
    """人の ID → その人の集計。"""
    now_local = now.astimezone(tz)
    today_date = now_local.date()
    hour_start = now_local.replace(minute=0, second=0, microsecond=0)
    hour_end = hour_start + timedelta(hours=1)

    people: dict[str, PersonUsage] = {}
    for entry in entries:
        user_id = entry.get("user_id")
        if not user_id:
            continue
        at = _parse_at(entry)
        if at is None:
            continue
        at_local = at.astimezone(tz)

        if user_id not in people:
            people[user_id] = PersonUsage(
                user_id=user_id,
                hour=Amount(),
                today=Amount(),
                days=[],
                last_used=None,
                failures_today=0,
            )
        person = people[user_id]

        status = entry.get("status")
        if status == 200:
            if hour_start <= at_local < hour_end:
                _add_amount(person.hour, entry)
            if at_local.date() == today_date:
                _add_amount(person.today, entry)
            if person.last_used is None or at_local > person.last_used:
                person.last_used = at_local
        else:
            if at_local.date() == today_date:
                person.failures_today += 1

    # 日ごとの集計
    for person in people.values():
        day_amounts: dict[date, Amount] = {}
        for entry in entries:
            if entry.get("user_id") != person.user_id:
                continue
            if entry.get("status") != 200:
                continue
            at = _parse_at(entry)
            if at is None:
                continue
            at_local = at.astimezone(tz)
            d = at_local.date()
            if d not in day_amounts:
                day_amounts[d] = Amount()
            _add_amount(day_amounts[d], entry)

        person.days = []
        for n in range(days - 1, -1, -1):
            d = today_date - timedelta(days=n)
            person.days.append((d, day_amounts.get(d, Amount())))

    return people


def recent(entries: list[dict], limit: int = 50) -> list[dict]:
    """at が読める行を、新しい順に最大 limit 個返す。"""
    valid: list[tuple[datetime, int, dict]] = []
    for i, entry in enumerate(entries):
        at = _parse_at(entry)
        if at is not None:
            valid.append((at, i, entry))
    valid.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [e for _, _, e in valid[:limit]]


def hourly_today(entries: list[dict], now: datetime, tz: tzinfo) -> dict[str, list[Amount]]:
    """人の ID → 今日の0時〜23時の24個の Amount（status 200 の行だけ。ADR 0056）。今日使っていない人は入れない。"""
    today_date = now.astimezone(tz).date()
    result: dict[str, list[Amount]] = {}
    for entry in entries:
        user_id = entry.get("user_id")
        at = _parse_at(entry)
        if not user_id or at is None or entry.get("status") != 200:
            continue
        at_local = at.astimezone(tz)
        if at_local.date() != today_date:
            continue
        hours = result.setdefault(user_id, [Amount() for _ in range(24)])
        _add_amount(hours[at_local.hour], entry)
    return result


def heatmap(entries: list[dict], now: datetime, tz: tzinfo, days: int = 30) -> list[tuple[date, list[int]]]:
    """今日を最後とする days 日ぶんの（日付, 0時〜23時の問い合わせの数）を、古い日が先に（ADR 0056）。
    時刻が読める行はすべて数える（断られた問い合わせ・キーの無い問い合わせも）。"""
    today_date = now.astimezone(tz).date()
    grid = {today_date - timedelta(days=back): [0] * 24 for back in range(days - 1, -1, -1)}
    for entry in entries:
        at = _parse_at(entry)
        if at is None:
            continue
        at_local = at.astimezone(tz)
        hours = grid.get(at_local.date())
        if hours is not None:
            hours[at_local.hour] += 1
    return list(grid.items())


KIND_NAMES = {"meta": "説明（meta）", "tables": "表の一覧", "forget": "忘れるもの", "changes": "変わったこと",
              "texts": "本文", "messages": "発言のまとめ"}


def kind_of(path: str) -> str:
    """API の道を、情報の種類の名前にする（ADR 0056 判断5）。/v1/tables/<名前> は表の名前ごと。知らない道は「そのほかの道」。"""
    segments = [part for part in path.split("?", 1)[0].split("/") if part]
    if len(segments) == 3 and segments[:2] == ["v1", "tables"]:
        return f"表 {segments[2]}"
    if len(segments) == 2 and segments[0] == "v1" and segments[1] in KIND_NAMES:
        return KIND_NAMES[segments[1]]
    return "そのほかの道"
