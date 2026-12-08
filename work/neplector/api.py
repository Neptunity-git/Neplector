"""データの API（ADR 0025・0026・0028・0031・0032・0033）。shared.db を読み取り専用で返すだけの窓口。

- Neplector の本体とは別のプロセスで動く（`neplector api`）。同じ機械の中（127.0.0.1）からだけつながる。
  外からは、のちに Cloudflare Tunnel が内側からつなぐ（0026 判断4・0027）
- 開くのは shared.db（読み取り専用）・キーの一覧・忘れるものの一覧だけ。private.db・.env・bot の token には触れない（0025 判断4）
- 入れるのは、設定の api.role のロールを今持っている人のキーだけ（0032）。入れたキーは、すべてを読める（キーごとの許可は無い。0033）
- 誰が・いつ・何を取ったかを data/logs/api-access.jsonl に残す（0025 判断1）

窓口（すべて GET。キーは `Authorization: Bearer npk_…`）：
- /v1/meta：meta の表（read_through など）と、読める表の名前
- /v1/tables：読める表とビュー、その列
- /v1/tables/<名前>?limit=&offset=&<列>=<値>&<列>.gte=<値>（gt・lte・lt も）：行
- /v1/forget?after=<seq>&limit=：忘れるもの
- /v1/changes?after=<seq>&limit=&wait=<秒>：変わったこと。新着が無ければ、wait 秒まで待ってから返す（ADR 0036）
- /v1/texts?ids=<発言,発言>：発言の本文と、画像を読んだ結果（ADR 0063 判断5）。設定の api.bodies_from の日より前は 403（ADR 0028 判断1）
- /v1/messages?ids=<発言,発言>：発言1つに関わるものをまとめて（ADR 0039）。本文は、開く日までは空
- /docs：開発者向けの説明（developer_guide.md。ADR 0044）。キーは要らない。データは入っていない
"""

from __future__ import annotations

import json
from contextlib import closing
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from .api_guard import Guard, Limits
from .api_keys import ApiKey, find_key, keys_path, load_keys
from .config import Config

HOST = "127.0.0.1"
DEFAULT_LIMIT = 1000
MAX_LIMIT = 5000
FORGET_LIMIT = 500
CHANGES_LIMIT = 500
MAX_WAIT_SECONDS = 60     # 新着を待つ長さの上限
WAIT_STEP_SECONDS = 0.5   # 待つあいだ、この間隔で確かめる（手元の DB を見るだけ）
TEXTS_LIMIT = 100
MESSAGES_LIMIT = 100
MAX_WAITING_PER_PERSON = 5   # 1人が同時に新着を待てる問い合わせの数。待つあいだ処理のスレッドを1つ使うので、増やし放題にしない
READ_TIMEOUT_SECONDS = 30    # 問い合わせの文を送ってこない相手を、いつまでも待たない
HIDDEN_TABLES = {"texts", "forward_texts", "attachment_names", "image_texts"}  # 本文は表としては見せない。/v1/texts だけが、台帳にある発言の分を、設定の日から返す（ADR 0028 判断1）
OPERATORS = {"gte": ">=", "gt": ">", "lte": "<=", "lt": "<"}


GUIDE_PATH = Path(__file__).with_name("developer_guide.md")


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def holds_role(shared: sqlite3.Connection, user_id: str, role: str) -> bool:
    """その人が、どれかのサーバーの、いちばん新しいロールの記録（role_snapshots。30分ごとに見て、変わったときだけ全員分を残す）で、
    その名前のロールを持っているか（ADR 0032・0035 判断5）。記録が無い・サーバーにいない・外れた人は False（入れない側に倒す）。"""
    row = shared.execute(
        """SELECT 1 FROM role_snapshots s JOIN roles r ON r.role_id = s.role_id
           WHERE s.user_id = ? AND r.name = ? AND r.active = 1
             AND s.recorded_at = (SELECT MAX(s2.recorded_at) FROM role_snapshots s2 JOIN roles r2 ON r2.role_id = s2.role_id
                                  WHERE r2.guild_id IS r.guild_id)
           LIMIT 1""",
        (user_id, role),
    ).fetchone()
    return row is not None


