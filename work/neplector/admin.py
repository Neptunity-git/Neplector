"""見張りの管理画面（ADR 0054）。API とは別のプログラムで、機械の中（127.0.0.1:8788）でだけ待つ。

- tailscale serve が、Tailscale の中にだけ https で出す。付けてくる Tailscale-User-Login が設定の admin.tailscale_login と
  同じときだけ答える。違えば、どの道も 403
- 開くときにパスキー（指紋・顔・PIN）を求める。通ったら1時間の入場券（cookie）を渡す
- 止める・開け直すは確かめの画面を1回はさむ。開け直すときは、入場券があっても、その場でもう一度パスキー
- 止めた・開け直したら alerts.jsonl に書き、bot が運営者に DM で知らせる（0041 と同じ道）
- 出さないもの：会話の本文・止めた理由以外の文・除外の一覧（private.db）。名前は名簿（shared.db の members）から
- 外の部品は読み込まない。ページに書く JavaScript は、パスキーをブラウザに頼むものと、タブ・並べ替え・グラフの値を出す短いものだけ
- 画面はタブ5つ（概要・人・量・機械・記録）。グラフは機械の中で SVG にする（ADR 0056。部品は admin_page.py）
- 5分ごとに機械の様子を data/admin/machine-history.jsonl に1行書く（keep_history。ADR 0056 判断3）
"""

from __future__ import annotations

import hashlib
import html
import json
import secrets
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import parse_qs, quote, urlsplit

from . import admin_page as page
from .admin_page import Cell, esc, size as _size
from .admin_usage import Amount, PersonUsage, heatmap, hourly_today, kind_of, read_jsonl, recent, summarize
from .api import open_ro
from .api_guard import alerts_path, load_stopped, places_path, stop_user, stopped_path, unstop_user, write_alert
from .api_keys import ApiKey, keys_path, load_keys
from .config import Config
from .machine_history import history_path, read_history, record, snapshot
from .machine_status import Machine, read_machine
from .passkey import (
    Challenges, PasskeyError, StoredPasskey, add_passkey, b64url, enroll_path, enroll_token_valid, from_b64url, load_passkeys,
    passkeys_path, set_sign_count, use_enroll_token, verify_assertion, verify_registration,
)

HOST = "127.0.0.1"
COOKIE = "__Host-neplector-admin"   # __Host-：https でだけ送られ、ほかの住所からは付けられない
SESSION_LIFETIME = timedelta(hours=1)
BODY_LIMIT = 64 * 1024
REASON_LIMIT = 200
HISTORY_EVERY = 300      # 機械の様子を書く間（秒）
GB = 1024 ** 3


@dataclass
class Response:
    status: int
    body: bytes = b""
    content_type: str = "text/html; charset=utf-8"
    headers: list[tuple[str, str]] = field(default_factory=list)


class Sessions:
    """入場券。プログラムの中だけに持つ（動かし直すと、みな入り直し）。券ごとに、フォームの確かめの値（csrf）を持つ。"""

    LIMIT = 20

    def __init__(self) -> None:
        self._items: dict[str, tuple[str, datetime]] = {}

    def issue(self, now: datetime) -> str:
        self._items = {token: item for token, item in self._items.items() if item[1] > now}
        while len(self._items) >= self.LIMIT:
            self._items.pop(next(iter(self._items)))
        token = secrets.token_urlsafe(32)
        self._items[token] = (secrets.token_urlsafe(24), now + SESSION_LIFETIME)
        return token

    def csrf(self, token: str | None, now: datetime) -> str | None:
        """券が生きていれば、その確かめの値。無ければ None。"""
        item = self._items.get(token or "")
        if item is None or item[1] <= now:
            return None
        return item[0]

    def drop(self, token: str | None) -> None:
        self._items.pop(token or "", None)


@dataclass
class _View:
    """画面を組み立てる間だけ使う、時差・今・名前・人ごとの色。"""
    tz: tzinfo
    now: datetime
    names: dict[str, str]
    groups: list[page.Group]

    def name(self, user: str) -> str:
        return self.names.get(user) or user or "—"

    def moment(self, value: datetime | str | None) -> datetime | None:
        try:
            moment = datetime.fromisoformat(value) if isinstance(value, str) else value
        except ValueError:
            return None
        if not isinstance(moment, datetime):
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)

    def when(self, value: datetime | str | None) -> str:
        moment = self.moment(value)
        return moment.astimezone(self.tz).strftime("%m/%d %H:%M") if moment else "—"

    def cell(self, value: datetime | str | None) -> Cell:
        """表の時刻の欄（見せる文, 並べ替えの値）。"""
        moment = self.moment(value)
        return (self.when(value), moment.timestamp() if moment else 0)


def _sum(amounts) -> Amount:
    total = Amount()
    for amount in amounts:
        total.rows += amount.rows
        total.texts += amount.texts
        total.requests += amount.requests
        if amount.bytes is not None:
            total.bytes = (total.bytes or 0) + amount.bytes
    return total


def keep_history(app: AdminApp, stop: threading.Event, every: float = HISTORY_EVERY) -> None:
    """機械の様子を、every 秒ごとに書き続ける（管理画面のプログラムの中の小さな係。ADR 0056 判断3）。stop が立つと終わる。"""
    while True:
        app.record_machine()
        if stop.wait(every):
            return


def service_states(names: tuple[str, ...]) -> dict[str, str]:
    """systemctl is-active の答え（active・inactive・failed など）。sudo は要らない。読めなければ「不明」。"""
    result = {}
    for name in names:
        try:
            done = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=5)
            result[name] = done.stdout.strip() or "不明"
        except (OSError, subprocess.SubprocessError):
            result[name] = "不明"
    return result


