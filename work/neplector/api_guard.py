"""API の見張り（ADR 0041）。人ごとに取った量と、つないだ場所を見て、運営者に知らせる。**自動では止めない**（発案者）。

- 数えるのはキーごとではなく人ごと。1時間と1日の目安を超えたら、それぞれ1回だけ知らせる
- 新しい場所（IP アドレスのまとまり）からつながったら、人と場所の組ごとに1回だけ知らせる。場所は Cloudflare の見出しで知る。機械の中からの問い合わせには場所が無い
- 知らせは data/api/alerts.jsonl に書く。Neplector の本体が読んで運営者に送る（API は bot の token を持たない。0025 判断4）
- 止めるのは運営者だけ（`neplector key stop`）。止めた人の一覧は data/api/stopped.json
- 中身は持たない。人の ID・量・場所のまとまり・時刻だけ
"""

from __future__ import annotations

import ipaddress
import json
import os
import threading
from dataclasses import dataclass
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path


def stopped_path(data: Path) -> Path:
    return Path(data) / "api" / "stopped.json"


def alerts_path(data: Path) -> Path:
    return Path(data) / "api" / "alerts.jsonl"


def places_path(data: Path) -> Path:
    return Path(data) / "api" / "places.json"


def write_alert(data: Path, now: datetime, kind: str, user_id: str, text: str) -> None:
    """運営者への知らせを1行足す。kind：amount・place（API の見張り）、admin（管理画面で止めた・開け直した。ADR 0054 判断5）。"""
    path = alerts_path(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"at": now.astimezone(timezone.utc).isoformat(), "kind": kind, "user_id": user_id, "text": text}
    with path.open("a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_stopped(path: Path) -> dict[str, dict]:
    """止めた人：{人の ID: {"reason": 理由, "at": 時刻}}。壊れたファイルは例外にする（黙って開けない）。"""
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("stopped", {})


def _replace_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def stop_user(path: Path, user_id: str, reason: str, now: datetime) -> None:
    stopped = load_stopped(path)
    stopped[user_id] = {"reason": reason, "at": now.astimezone(timezone.utc).isoformat()}
    _replace_json(path, {"stopped": stopped})


def unstop_user(path: Path, user_id: str) -> bool:
    stopped = load_stopped(path)
    if user_id not in stopped:
        return False
    del stopped[user_id]
    _replace_json(path, {"stopped": stopped})
    return True


def place_of(address: str | None) -> str | None:
    """IP アドレスを、まとまり（IPv4 は /24、IPv6 は /48）にする。家の IP が少し変わるたびに知らせないように。読めなければ None。"""
    try:
        parsed = ipaddress.ip_address((address or "").strip())
    except ValueError:
        return None
    return str(ipaddress.ip_network(f"{parsed}/{24 if parsed.version == 4 else 48}", strict=False))


@dataclass
class _Amount:
    rows: int = 0
    texts: int = 0


@dataclass(frozen=True)
class Limits:
    hourly_rows: int
    hourly_texts: int
    daily_rows: int
    daily_texts: int


class Guard:
    """量を数えて知らせる。起動したときに、今の時間と今日の分を問い合わせの記録から読み直す（動かし直しで、同じ知らせをくり返さないように）。"""

    def __init__(self, data: Path, log_path: Path, limits: Limits, tz: tzinfo) -> None:
        self.data, self.log_path, self.limits, self.tz = Path(data), log_path, limits, tz
        self._lock = threading.Lock()
        self._hour: datetime | None = None
        self._by_hour: dict[str, _Amount] = {}
        self._by_day: dict[str, _Amount] = {}
        path = places_path(self.data)
        self._places: dict[str, dict[str, str]] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def is_stopped(self, user_id: str) -> bool:
        return user_id in load_stopped(stopped_path(self.data))

    def _roll(self, now: datetime) -> None:
        local = now.astimezone(self.tz)
        hour = local.replace(minute=0, second=0, microsecond=0)
        if hour == self._hour:
            return
        if self._hour is None:
            self._read_log(hour, local.date())
        else:
            self._by_hour = {}
            if hour.date() != self._hour.date():
                self._by_day = {}
        self._hour = hour

    def _read_log(self, hour: datetime, day: date) -> None:
        if not self.log_path.is_file():
            return
        with self.log_path.open(encoding="utf-8") as file:
            for line in file:
                try:
                    entry = json.loads(line)
                    if entry.get("status") != 200 or not entry.get("user_id"):
                        continue
                    at = datetime.fromisoformat(entry["at"]).astimezone(self.tz)
                except (json.JSONDecodeError, KeyError, ValueError, TypeError):
                    continue
                if at.date() != day:
                    continue
                count = int(entry.get("rows") or 0)
                only_text = str(entry.get("path", "")).startswith("/v1/texts")
                rows, texts = 0 if only_text else count, int(entry.get("texts", count if only_text else 0))
                self._add(self._by_day, entry["user_id"], rows, texts)
                if at.replace(minute=0, second=0, microsecond=0) == hour:
                    self._add(self._by_hour, entry["user_id"], rows, texts)

    @staticmethod
    def _add(amounts: dict[str, _Amount], user_id: str, rows: int, texts: int) -> _Amount:
        amount = amounts.setdefault(user_id, _Amount())
        amount.rows += rows
        amount.texts += texts
        return amount

    def _alert(self, now: datetime, kind: str, user_id: str, text: str) -> None:
        write_alert(self.data, now, kind, user_id, text)

    def count(self, user_id: str, rows: int, texts: int, now: datetime) -> None:
        """渡した量を足す。目安をまたいだら知らせる。答えは止めない（rows：本文を除く行。texts：本文の件数）。"""
        limits = self.limits
        with self._lock:
            self._roll(now)
            for amounts, span, row_limit, text_limit in ((self._by_hour, "1時間", limits.hourly_rows, limits.hourly_texts),
                                                         (self._by_day, "1日", limits.daily_rows, limits.daily_texts)):
                current = amounts.get(user_id, _Amount())
                before = _Amount(current.rows, current.texts)
                after = self._add(amounts, user_id, rows, texts)
                if before.texts <= text_limit < after.texts:
                    self._alert(now, "amount", user_id, f"{span}で本文を {text_limit:,}件より多く取りました")
                if before.rows <= row_limit < after.rows:
                    self._alert(now, "amount", user_id, f"{span}で {row_limit:,}行より多く取りました")

    def note_place(self, user_id: str, address: str | None, now: datetime) -> str | None:
        """つないだ場所を確かめ、まとまりを返す。その人にとって初めての場所なら知らせる。"""
        place = place_of(address)
        if place is None:
            return None
        with self._lock:
            seen = self._places.setdefault(user_id, {})
            if place not in seen:
                seen[place] = now.astimezone(timezone.utc).isoformat()
                _replace_json(places_path(self.data), self._places)
                self._alert(now, "place", user_id, f"新しい場所（{place}）からつながりました")
        return place