class KeyStore:
    """キーの一覧。ファイルが書き換わったら読み直す（キーを消したら、次の問い合わせから効く）。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None = None
        self._keys: list[ApiKey] = []

    def keys(self) -> list[ApiKey]:
        with self._lock:
            info = self.path.stat() if self.path.is_file() else None
            stamp = (info.st_mtime_ns, info.st_size) if info else None
            if stamp != self._stamp:
                self._keys = load_keys(self.path)
                self._stamp = stamp
            return self._keys


class Api:
    """問い合わせ1つを受けて、(状態, JSON の中身) を返す。HTTP から切り離してテストできるようにしてある。"""

    def __init__(self, config: Config, data: Path, sleep=time.sleep, clock=time.monotonic) -> None:
        self.config = config
        self.sleep, self.clock = sleep, clock
        self.data = Path(data)
        self.keystore = KeyStore(keys_path(self.data))
        self.log_path = self.data / "logs" / "api-access.jsonl"
        self._log_lock = threading.Lock()
        self.guard = Guard(self.data, self.log_path, Limits(config.api.hourly_row_alert, config.api.hourly_text_alert,
                                                            config.api.daily_row_alert, config.api.daily_text_alert), config.tz)
        self._waiting: dict[str, int] = {}
        self._waiting_lock = threading.Lock()

    # --- 入口 ---

    def handle(self, path: str, authorization: str | None, now: datetime | None = None, address: str | None = None) -> tuple[int, dict]:
        """address：相手の IP アドレス（Cloudflare が付ける見出し）。機械の中からの問い合わせには無い。"""
        now = now or datetime.now(timezone.utc)
        key: ApiKey | None = None
        rows, texts = 0, 0
        place = None
        try:
            key = self._authorize(authorization)
            place = self.guard.note_place(key.user_id, address, now)
            if self.guard.is_stopped(key.user_id):
                raise ApiError(429, "運営者が、このキーの持ち主を止めています。運営者に伝えてください")
            status, body = 200, self._route(path, now, key.user_id)
            rows = len(body.get("rows", body.get("forget", body.get("changes", body.get("messages", body.get("texts", []))))))
            texts = rows if "texts" in body else sum(1 for item in body.get("messages", [])
                                                     if item.get("content") is not None or (item.get("forward") or {}).get("content") is not None
                                                     or any(file.get("filename") is not None or file.get("image_text") is not None
                                                            for file in item.get("attachments", [])))
            self.guard.count(key.user_id, 0 if "texts" in body else rows, texts, now)   # 知らせるだけで、答えは止めない（ADR 0041）
        except ApiError as error:
            status, body = error.status, {"error": error.message}
        except sqlite3.Error:   # 本体が止まっていると、別のユーザーの API は読めないことがある（ADR 0039）。少し待てば戻る
            status, body = 503, {"error": "今はデータを読めません。少し待ってから、もう一度試してください"}
        size = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))   # 返す答えの大きさ（ADR 0054 判断4）
        self._log(now, key, path, status, rows, texts, place, size)
        return status, body

    def _authorize(self, authorization: str | None) -> ApiKey:
        if not authorization or not authorization.startswith("Bearer "):
            raise ApiError(401, "キーがありません（Authorization: Bearer npk_…）")
        key = find_key(self.keystore.keys(), authorization[len("Bearer "):].strip())
        if key is None:
            raise ApiError(401, "キーが違うか、消されています")
        role = self.config.api.role
        if not role:
            raise ApiError(403, "API に入れるロールが、まだ設定されていません")
        with closing(self._shared()) as shared:
            allowed = holds_role(shared, key.user_id, role)
        if not allowed:
            raise ApiError(403, f"このキーの持ち主は、今は「{role}」のロールを持っていません")
        return key

    def _route(self, path: str, now: datetime, user_id: str | None = None) -> dict:
        parts = urlsplit(path)
        query = parse_qsl(parts.query, keep_blank_values=True)
        segments = [unquote(s) for s in parts.path.strip("/").split("/")]
        if segments == ["v1", "meta"]:
            return self._meta()
        if segments == ["v1", "tables"]:
            return {"tables": [{"name": name, "kind": kind, "columns": cols} for name, kind, cols in self._tables()]}
        if len(segments) == 3 and segments[:2] == ["v1", "tables"]:
            return self._rows(segments[2], query)
        if segments == ["v1", "forget"]:
            return self._forget(query)
        if segments == ["v1", "changes"]:
            return self._changes(query, user_id)
        if segments == ["v1", "texts"]:
            return self._texts(query, now)
        if segments == ["v1", "messages"]:
            return self._messages(query, now)
        raise ApiError(404, "そのような窓口はありません（/v1/meta・/v1/tables・/v1/tables/<名前>・/v1/forget・/v1/changes・/v1/texts・/v1/messages）")

    # --- 中身 ---

    def _shared(self) -> sqlite3.Connection:
        return open_ro(self.data / "shared.db")

    def _tables(self) -> list[tuple[str, str, list[str]]]:
        """shared.db の表とビュー：(名前, table/view, 列)。"""
        with closing(self._shared()) as shared:
            objects = shared.execute(
                "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            result = []
            for name, kind in objects:
                if name in HIDDEN_TABLES:
                    continue
                columns = [row[1] for row in shared.execute(f'PRAGMA table_info("{name}")')]
                result.append((name, kind, columns))
        return result

    def _meta(self) -> dict:
        tables = self._tables()
        with closing(self._shared()) as shared:
            meta = dict(shared.execute("SELECT key, value FROM meta").fetchall())
        return {"meta": meta, "tables": [name for name, _, _ in tables]}

    def _rows(self, name: str, query: list[tuple[str, str]]) -> dict:
        tables = {n: (kind, cols) for n, kind, cols in self._tables()}
        if name not in tables:
            raise ApiError(404, f"表 {name} はありません")
        kind, columns = tables[name]
        limit, offset = DEFAULT_LIMIT, 0
        where, values = [], []
        for field, value in query:
            if field == "limit":
                limit = _int(field, value, 1, MAX_LIMIT)
            elif field == "offset":
                offset = _int(field, value, 0, 10**9)
            else:
                column, _, op = field.partition(".")
                if column not in columns or (op and op not in OPERATORS):
                    raise ApiError(400, f"絞り込み {field} は使えません（列の名前と、.gte・.gt・.lte・.lt）")
                where.append(f'"{column}" {OPERATORS[op] if op else "="} ?')
                values.append(value)
        select = ", ".join(f'"{c}"' for c in columns)
        order = "rowid" if kind == "table" else ", ".join(f'"{c}"' for c in columns)
        sql = f'SELECT {select} FROM "{name}"' + (f" WHERE {' AND '.join(where)}" if where else "") + f" ORDER BY {order} LIMIT ? OFFSET ?"
        with closing(self._shared()) as shared:
            fetched = shared.execute(sql, (*values, limit + 1, offset)).fetchall()
        more = len(fetched) > limit
        rows = [dict(zip(columns, row)) for row in fetched[:limit]]
        return {"table": name, "columns": columns, "rows": rows, "next_offset": offset + limit if more else None}

    def _forget(self, query: list[tuple[str, str]]) -> dict:
        after, limit = 0, FORGET_LIMIT
        for field, value in query:
            if field == "after":
                after = _int(field, value, 0, 10**18)
            elif field == "limit":
                limit = _int(field, value, 1, FORGET_LIMIT)
            else:
                raise ApiError(400, f"{field} は使えません（after・limit）")
        path = self.data / "api" / "forget.db"
        if not path.is_file():
            return {"forget": [], "next_after": after}
        with closing(open_ro(path)) as log:
            rows = log.execute(
                "SELECT seq, kind, target_id, queued_at FROM forget_log WHERE seq > ? ORDER BY seq LIMIT ?", (after, limit)
            ).fetchall()
        items = [{"seq": s, "kind": k, "id": t, "queued_at": q} for s, k, t, q in rows]
        return {"forget": items, "next_after": rows[-1][0] if rows else after}

    def _changes(self, query: list[tuple[str, str]], user_id: str | None = None) -> dict:
        """番号の続きの変わったことを返す（ADR 0036）。first_seq より前を続きにしていたら、消えた分を読めなかった（30日で消える）。"""
        after, limit, wait = 0, CHANGES_LIMIT, 0
        for field, value in query:
            if field == "after":
                after = _int(field, value, 0, 10**18)
            elif field == "limit":
                limit = _int(field, value, 1, CHANGES_LIMIT)
            elif field == "wait":
                wait = _int(field, value, 0, MAX_WAIT_SECONDS)
            else:
                raise ApiError(400, f"{field} は使えません（after・limit・wait）")
        columns = ["seq", "at", "kind", "message_id", "thread_id", "channel_id", "user_id", "emoji", "counted", "burst", "answer_id", "event_id"]
        deadline = self.clock() + wait
        counted_as_waiting = False
        try:
            while True:
                with closing(self._shared()) as shared:
                    rows = shared.execute(f"SELECT {', '.join(columns)} FROM changes WHERE seq > ? ORDER BY seq LIMIT ?", (after, limit)).fetchall()
                    first, last = shared.execute("SELECT MIN(seq), MAX(seq) FROM changes").fetchone()
                if rows or self.clock() >= deadline:
                    break
                if not counted_as_waiting and user_id is not None:
                    self._start_waiting(user_id)
                    counted_as_waiting = True
                self.sleep(WAIT_STEP_SECONDS)
        finally:
            if counted_as_waiting:
                with self._waiting_lock:
                    self._waiting[user_id] -= 1
        return {"changes": [dict(zip(columns, row)) for row in rows], "next_after": rows[-1][0] if rows else after, "first_seq": first, "last_seq": last}

    def _start_waiting(self, user_id: str) -> None:
        with self._waiting_lock:
            if self._waiting.get(user_id, 0) >= MAX_WAITING_PER_PERSON:
                raise ApiError(429, f"新着を同時に待てるのは {MAX_WAITING_PER_PERSON} 個までです。前の問い合わせが終わってから送ってください")
            self._waiting[user_id] = self._waiting.get(user_id, 0) + 1

    def _bodies_open(self, now: datetime) -> bool:
        opens = self.config.api.bodies_from
        return opens is not None and now.astimezone(self.config.tz).date() >= opens

    def _texts(self, query: list[tuple[str, str]], now: datetime) -> dict:
        """発言の本文。設定の日より前は返さない。台帳に無い発言（外れた人・消された発言）の本文は、消し忘れがあっても返さない（ADR 0028 判断1）。"""
        if not self._bodies_open(now):
            raise ApiError(403, "本文は、まだ開いていません（告知のあと、設定の api.bodies_from の日から）")
        ids: list[str] = []
        for field, value in query:
            if field != "ids":
                raise ApiError(400, f"{field} は使えません（ids）")
            ids.extend(item for item in value.split(",") if item)
        if not ids or len(ids) > TEXTS_LIMIT:
            raise ApiError(400, f"ids は 1 個以上 {TEXTS_LIMIT} 個以下で書いてください")
        marks = ", ".join("?" * len(ids))
        with closing(self._shared()) as shared:
            rows = shared.execute(
                f"SELECT t.message_id, t.content, t.edited_at FROM texts t JOIN messages m ON m.message_id = t.message_id WHERE t.message_id IN ({marks})",
                ids).fetchall()
            images = _image_texts(shared, ids)
        texts = {message_id: {"message_id": message_id, "content": content, "edited_at": edited_at, "images": []}
                 for message_id, content, edited_at in rows}
        for (message_id, attachment_id), (text, description) in images.items():   # 文字の無い発言でも、画像を読んだ結果があれば返す
            texts.setdefault(message_id, {"message_id": message_id, "content": None, "edited_at": None, "images": []})["images"].append(
                {"attachment_id": attachment_id, "text": text, "description": description})
        return {"texts": list(texts.values())}

    def _messages(self, query: list[tuple[str, str]], now: datetime) -> dict:
        """発言1つに関わるものをまとめて返す（ADR 0039）。変わったことを受けたサービスが、表ごとに何度も問い合わせずに済むように。
        外れた人の発言・消された発言は台帳に無いので、答えに入らない。本文は、開く日までは content が空。"""
        ids: list[str] = []
        for field, value in query:
            if field != "ids":
                raise ApiError(400, f"{field} は使えません（ids）")
            ids.extend(item for item in value.split(",") if item)
        if not ids or len(ids) > MESSAGES_LIMIT:
            raise ApiError(400, f"ids は 1 個以上 {MESSAGES_LIMIT} 個以下で書いてください")
        marks = ", ".join("?" * len(ids))
        opened = self._bodies_open(now)
        with closing(self._shared()) as shared:
            def group(table: str, columns: list[str]) -> dict[str, list[dict]]:
                result: dict[str, list[dict]] = {}
                for row in shared.execute(f"SELECT message_id, {', '.join(columns)} FROM {table} WHERE message_id IN ({marks})", ids):
                    result.setdefault(row[0], []).append(dict(zip(columns, row[1:])))
                return result

            names = [row[1] for row in shared.execute("PRAGMA table_info(messages)")]
            rows = shared.execute(f"SELECT {', '.join(names)} FROM messages WHERE message_id IN ({marks})", ids).fetchall()
            contents = dict(shared.execute(f"SELECT message_id, content FROM texts WHERE message_id IN ({marks})", ids).fetchall()) if opened else {}
            forward_contents = dict(shared.execute(f"SELECT message_id, content FROM forward_texts WHERE message_id IN ({marks})", ids).fetchall()) if opened else {}
            file_names = {(message_id, attachment_id): (filename or None, title) for message_id, attachment_id, filename, title in shared.execute(
                f"SELECT message_id, attachment_id, filename, title FROM attachment_names WHERE message_id IN ({marks})", ids)} if opened else {}
            image_texts = _image_texts(shared, ids) if opened else {}
            attachments = group("attachment_files", ["attachment_id", "kind", "content_type", "extension", "size", "url", "url_at", "width", "height", "duration_secs", "spoiler", "from_forward"])
            links = group("links", ["url", "domain"])
            mentions = group("mentions", ["kind", "target_id"])
            stickers = group("message_stickers", ["sticker_id", "name", "format_type"])
            reactions = group("reactions", ["emoji", "user_id", "burst"])
            replies = group("reply_links", ["kind", "parent_id", "source", "decided_at"])
            forwards = group("forwards", ["source_message_id", "source_channel_id", "source_guild_id", "source_created_at"])
            polls = group("polls", ["question", "expires_at", "multiselect"])
            answers = group("poll_answers", ["answer_id", "text", "emoji"])
            votes = group("poll_votes", ["answer_id", "user_id"])
        result = []
        for row in rows:
            item = dict(zip(names, row))
            message_id = item["message_id"]
            poll = polls.get(message_id, [None])[0]
            forward = forwards.get(message_id, [None])[0]
            if forward is not None:
                forward = {**forward, "content": forward_contents.get(message_id)}
            if poll is not None:
                poll = {**poll, "answers": answers.get(message_id, []), "votes": votes.get(message_id, [])}
            files = [{**file, **dict(zip(("filename", "title"), file_names.get((message_id, file["attachment_id"]), (None, None)))),
                      **dict(zip(("image_text", "image_description"), image_texts.get((message_id, file["attachment_id"]), (None, None))))}
                     for file in attachments.get(message_id, [])]
            result.append({**item, "content": contents.get(message_id), "attachments": files,
                           "links": links.get(message_id, []), "mentions": mentions.get(message_id, []), "stickers": stickers.get(message_id, []),
                           "reactions": reactions.get(message_id, []), "reply": replies.get(message_id, [None])[0],
                           "forward": forward, "poll": poll})
        return {"messages": result, "bodies_open": opened}

    def _log(self, now: datetime, key: ApiKey | None, path: str, status: int, rows: int, texts: int = 0, place: str | None = None,
             size: int = 0) -> None:
        entry = {"at": now.astimezone(timezone.utc).isoformat(), "prefix": key.prefix if key else None,
                 "user_id": key.user_id if key else None, "path": path, "status": status, "rows": rows, "texts": texts, "place": place,
                 "bytes": size}
        with self._log_lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _image_texts(shared: sqlite3.Connection, ids: list[str]) -> dict[tuple[str, str], tuple[str, str]]:
    """画像を読んだ結果（写っている文字・説明）。読み直したものは、いちばん新しい1回だけ。台帳にある発言の分だけ（ADR 0063 判断5）。"""
    marks = ", ".join("?" * len(ids))
    rows = shared.execute(
        f"SELECT i.message_id, i.attachment_id, i.text, i.description FROM image_texts i "
        f"JOIN messages m ON m.message_id = i.message_id "
        f"WHERE i.message_id IN ({marks}) AND i.image_reading_id = "
        f"(SELECT MAX(j.image_reading_id) FROM image_texts j WHERE j.message_id = i.message_id AND j.attachment_id = i.attachment_id) "
        f"ORDER BY i.message_id, i.attachment_id", ids).fetchall()
    return {(message_id, attachment_id): (text, description) for message_id, attachment_id, text, description in rows}


def _int(field: str, value: str, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except ValueError:
        raise ApiError(400, f"{field} は整数で書いてください") from None
    if not minimum <= number <= maximum:
        raise ApiError(400, f"{field} は {minimum} 以上 {maximum} 以下で書いてください")
    return number


def last_used(log_path: Path) -> dict[str, str]:
    """キーの先頭7文字 → 最後に使った時刻（うまくいった問い合わせだけ）。"""
    result: dict[str, str] = {}
    if not log_path.is_file():
        return result
    with log_path.open(encoding="utf-8") as file:
        for line in file:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("prefix") and entry.get("status") == 200:
                result[entry["prefix"]] = entry["at"]
    return result


def make_server(api: Api, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "Neplector-API"
        sys_version = ""
        timeout = READ_TIMEOUT_SECONDS

        def _send_guide(self) -> None:
            data = GUIDE_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")   # ブラウザでそのまま読める
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802（http.server の決まった名前）
            if urlsplit(self.path).path == "/docs":   # キーが要らないのは、ここだけ。ぴったり同じ道だけを通す
                self._send_guide()
                return
            try:
                # API は機械の中で待つので、外からは cloudflared を通ってしか届かない。見出しは Cloudflare が付けたもの（ADR 0041）
                status, body = api.handle(self.path, self.headers.get("Authorization"), None, self.headers.get("CF-Connecting-IP"))
            except Exception as error:  # noqa: BLE001（読めないときは、何も渡さずに失敗を返す。中身は相手に見せない）
                print(f"API の内部の失敗: {type(error).__name__}", file=sys.stderr, flush=True)
                status, body = 500, {"error": "内部の失敗です。運営者に伝えてください"}
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            if status == 503:
                self.send_header("Retry-After", "30")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:   # 記録は api-access.jsonl に残すので、画面には出さない
            return

    return _ApiServer((HOST, port), Handler)


class _ApiServer(ThreadingHTTPServer):
    # 受け付けの待ち行列。Python の初期値の5では、同時に何十件も問い合わせが来ると断ってしまう（2026-11-16 の NECO の試しで起きた）
    request_queue_size = 64