def _cookie(header: str | None, name: str) -> str | None:
    for part in (header or "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return None


def _user_id(value: object) -> str | None:
    """Discord のユーザー ID（数字だけ）。違えば None。"""
    return value if isinstance(value, str) and value.isdigit() and len(value) <= 25 else None


class AdminApp:
    """問い合わせ1つを受けて Response を返す。HTTP から切り離してテストできるようにしてある。"""

    def __init__(self, config: Config, data: Path, machine: Callable[[], Machine] | None = None,
                 services: Callable[[tuple[str, ...]], dict[str, str]] = service_states) -> None:
        self.config, self.data = config, Path(data)
        self.settings = config.admin
        self.challenges = Challenges()
        self.sessions = Sessions()
        self._lock = threading.Lock()   # 合言葉・入場券・ファイルの読み書きを、1つずつ行う（使うのは1人だけなので遅くならない）
        disks = [Path("/"), self.data]
        if config.backup_dir:
            backup = Path(config.backup_dir)
            disks.append(backup if backup.is_absolute() else self.data / backup)
        self.machine = machine or (lambda: read_machine(disks=[disk for disk in disks if disk.exists()]))
        self.services = services

    # ---- 入口 ----

    def handle(self, method: str, target: str, headers: Mapping[str, str], body: bytes = b"", now: datetime | None = None) -> Response:
        now = now or datetime.now(timezone.utc)
        headers = {key.lower(): value for key, value in headers.items()}
        settings = self.settings
        # 1. Tailscale のアカウント。設定が無ければ、誰にも答えない
        if not settings.tailscale_login or not settings.origin or headers.get("tailscale-user-login") != settings.tailscale_login:
            return self._plain(403, "入れません")
        # 2. POST は、この画面のページから送られたものだけ（ほかのページに押させない）
        if method == "POST" and headers.get("origin") != settings.origin:
            return self._plain(403, "入れません")
        if len(body) > BODY_LIMIT:
            return self._plain(413, "大きすぎます")
        parts = urlsplit(target)
        path, query = parts.path, parse_qs(parts.query)
        token = _cookie(headers.get("cookie"), COOKIE)
        with self._lock:
            try:
                return self._route(method, path, query, body, token, now)
            except PasskeyError as error:
                print(f"管理画面：パスキーを断りました（{error}）", file=sys.stderr, flush=True)
                return self._json(403, {"error": "パスキーを確かめられませんでした。もう一度試してください"})

    def _route(self, method: str, path: str, query: dict, body: bytes, token: str | None, now: datetime) -> Response:
        csrf = self.sessions.csrf(token, now)
        if path.startswith("/enroll/"):
            return self._enroll(method, path.removeprefix("/enroll/"), body, now)
        if method == "GET":
            if path == "/":
                return self._dashboard(csrf, now) if csrf else self._login_page()
            if path in ("/stop", "/unstop"):
                user = _user_id((query.get("user") or [""])[0])
                if not csrf:
                    return self._redirect("/")
                if user is None:
                    return self._plain(400, "人の ID が違います")
                return self._stop_page(user, csrf) if path == "/stop" else self._unstop_page(user, csrf)
            return self._plain(404, "ありません")
        if method != "POST":
            return self._plain(405, "使えない方法です")
        if path == "/login/options":
            return self._json(200, self._assertion_options("login", now))
        if path == "/login":
            self._check_assertion(self._body_json(body), "login", now)
            session = self.sessions.issue(now)
            response = self._json(200, {"ok": True})
            response.headers.append(("Set-Cookie", f"{COOKIE}={session}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={int(SESSION_LIFETIME.total_seconds())}"))
            return response
        if path == "/logout":
            self.sessions.drop(token)
            response = self._redirect("/")
            response.headers.append(("Set-Cookie", f"{COOKIE}=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0"))
            return response
        if path == "/stop":
            form = {key: values[0] for key, values in parse_qs(body.decode("utf-8", errors="replace")).items()}
            if not csrf or not secrets.compare_digest(form.get("csrf", ""), csrf):
                return self._plain(403, "入場券が切れています。開き直してください")
            user = _user_id(form.get("user"))
            reason = " ".join(form.get("reason", "").split())[:REASON_LIMIT] or "管理画面から止めました"
            if user is None:
                return self._plain(400, "人の ID が違います")
            stop_user(stopped_path(self.data), user, reason, now)
            write_alert(self.data, now, "admin", user, "管理画面から止めました。次の問い合わせから、この人のすべてのキーが使えません")
            return self._redirect("/")
        if path in ("/unstop/options", "/unstop"):
            request = self._body_json(body)
            user = _user_id(request.get("user"))
            if not csrf or not secrets.compare_digest(str(request.get("csrf", "")), csrf):
                return self._json(403, {"error": "入場券が切れています。開き直してください"})
            if user is None:
                return self._json(400, {"error": "人の ID が違います"})
            if path == "/unstop/options":
                return self._json(200, self._assertion_options(f"unstop:{user}", now))
            self._check_assertion(request, f"unstop:{user}", now)   # 入場券があっても、その場でもう一度
            done = unstop_user(stopped_path(self.data), user)
            if done:
                write_alert(self.data, now, "admin", user, "管理画面から開け直しました（パスキーで確かめました）。次の問い合わせから使えます")
            return self._json(200, {"ok": True, "changed": done})
        return self._plain(404, "ありません")

    # ---- パスキー ----

    def _body_json(self, body: bytes) -> dict:
        try:
            value = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise PasskeyError("送られた形が読めません") from error
        if not isinstance(value, dict):
            raise PasskeyError("送られた形が違います")
        return value

    def _assertion_options(self, purpose: str, now: datetime) -> dict:
        passkeys = load_passkeys(passkeys_path(self.data))
        challenge = self.challenges.issue(purpose, now)
        return {"challenge": b64url(challenge), "rpId": self.settings.rp_id, "allow": [item.credential_id for item in passkeys]}

    def _check_assertion(self, request: dict, purpose: str, now: datetime) -> StoredPasskey:
        path = passkeys_path(self.data)
        stored = next((item for item in load_passkeys(path) if item.credential_id == request.get("id")), None)
        client = from_b64url(request.get("clientDataJSON"))
        challenge = self.challenges.take(client, purpose, now)   # 先に使い切る（失敗しても、同じ合言葉は二度と使えない）
        if stored is None:
            raise PasskeyError("登録していないパスキーです")
        count = verify_assertion(from_b64url(stored.public_key), stored.sign_count, client, from_b64url(request.get("authenticatorData")),
                                 from_b64url(request.get("signature")), challenge, self.settings.origin, self.settings.rp_id)
        set_sign_count(path, stored.credential_id, count)
        return stored

    def _enroll(self, method: str, rest: str, body: bytes, now: datetime) -> Response:
        token, _, action = rest.partition("/")
        if not enroll_token_valid(enroll_path(self.data), token, now):
            return self._plain(404, "この登録の住所は、使えないか切れています。機械の上で neplector admin passkey add を打ち直してください")
        purpose = "enroll:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
        if method == "GET" and not action:
            return self._page("パスキーの登録", ENROLL_HTML, script=ENROLL_JS)
        if method == "POST" and action == "options":
            challenge = self.challenges.issue(purpose, now)
            return self._json(200, {"challenge": b64url(challenge), "rpId": self.settings.rp_id, "userId": b64url(secrets.token_bytes(16)),
                                    "exclude": [item.credential_id for item in load_passkeys(passkeys_path(self.data))]})
        if method == "POST" and not action:
            request = self._body_json(body)
            client = from_b64url(request.get("clientDataJSON"))
            challenge = self.challenges.take(client, purpose, now)
            new = verify_registration(client, from_b64url(request.get("attestationObject")), challenge, self.settings.origin, self.settings.rp_id)
            try:
                stored = add_passkey(passkeys_path(self.data), new, str(request.get("label", "")), now)
            except ValueError as error:
                return self._json(400, {"error": str(error)})
            use_enroll_token(enroll_path(self.data), token, now)
            write_alert(self.data, now, "admin", "-", f"管理画面のパスキー「{stored.label}」を登録しました")
            return self._json(200, {"ok": True})
        return self._plain(404, "ありません")

    # ---- 画面 ----

    def _login_page(self) -> Response:
        if not load_passkeys(passkeys_path(self.data)):
            return self._page("Neplector の見張り", "<h1>Neplector の見張り</h1><p>パスキーがまだありません。機械の上で "
                              "<code>neplector admin passkey add</code> を打ち、出た住所をこの端末で開いてください。</p>")
        return self._page("Neplector の見張り", LOGIN_HTML, script=LOGIN_JS)

    def _stop_page(self, user: str, csrf: str) -> Response:
        name = html.escape(self._names([user]).get(user, ""))
        content = (f"<h1>⛔ {name or user} を止めますか？</h1><p>次の問い合わせから、この人のすべてのキーが使えなくなります（消しはしません）。"
                   f"止めたことは運営者に DM で知らせます。</p>"
                   f"<form method='post' action='/stop'><input type='hidden' name='user' value='{user}'>"
                   f"<input type='hidden' name='csrf' value='{html.escape(csrf)}'>"
                   f"<label>理由（自分のメモ。本人には見せません）<input name='reason' maxlength='{REASON_LIMIT}'></label>"
                   f"<p><button class='danger'>止める</button> <a href='/'>やめる</a></p></form>")
        return self._page("止める", content)

    def _unstop_page(self, user: str, csrf: str) -> Response:
        name = html.escape(self._names([user]).get(user, ""))
        content = (f"<h1>{name or user} を開け直しますか？</h1><p>開け直すときは、もう一度パスキーで確かめます。開け直したことは運営者に DM で知らせます。</p>"
                   f"<p><button id='go' data-user='{user}' data-csrf='{html.escape(csrf)}'>パスキーで確かめて開け直す</button> <a href='/'>やめる</a></p>"
                   f"<p id='message' role='status'></p>")
        return self._page("開け直す", content, script=UNSTOP_JS)

    def _names(self, users: list[str]) -> dict[str, str]:
        if not users:
            return {}
        try:
            with closing(open_ro(self.data / "shared.db")) as shared:
                marks = ",".join("?" * len(users))
                return dict(shared.execute(f"SELECT user_id, display_name FROM members WHERE user_id IN ({marks})", users).fetchall())
        except sqlite3.Error:
            return {}

    def _dashboard(self, csrf: str, now: datetime) -> Response:
        tz = self.config.tz
        entries = read_jsonl(self.data / "logs" / "api-access.jsonl")
        people = summarize(entries, now, tz)
        keys = load_keys(keys_path(self.data))
        stopped = load_stopped(stopped_path(self.data))
        places_file = places_path(self.data)
        places: dict = json.loads(places_file.read_text(encoding="utf-8")) if places_file.is_file() else {}
        users = sorted({*people, *(key.user_id for key in keys), *stopped})
        names = self._names(users)
        machine = self.machine()
        services = self.services(self.settings.services)
        alerts = list(reversed(read_jsonl(alerts_path(self.data))))[:30]
        view = _View(tz, now, names, page.groups_of(users, names))
        # キーごと：記録の各行のキーの先頭（prefix）を人の ID の代わりにして、同じ集計を使う（ADR 0056 判断4）
        keyed = [{**entry, "user_id": entry["prefix"]} for entry in entries if isinstance(entry.get("prefix"), str) and entry["prefix"]]
        key_usage = summarize(keyed, now, tz)
        known = {key.prefix: f"{key.label}（{view.name(key.user_id)}）" for key in keys}
        key_names = {prefix: known.get(prefix, f"消したキー {prefix}…") for prefix in {*key_usage, *known}}
        machine_now, machine_trends = self._machine_html(view, machine, services)
        alerts_html, requests_html = self._log_tab(view, entries, alerts)

        sections = {
            "overview": self._overview(view, people, stopped, machine, services, alerts),
            "access/people": self._people_tab(view, users, people, keys, stopped, places),
            "access/keys": self._keys_tab(view, keys, key_usage, key_names),
            "access/alerts": alerts_html,
            "access/requests": requests_html,
            "machine/now": machine_now,
            "machine/trends": machine_trends,
            "analysis/amount": self._amount_tab(view, entries, people, keyed, key_usage, key_names),
            "analysis/kinds": self._kinds_tab(view, entries),
            "analysis/when": self._heat(view, entries),
        }
        content = (f"<header><h1>Neplector の見張り</h1><form method='post' action='/logout'><button>閉じる</button></form></header>"
                   f"<p class='note'>{now.astimezone(tz).strftime('%m/%d %H:%M')} 時点・入場券は1時間</p>{page.tabs(sections)}")
        return self._page("Neplector の見張り", content, script=page.DASHBOARD_JS)

    def _amount_text(self, value: Amount, rows_limit: int, texts_limit: int) -> str:
        parts = (f"{value.rows:,}行", f"本文 {value.texts:,}件", _size(value.bytes), f"{value.requests:,}回")
        text = "・".join(f"<span class='nowrap'>{part}</span>" for part in parts)
        return f"<span class='warn'>⚠️ {text}</span>" if value.rows > rows_limit or value.texts > texts_limit else text

    def _over(self, usage: PersonUsage) -> list[str]:
        limits = self.config.api
        result = []
        if usage.hour.rows > limits.hourly_row_alert or usage.hour.texts > limits.hourly_text_alert:
            result.append("今の1時間の量が目安を超えています")
        if usage.today.rows > limits.daily_row_alert or usage.today.texts > limits.daily_text_alert:
            result.append("今日の量が目安を超えています")
        return result

    # ---- タブ：概要 ----

    def _overview(self, view: _View, people: dict[str, PersonUsage], stopped: dict, machine: Machine,
                  services: dict[str, str], alerts: list[dict]) -> str:
        notes = []
        for name, state in services.items():
            if state != "active":
                notes.append(f"<li class='bad'>❌ {esc(name)} が動いていません（{esc(state)}）</li>")
        for user, usage in people.items():
            for text in self._over(usage):
                notes.append(f"<li class='warn'>⚠️ {esc(view.name(user))}：{text}</li>")
        for user in stopped:
            notes.append(f"<li>⛔ {esc(view.name(user))} を止めています</li>")
        for disk in machine.disks:
            if disk.total and disk.used / disk.total > 0.85:
                notes.append(f"<li class='warn'>⚠️ ディスク {esc(disk.path)} の残りが {_size(disk.free)} です</li>")
        if machine.on_mains is False:
            notes.append("<li class='warn'>⚠️ 電源につながっていません</li>")
        if machine.temperatures and max(value for _, value in machine.temperatures) >= 80:
            notes.append(f"<li class='warn'>⚠️ 温度が {max(value for _, value in machine.temperatures):.0f}℃ です</li>")
        status = "<ul class='status'>" + ("".join(notes) or "<li class='ok'>✅ 気になることはありません</li>") + "</ul>"

        today = Amount()
        for usage in people.values():
            for field_name in ("rows", "texts", "requests"):
                setattr(today, field_name, getattr(today, field_name) + getattr(usage.today, field_name))
        failures = sum(usage.failures_today for usage in people.values())
        used = sum(1 for usage in people.values() if usage.today.requests)
        tiles = page.tiles([("今日の問い合わせ", f"{today.requests:,}回", ""), ("今日の行", f"{today.rows:,}", ""),
                            ("今日の本文", f"{today.texts:,}件", ""), ("今日の失敗", f"{failures:,}回", ""), ("今日使った人", f"{used}人", "")])
        latest = "".join(f"<li><span class='nowrap'>{view.when(entry.get('at'))}</span>　{esc(view.name(str(entry.get('user_id', ''))))}："
                         f"{esc(entry.get('text', ''))}</li>" for entry in alerts[:5])
        return (f"{status}{tiles}<div class='card'><h3>最近の知らせ</h3><ul class='plain'>{latest or '<li>まだありません</li>'}</ul>"
                f"<p class='note'><a href='#access/alerts'>アクセス制御の「知らせ」で全部を見る</a></p></div>")

    # ---- タブ：人 ----

    def _people_tab(self, view: _View, users: list[str], people: dict[str, PersonUsage], keys: list[ApiKey],
                    stopped: dict, places: dict) -> str:
        limits = self.config.api
        cards = []
        for user in users:
            usage = people.get(user) or PersonUsage(user, Amount(), Amount(), [], None, 0)
            own_keys = [key for key in keys if key.user_id == user]
            seen = sorted((places.get(user) or {}).items(), key=lambda item: item[1], reverse=True)[:3]
            if user in stopped:
                state = (f"<p class='stopped'>⛔ 止めています（{view.when(stopped[user].get('at'))}・{esc(stopped[user].get('reason', ''))}）</p>")
                button = f"<a class='button' href='/unstop?user={quote(user)}'>開け直す</a>"
            else:
                state, button = "", f"<a class='button danger' href='/stop?user={quote(user)}'>止める</a>"
            key_list = "<br>".join(f"{esc(key.label)} <small>（{esc(key.prefix)}…）</small>" for key in own_keys) or "なし"
            place_list = "<br>".join(esc(place) for place, _ in seen) or "—"
            last = usage.last_used.astimezone(timezone.utc).isoformat() if usage.last_used else ""
            cards.append(
                f"<article data-today='{usage.today.rows + usage.today.texts}' data-last='{esc(last)}' data-name='{esc(view.name(user))}' "
                f"data-stopped='{1 if user in stopped else 0}'>"
                f"<h3>{esc(view.names.get(user, '（名簿に無い人）'))} <small>{user}</small></h3>{state}<dl class='facts'>"
                f"<dt>今の1時間</dt><dd>{self._amount_text(usage.hour, limits.hourly_row_alert, limits.hourly_text_alert)}</dd>"
                f"<dt>今日</dt><dd>{self._amount_text(usage.today, limits.daily_row_alert, limits.daily_text_alert)}</dd>"
                f"<dt>最後に使った</dt><dd>{view.when(usage.last_used)}</dd>"
                f"<dt>今日の失敗</dt><dd>{usage.failures_today}回</dd>"
                f"<dt>キー</dt><dd>{key_list}</dd><dt>場所</dt><dd>{place_list}</dd></dl>{button}</article>")
        if not cards:
            return "<p>まだ誰も使っていません</p>"
        toolbar = ("<div class='toolbar'><label for='person-sort'>並べ替え</label><select id='person-sort'>"
                   "<option value='today'>今日の量が多い順</option><option value='last'>最後に使ったのが新しい順</option>"
                   "<option value='name'>名前の順</option><option value='stopped'>止めている人が先</option></select></div>")
        return f"{toolbar}<div class='people'>{''.join(cards)}</div>"

    # ---- タブ：量 ----

    def _amount_tab(self, view: _View, entries: list[dict], people: dict[str, PersonUsage], keyed: list[dict],
                    key_usage: dict[str, PersonUsage], key_names: dict[str, str]) -> str:
        """30日・今日の時間ごと・今日の量を「人ごと」と「キーごと」の2通り作り、ボタンで切り替える（ADR 0056 判断4）。"""
        key_groups = page.groups_of(sorted(key_names), key_names, unit="個")
        by_person = self._usage_charts(view, entries, people, view.groups, view.names, "人ごと")
        by_key = self._usage_charts(view, keyed, key_usage, key_groups, key_names, "キーごと")
        picker = ("<div class='toolbar pick-bar' role='group' aria-label='色分け'><span class='note'>色分け</span>"
                  "<button type='button' data-pick='person' aria-pressed='true'>人ごと</button>"
                  "<button type='button' data-pick='key' aria-pressed='false'>キーごと</button></div>")
        return (f"{picker}<div class='charts'><div class='view' data-view='person'>{by_person}</div>"
                f"<div class='view' data-view='key'>{by_key}</div></div>")

    def _usage_charts(self, view: _View, entries: list[dict], people: dict[str, PersonUsage], groups: list[page.Group],
                      labels: dict[str, str], kind: str) -> str:
        """30日の量・今日の時間ごと・今日の量。entries と people の user_id は、人の ID かキーの先頭（kind が「人ごと」か「キーごと」）。
        labels は、その ID の見せる名前。"""
        def per_group(amounts: dict[str, Amount]) -> list[float]:
            return [sum(amounts[user].rows for user in group.users if user in amounts) for group in groups]

        def shown(present: set[str]) -> list[page.Group]:
            return [group for group in groups if present & set(group.users)]

        # 30日の量（日ごとの積み上げ・人ごとに色分け）
        days = [day for day, _ in next(iter(people.values())).days] if people else []
        daily = [{user: dict(usage.days)[day] for user, usage in people.items()} for day in days]
        totals = [_sum(amounts.values()) for amounts in daily]
        tips = [f"{day.strftime('%m/%d')}：合計 {total.rows:,}行・本文 {total.texts:,}件・{total.requests:,}回"
                + "".join(f"／{group.label} {sum(amounts[user].rows for user in group.users if user in amounts):,}行"
                          for group in groups if any(amounts.get(user, Amount()).requests for user in group.users))
                for day, total, amounts in zip(days, totals, daily)]
        active = {user for user, usage in people.items() if any(amount.requests for _, amount in usage.days)}
        if days:
            svg = page.columns([day.strftime("%m/%d") for day in days], groups, [per_group(amounts) for amounts in daily], tips,
                               {i for i in range(len(days)) if (len(days) - 1 - i) % 7 == 0}, "30日の量（行）")
            rows = [[(day.strftime("%m/%d"), day.isoformat()), (f"{total.rows:,}", total.rows), (f"{total.texts:,}", total.texts),
                     (f"{total.requests:,}", total.requests)] + [(f"{value:,.0f}", value) for value in per_group(amounts)]
                    for day, total, amounts in zip(days, totals, daily)][::-1]
            month = page.figure(f"30日の量（{kind}）", svg, f"日ごとの行の数。色は{kind}。本文の件数は表と、触れたときの値に出ます",
                                page.legend(shown(active)),
                                page.table(["日付", "行", "本文", "回数"] + [group.label for group in groups], rows))
        else:
            month = f"<div class='card'><h3>30日の量（{kind}）</h3><p class='note'>まだ問い合わせがありません</p></div>"

        # 今日の時間ごと
        hourly = hourly_today(entries, view.now, view.tz)
        hours = [{user: values[hour] for user, values in hourly.items()} for hour in range(24)]
        hour_totals = [_sum(amounts.values()) for amounts in hours]
        tips = [f"{hour}時台：合計 {total.rows:,}行・本文 {total.texts:,}件・{total.requests:,}回"
                + "".join(f"／{group.label} {sum(amounts[user].rows for user in group.users if user in amounts):,}行"
                          for group in groups if any(amounts.get(user, Amount()).requests for user in group.users))
                for hour, (total, amounts) in enumerate(zip(hour_totals, hours))]
        svg = page.columns([f"{hour}時" for hour in range(24)], groups, [per_group(amounts) for amounts in hours], tips, {0, 6, 12, 18},
                           "今日の時間ごとの量（行）", height=150)
        rows = [[(f"{hour}時", hour), (f"{total.rows:,}", total.rows), (f"{total.texts:,}", total.texts), (f"{total.requests:,}", total.requests)]
                for hour, total in enumerate(hour_totals) if total.requests]
        today = page.figure(f"今日の時間ごと（{kind}）", svg, f"時間ごとの行の数。色は{kind}", page.legend(shown(set(hourly))),
                            page.table(["時", "行", "本文", "回数"], rows))

        # 今日の量（人ごと・キーごと）
        bars = page.hbars([(labels.get(user) or user, usage.today.rows + usage.today.texts, f"{usage.today.rows:,}行・本文 {usage.today.texts:,}件")
                           for user, usage in people.items() if usage.today.requests])
        person = f"<div class='card'><h3>{kind}の今日の量</h3><p class='note'>棒の長さは、行と本文の件数を足したもの</p>{bars}</div>"
        return month + today + person

    def _heat(self, view: _View, entries: list[dict]) -> str:
        # ヒートマップ（日付×時刻の問い合わせの数）
        grid = heatmap(entries, view.now, view.tz)
        svg, scale = page.heatmap(grid, "日付×時刻の問い合わせの数")
        rows = [[(day.strftime("%m/%d"), day.isoformat()), (f"{sum(counts):,}", sum(counts))] + [(f"{count:,}" if count else "", count) for count in counts]
                for day, counts in reversed(grid)]
        heat = page.figure("いつ使われているか", svg, "30日の、日付×時刻の問い合わせの数（断られたものも数える）。濃いほど多い", scale,
                           page.table(["日付", "合計"] + [f"{hour}時" for hour in range(24)], rows))
        return heat

    def _kinds_tab(self, view: _View, entries: list[dict]) -> str:
        """情報の種類（API の窓口ごと。表は表の名前ごと）の人気（ADR 0056 判断5）。数えるのは、うまく返せた問い合わせ（200）だけ
        （断られた問い合わせの、ありもしない表の名前で種類が増えないように）。"""
        ok = [entry for entry in entries if entry.get("status") == 200]
        kinded = [{**entry, "who": entry.get("user_id"), "user_id": kind_of(str(entry.get("path") or ""))} for entry in ok]
        usage = summarize(kinded, view.now, view.tz)
        totals = {kind: _sum(amount for _, amount in item.days) for kind, item in usage.items()}
        totals = {kind: total for kind, total in totals.items() if total.requests}
        if not totals:
            return "<p class='note'>この30日、うまく返せた問い合わせがありません</p>"
        ranking = page.hbars([(kind, total.requests, f"{total.requests:,}回・{total.rows:,}行") for kind, total in totals.items()])
        rank = (f"<div class='card'><h3>30日でよく使われた種類</h3><p class='note'>棒の長さは問い合わせの回数。"
                f"表は表の名前ごと。うまく返せた問い合わせだけを数えます</p>{ranking}</div>")

        groups = page.groups_of(sorted(totals), {kind: kind for kind in totals}, unit="種類")
        days = [day for day, _ in next(iter(usage.values())).days]
        daily = [{kind: dict(item.days)[day] for kind, item in usage.items()} for day in days]
        values = [[sum(amounts[kind].requests for kind in group.users if kind in amounts) for group in groups] for amounts in daily]
        tips = [f"{day.strftime('%m/%d')}：合計 {sum(column):,}回" + "".join(f"／{group.label} {value:,}回" for group, value in zip(groups, column) if value)
                for day, column in zip(days, values)]
        svg = page.columns([day.strftime("%m/%d") for day in days], groups, values, tips,
                           {i for i in range(len(days)) if (len(days) - 1 - i) % 7 == 0}, "30日の回数（情報の種類ごと）")
        rows = [[(day.strftime("%m/%d"), day.isoformat()), (f"{sum(column):,}", sum(column))] + [(f"{value:,}", value) for value in column]
                for day, column in zip(days, values)][::-1]
        trend = page.figure("30日の回数（情報の種類ごと）", svg, "日ごとの問い合わせの回数。色は情報の種類", page.legend(groups),
                            page.table(["日付", "合計"] + [group.label for group in groups], rows))

        oldest = days[0]
        matrix: dict[str, dict[str, int]] = {}
        for entry in kinded:
            moment = view.moment(entry.get("at"))
            if not entry.get("who") or moment is None or not oldest <= moment.astimezone(view.tz).date() <= days[-1]:
                continue
            counts = matrix.setdefault(str(entry["who"]), {})
            counts[entry["user_id"]] = counts.get(entry["user_id"], 0) + 1
        kinds = sorted(totals, key=lambda kind: -totals[kind].requests)
        rows = [[(esc(view.name(user)), view.name(user))] + [(f"{counts.get(kind, 0):,}", counts.get(kind, 0)) for kind in kinds]
                for user, counts in matrix.items()]
        who = (f"<div class='card'><h3>誰がどの種類を使うか</h3><p class='note'>30日の問い合わせの回数。列の見出しを押すと並べ替わります</p>"
               f"{page.table(['人'] + kinds, rows)}</div>")
        return f"<div class='charts'>{rank}{trend}</div>{who}"

    def _keys_tab(self, view: _View, keys: list[ApiKey], key_usage: dict[str, PersonUsage], key_names: dict[str, str]) -> str:
        """キーの一覧（ADR 0056 判断5）。今あるキーと、記録にだけ残る消したキー。"""
        owners = {key.prefix: key for key in keys}
        rows = []
        for prefix in sorted(key_names):
            key = owners.get(prefix)
            usage = key_usage.get(prefix) or PersonUsage(prefix, Amount(), Amount(), [], None, 0)
            month = _sum(amount for _, amount in usage.days)
            name = key.label if key else "消したキー"
            owner = view.name(key.user_id) if key else "—"
            rows.append([(esc(name), name), (esc(owner), owner), (f"<code>{esc(prefix)}…</code>", prefix),
                         view.cell(key.created_at if key else None), view.cell(usage.last_used),
                         (f"{usage.today.rows:,}", usage.today.rows), (f"{usage.today.requests:,}", usage.today.requests),
                         (f"{month.rows:,}", month.rows), (f"{month.requests:,}", month.requests), (f"{usage.failures_today:,}", usage.failures_today)])
        if not rows:
            return "<p class='note'>キーはまだありません</p>"
        return (f"<div class='card'><h3>キーの一覧</h3><p class='note'>{len(keys)}個。記録にだけ残るキーは「消したキー」。列の見出しを押すと並べ替わります</p>"
                f"{page.table(['名前', '持ち主', '先頭', '作った日', '最後に使った', '今日の行', '今日の回数', '30日の行', '30日の回数', '今日の失敗'], rows)}</div>")

    # ---- タブ：機械 ----

    def _machine_html(self, view: _View, machine: Machine, services: dict[str, str]) -> tuple[str, str]:
        lines = []
        for name, state in services.items():
            mark, cls = ("✅", "") if state == "active" else ("❌", " class='bad'")
            lines.append(f"<li{cls}>{mark} {esc(name)}：{esc(state)}</li>")
        status = "<ul class='status'>" + "".join(lines) + "</ul>" if lines else ""

        tiles = []
        if machine.load is not None:
            per = f"（CPU {machine.cpus}個）" if machine.cpus else ""
            tiles.append(("負荷（1分）", f"{machine.load[0]:.2f}", f"5分 {machine.load[1]:.2f}・15分 {machine.load[2]:.2f}{per}"))
        if machine.memory_total and machine.memory_available is not None:
            used = machine.memory_total - machine.memory_available
            tiles.append(("メモリ", f"{used / machine.memory_total * 100:.0f}%", f"{_size(used)} / {_size(machine.memory_total)}"))
        for disk in machine.disks:
            tiles.append((f"ディスク {disk.path}", f"残り {_size(disk.free)}", f"全体 {_size(disk.total)}"))
        if machine.temperatures:
            hottest = max(machine.temperatures, key=lambda item: item[1])
            tiles.append(("いちばん高い温度", f"{hottest[1]:.0f}℃", esc(hottest[0])))
        for battery in machine.batteries:
            sub = "・".join(part for part in (f"傷み具合 {battery.health}%" if battery.health is not None else "",
                                              f"充電 {battery.cycles}回" if battery.cycles is not None else "") if part)
            value = f"{battery.capacity}%" if battery.capacity is not None else "—"
            tiles.append((f"バッテリー {battery.name}", value, "<br>".join(part for part in (esc(battery.status or ""), sub) if part)))
        if machine.on_mains is not None:
            tiles.append(("電源", "つながっている" if machine.on_mains else "⚠️ つながっていない", ""))
        if machine.uptime_seconds is not None:
            tiles.append(("動き続けて", f"{int(machine.uptime_seconds // 86400)}日 {int(machine.uptime_seconds % 86400 // 3600)}時間", ""))
        now_html = page.tiles([(label, esc(value), sub) for label, value, sub in tiles]) if tiles else "<p>読めませんでした</p>"

        times, hourly = page.hourly_machine(read_history(history_path(self.data), view.now), view.now, view.tz)
        note = "1時間ごとの平均・7日分（5分ごとに記録）"

        def chart(title: str, key: str, fmt, **options) -> str:
            values = [hour.get(key) for hour in hourly]
            svg = page.lines(times, [page.Group(title, 1, ())], [values], fmt, title, **options)
            rows = [[(moment.strftime("%m/%d %H時"), moment.isoformat()), (fmt(value), round(value, 3))]
                    for moment, value in zip(times, values) if value is not None][::-1]
            return page.figure(title, svg, note, "", page.table(["時刻", title], rows))

        charts = [chart("負荷（1分）", "load", lambda v: f"{v:.2f}", high=None,
                        mark=(machine.cpus, f"CPU {machine.cpus}個") if machine.cpus else None),
                  chart("メモリ（使っている割合）", "memory", lambda v: f"{v:.0f}%", high=100)]
        paths = sorted({path for hour in hourly for path in (hour.get("disks") or {})})
        if paths:
            disk_groups = [page.Group(path, index % page.SLOTS + 1, ()) for index, path in enumerate(paths)]
            values = [[(hour.get("disks") or {}).get(path) for hour in hourly] for path in paths]
            values = [[value / GB if value is not None else None for value in series] for series in values]
            fmt = lambda v: f"{v:.4g}GB"   # noqa: E731
            svg = page.lines(times, disk_groups, values, fmt, "ディスクの空き", high=None)
            rows = [[(moment.strftime("%m/%d %H時"), moment.isoformat())] + [(fmt(series[i]) if series[i] is not None else "—", series[i] or 0) for series in values]
                    for i, moment in enumerate(times) if any(series[i] is not None for series in values)][::-1]
            charts.append(page.figure("ディスクの空き", svg, note, page.legend(disk_groups, line=True), page.table(["時刻"] + paths, rows)))
        if machine.temperatures or any(hour.get("temp") is not None for hour in hourly):
            charts.append(chart("いちばん高い温度", "temp", lambda v: f"{v:.0f}℃", low=None, high=None))
        if machine.batteries or any(hour.get("battery") is not None for hour in hourly):
            charts.append(chart("バッテリーの残り", "battery", lambda v: f"{v:.0f}%", high=100))
        return status + now_html, "<div class='charts'>" + "".join(charts) + "</div>"

    # ---- タブ：記録 ----

    def _log_tab(self, view: _View, entries: list[dict], alerts: list[dict]) -> tuple[str, str]:
        """（送った知らせ, 最近の問い合わせ）。"""
        alert_rows = [[view.cell(entry.get("at")), (esc(view.name(str(entry.get("user_id", "")))), view.name(str(entry.get("user_id", "")))),
                       (esc(entry.get("text", "")), str(entry.get("text", "")))] for entry in alerts]
        log_rows = []
        for entry in recent(entries, 50):
            status, rows, size_ = entry.get("status", ""), entry.get("rows", ""), entry.get("bytes")
            log_rows.append([view.cell(entry.get("at")), (esc(view.name(str(entry.get("user_id") or "—"))), str(entry.get("user_id") or "")),
                             (esc(str(entry.get("path", ""))[:80]), str(entry.get("path", ""))[:80]), (esc(status), status),
                             (esc(rows), rows if isinstance(rows, int) else ""), (_size(size_), size_ if isinstance(size_, int) else ""),
                             (esc(entry.get("place") or "—"), str(entry.get("place") or ""))])
        alerts_html = page.table(["時刻", "人", "内容"], alert_rows) if alert_rows else "<p class='note'>まだありません</p>"
        return (f"<div class='card'><h3>送った知らせ</h3><p class='note'>新しい30件。運営者に DM で送ったもの</p>{alerts_html}</div>",
                f"<div class='card'><h3>最近の問い合わせ</h3><p class='note'>新しい50件。列の見出しを押すと並べ替わります</p>"
                f"{page.table(['時刻', '人', '道', '結果', '行', '大きさ', '場所'], log_rows)}</div>")

    # ---- 機械の記録 ----

    def record_machine(self, now: datetime | None = None) -> None:
        """機械の様子を1行書く（ADR 0056 判断3）。書けなくても画面は止めない。"""
        now = now or datetime.now(timezone.utc)
        try:
            row = snapshot(self.machine(), now)
            with self._lock:
                record(history_path(self.data), row, now)
        except OSError as error:
            print(f"管理画面：機械の様子を書けませんでした（{error}）", file=sys.stderr, flush=True)

    # ---- 返す形 ----

    def _page(self, title: str, content: str, script: str = "") -> Response:
        nonce = secrets.token_urlsafe(16)
        document = (f"<!doctype html><html lang='ja' class='nojs'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
                    f"<title>{html.escape(title)}</title><style nonce='{nonce}'>{page.STYLE}</style></head><body><main>{content}</main>"
                    + (f"<script nonce='{nonce}'>{COMMON_JS}{script}</script>" if script else "") + "</body></html>")
        policy = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; form-action 'self'; "
                  "frame-ancestors 'none'; base-uri 'none'")
        return Response(200, document.encode("utf-8"), headers=[("Content-Security-Policy", policy)])

    @staticmethod
    def _plain(status: int, text: str) -> Response:
        return Response(status, text.encode("utf-8"), "text/plain; charset=utf-8")

    @staticmethod
    def _json(status: int, value: dict) -> Response:
        return Response(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    @staticmethod
    def _redirect(location: str) -> Response:
        return Response(303, b"", "text/plain; charset=utf-8", [("Location", location)])


def make_server(app: AdminApp, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "Neplector-Admin"
        sys_version = ""
        timeout = 30

        def _serve(self, method: str) -> None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > BODY_LIMIT:
                response = AdminApp._plain(413, "大きすぎます")
            else:
                body = self.rfile.read(length) if length else b""
                try:
                    response = app.handle(method, self.path, dict(self.headers.items()), body)
                except Exception as error:  # noqa: BLE001（中身は相手に見せない）
                    print(f"管理画面の内部の失敗: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
                    response = AdminApp._plain(500, "内部の失敗です")
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(response.body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for name, value in response.headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(response.body)

        def do_GET(self) -> None:  # noqa: N802
            self._serve("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._serve("POST")

        def log_message(self, format: str, *args) -> None:
            return

    return ThreadingHTTPServer((HOST, port), Handler)


LOGIN_HTML = ("<h1>Neplector の見張り</h1><p>パスキー（指紋・顔・端末の PIN）で開きます。</p>"
              "<p><button id='go'>パスキーで開く</button></p><p id='message' role='status'></p>")
ENROLL_HTML = ("<h1>パスキーの登録</h1><p>この端末に、管理画面を開くためのパスキーを作ります。この住所は10分だけ・1回だけ使えます。</p>"
               "<label>この端末の名前（例：携帯・PC）<input id='label' maxlength='40' value='携帯'></label>"
               "<p><button id='go'>パスキーを作る</button></p><p id='message' role='status'></p>")

COMMON_JS = """
const b64u=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,'');
const unb64u=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));
const say=t=>{document.getElementById('message').textContent=t};
async function post(url,data){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data||{}),credentials:'same-origin'});
 const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.error||('失敗しました（'+r.status+'）'));return j;}
async function assertion(url,extra){const o=await post(url,extra);
 const c=await navigator.credentials.get({publicKey:{challenge:unb64u(o.challenge),rpId:o.rpId,allowCredentials:o.allow.map(id=>({type:'public-key',id:unb64u(id)})),userVerification:'required',timeout:60000}});
 return {id:b64u(c.rawId),clientDataJSON:b64u(c.response.clientDataJSON),authenticatorData:b64u(c.response.authenticatorData),signature:b64u(c.response.signature)};}
"""
LOGIN_JS = """
document.getElementById('go').addEventListener('click',async()=>{try{say('確かめています…');
 await post('/login',await assertion('/login/options'));location.reload();}catch(e){say(e.message)}});
"""
UNSTOP_JS = """
const go=document.getElementById('go');
go.addEventListener('click',async()=>{const extra={user:go.dataset.user,csrf:go.dataset.csrf};try{say('確かめています…');
 const a=await assertion('/unstop/options',extra);await post('/unstop',Object.assign(a,extra));location.href='/';}catch(e){say(e.message)}});
"""
ENROLL_JS = """
document.getElementById('go').addEventListener('click',async()=>{try{say('作っています…');const base=location.pathname;
 const o=await post(base+'/options');
 const c=await navigator.credentials.create({publicKey:{challenge:unb64u(o.challenge),rp:{id:o.rpId,name:'Neplector の見張り'},
  user:{id:unb64u(o.userId),name:'neplector-admin',displayName:'Neplector の見張り'},
  pubKeyCredParams:[{type:'public-key',alg:-7},{type:'public-key',alg:-257},{type:'public-key',alg:-8}],
  authenticatorSelection:{residentKey:'preferred',userVerification:'required'},attestation:'none',
  excludeCredentials:o.exclude.map(id=>({type:'public-key',id:unb64u(id)})),timeout:120000}});
 await post(base,{id:b64u(c.rawId),clientDataJSON:b64u(c.response.clientDataJSON),attestationObject:b64u(c.response.attestationObject),label:document.getElementById('label').value});
 say('登録しました。この住所はもう使えません。管理画面の最初のページを開いてください。');}catch(e){say(e.message)}});
"""
