"""常駐：`python -m neplector serve`（docs/design/serve.md、ADR 0009 判断2・0015・0018）。

Discord のゲートウェイにつなぎっぱなしにして、知らせ（発言・ボイスの出入り・リアクション・削除・イベント）を起きたときに記録し、
30分ごとの1回の処理（取り込み → 落ち着いた会話を読む → 集計）と、メンバー・ロール・イベントの記録を行う。
サービスは、サービスごとの時刻（`hours`）の0分に動かす（ADR 0015・0024 判断4）。

- ゲートウェイのスレッドは、知らせに受けた時刻を付けて行列に入れるだけ
- 知らせのスレッドが、行列を順に記録し、1分ごとに生きている印を書く。自分の DB のつなぎを使う
- このプロセスの最初のスレッドが、時刻の仕事（1回の処理など）をする。長くかかっても、知らせの記録は止まらない（ADR 0036）
- 止まっていて時刻を過ぎていたら、起動したときに1回だけ追いつく。止まっていた期間の発言も、まとめて取り込む
- 2つ同時に起動しないよう、data/serve.lock に排他の鍵をかけて持ち続ける（プロセスが終われば外れる）
"""

from __future__ import annotations

import queue
import json
import sqlite3
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .api_guard import alerts_path
from .bot import DISCONNECTED, RESUMED
from .category_reading import channel_event, with_auto_channels
from .config import Config, Service
from .cycle import ServiceFailure
from .gateway_events import handle_event
from .reaction_times import settle_pending_reactions
from .private_state import excluded_ids, get_state, read_excluded_file, set_state
from .purge import purge_user
from .schedule import is_due

# GUILDS・GUILD_MEMBERS・GUILD_VOICE_STATES・GUILD_MESSAGES・GUILD_MESSAGE_REACTIONS・MESSAGE_CONTENT・GUILD_SCHEDULED_EVENTS・GUILD_MESSAGE_POLLS
# （design/serve.md の2）。GUILD_MEMBERS は、discord.py でメンバーの一覧を取るのに要る（ADR 0046 判断5）
INTENTS = ("guilds", "members", "voice_states", "guild_messages", "guild_reactions", "message_content", "guild_scheduled_events",
           "guild_polls")   # discord.py の discord.Intents の名前（design/serve.md の2）
# 行列に入れる知らせ
KINDS = {
    "GUILD_CREATE", "MESSAGE_CREATE", "MESSAGE_UPDATE", "MESSAGE_DELETE", "MESSAGE_DELETE_BULK",
    "THREAD_CREATE", "THREAD_LIST_SYNC", "THREAD_DELETE", "THREAD_UPDATE", "VOICE_STATE_UPDATE",
    "MESSAGE_REACTION_ADD", "MESSAGE_REACTION_REMOVE", "MESSAGE_REACTION_REMOVE_EMOJI", "MESSAGE_REACTION_REMOVE_ALL",
    "GUILD_SCHEDULED_EVENT_CREATE", "GUILD_SCHEDULED_EVENT_UPDATE", "GUILD_SCHEDULED_EVENT_DELETE",
    "CHANNEL_CREATE", "CHANNEL_UPDATE", "CHANNEL_DELETE",
    "MESSAGE_POLL_VOTE_ADD", "MESSAGE_POLL_VOTE_REMOVE", DISCONNECTED, RESUMED,
}
# イベントの「興味あり」の増減は受けない。discord.py がその人を覚えていないと捨てるので、30分ごとの記録で直す（ADR 0046 判断5）
FULL_RECHECK_DAYS = 7
HOURLY_RECHECK_DAYS = 1
ALIVE_KEY, LAST_CYCLE_KEY, LAST_RECHECK_KEY = "serve.alive_at", "serve.last_cycle", "serve.last_recheck"
TOLD_ALERTS_KEY = "serve.told_alerts"   # API の知らせ（alerts.jsonl）を、何バイト目まで運営者に送ったか
LAST_OK_KEY = "serve.last_cycle_ok"  # 最後に1回の処理がうまくいった時刻。止まっていた期間を取り戻す範囲に使う（ADR 0036）
# 過去の取り込みの頼み（`neplector backfill` が書く）。次の分に、この日からを取り込み直す1回の処理をする。うまくいったら消す。失敗したら、ふつうの1回の処理の時刻に試す
BACKFILL_KEY = "serve.backfill_since"
BACKFILL_NO_REREAD_KEY = "serve.backfill_no_reread"   # 新しい列を埋めるだけ。読んだ位置を戻さないので、AI は読み直さない（ADR 0039）
SERVICE_MINUTE = 0                 # サービスは、hours の各時刻の0分に動かす（ADR 0024 判断4）
SERVICE_KEY = "serve.service.{}"   # サービスごとの、最後に動かした時刻
LAST_LOCAL_BACKUP_KEY = "serve.last_local_backup"           # 2か所目の写しを最後に取ろうとした時刻（ADR 0053）
LOCAL_BACKUP_EXCLUDED_KEY = "serve.local_backup_excluded"   # そのときの、外れた人の一覧の印（人数と、いちばん新しい時刻）


class AlreadyRunning(Exception):
    """ほかの serve が、同じ data のフォルダで動いている。"""


def hold_lock(path: Path) -> sqlite3.Connection:
    """排他の鍵をかけた接続を返す（閉じるかプロセスが終わるまで持つ）。ほかが持っていれば AlreadyRunning。"""
    connection = sqlite3.connect(path, timeout=0, isolation_level=None, check_same_thread=False)
    try:
        connection.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as error:
        connection.close()
        raise AlreadyRunning(str(path)) from error
    return connection


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class Worker:
    """常駐の仕事。知らせの記録（handle）と生きている印（heartbeat）は知らせのスレッドで、時刻の仕事（run_jobs）は最初のスレッドで動く。
    open_event_databases：知らせのスレッドで開く DB のつなぎを返す関数（SQLite のつなぎはスレッドをまたげない）。
    無ければ、同じつなぎを使う（テストのように、1つのスレッドで順に呼ぶとき）。tick は heartbeat と run_jobs を順に呼ぶ。"""

    def __init__(self, private: sqlite3.Connection, shared: sqlite3.Connection, config: Config, data_dir: Path,
                 run_cycle_job: Callable[[Config, datetime, int], object], roster_job: Callable[[set[str], datetime], None],
                 event_users: Callable[[str], list[dict]], log: Callable[[str], None] = print,
                 backup_job: Callable[[datetime], None] | None = None,
                 forget_job: Callable[[], list] | None = None,
                 service_job: Callable[[Service], ServiceFailure | None] | None = None,
                 notify: Callable[[str, str], None] | None = None,
                 open_event_databases: Callable[[], tuple[sqlite3.Connection, sqlite3.Connection]] | None = None,
                 quick_job: Callable[[datetime], object] | None = None,
                 guild_event_users: Callable[[str, str], list[dict]] | None = None,
                 local_backup_job: Callable[[datetime], None] | None = None) -> None:
        self.private, self.shared, self.config, self.data_dir = private, shared, config, data_dir
        # 毎時（最初の1回の処理のあと）と、外れた人の一覧が変わった次の分に、2か所目の写しを取る（ADR 0053）
        self.local_backup_job = local_backup_job
        self.local_backup_failing: str | None = None   # 取れていない理由（同じ理由を毎時知らせない）
        self.guild_event_users = guild_event_users   # (サーバー, イベント) → 興味ありの人。無ければ event_users を使う
        self.quick_job = quick_job       # 1分ごとに、応答先の速報を読む（ADR 0030 判断2。読むものが無ければ AI を呼ばない）
        self.event_private, self.event_shared = private, shared
        self.open_event_databases = open_event_databases
        self.run_cycle_job, self.roster_job, self.event_users, self.log = run_cycle_job, roster_job, event_users, log
        self.backup_job = backup_job   # 1日1回（取り込み直しの日の処理のあと）、写しを取る（ADR 0021）
        self.forget_job = forget_job   # 1分ごとに、サービスに「忘れて」を伝える。失敗したサービスの一覧を返す（ADR 0022）
        self.service_job = service_job   # サービスを1つ動かす。失敗なら ServiceFailure（cycle.run_service）
        self.notify = notify             # 運営者に知らせる (絵文字, 本文)。ログのチャンネルと DM
        self.forget_failing: dict[str, str] = {}
        self.backfill_failed = False   # 過去の取り込みが失敗した（次は、ふつうの1回の処理の時刻に試す）   # 伝えられていないサービス → 理由（ログに同じことを毎分書かない）
        # 起動する前に最後に生きていた時刻。最初につないだときのボイスの突き合わせに使う（その後のつなぎ直しでは、今の時刻で閉じる）
        self.last_alive_before_start = _parse(get_state(private, ALIVE_KEY))
        self.resynced: set[str] = set()   # 起動してから、ボイスを突き合わせたサーバー
        self.listening_since: datetime | None = None   # 今の接続で知らせを受け始めた時刻（listening_periods の行）
        self.paused_since: datetime | None = None      # 切れて閉じた期間の始まり。途中から再開できたら、この期間を続ける（ADR 0046 判断4）

    def file_excluded(self) -> set[str]:
        if not self.config.excluded_ids_file:
            return set()
        return read_excluded_file((self.data_dir / self.config.excluded_ids_file).resolve())

    def excluded(self, private: sqlite3.Connection | None = None) -> set[str]:
        return excluded_ids(private or self.private) | set(self.config.excluded_ids) | self.file_excluded()

    def _listened_until(self, at: datetime) -> None:
        with self.event_shared:
            self.event_shared.execute("UPDATE listening_periods SET ended_at = ? WHERE started_at = ?",
                                      (at.isoformat(), self.listening_since.isoformat()))

    def start_event_thread(self) -> None:
        """知らせのスレッドの最初に呼ぶ。"""
        if self.open_event_databases is not None:
            self.event_private, self.event_shared = self.open_event_databases()

    def handle(self, kind: str, data: dict, received_at: datetime) -> None:
        if kind == DISCONNECTED:
            if self.listening_since is not None:
                self._listened_until(received_at)
                self.paused_since, self.listening_since = self.listening_since, None
            return
        if kind == RESUMED:   # 切れていたあいだの知らせも届くので、閉じた期間を続ける。終わりは、次の生きている印から進む
            if self.listening_since is None and self.paused_since is not None:
                self.listening_since, self.paused_since = self.paused_since, None
                self._listened_until(received_at)
            return
        if kind == "GUILD_CREATE" and str(data.get("id")) == self.config.guild_id:   # 新しくつなぐたびに、新しい期間
            if self.listening_since is not None:
                self._listened_until(received_at)
            self.listening_since, self.paused_since = received_at, None
            with self.event_shared:
                self.event_shared.execute("INSERT OR IGNORE INTO listening_periods VALUES (?, ?)",
                                          (received_at.isoformat(), received_at.isoformat()))
        # どのサーバーの知らせかで、記録する場所を決める。設定に無いサーバーと DM は何も残さない（ADR 0035 判断1）
        server = self.config.server_of(str(data.get("id") if kind == "GUILD_CREATE" else data.get("guild_id")))
        if server is None:
            return
        if kind in ("CHANNEL_CREATE", "CHANNEL_UPDATE"):   # カテゴリに新しくできた・入った・出た（ADR 0040）
            channel_event(self.event_private, self.event_shared, self.config, server, data, received_at)
        server = with_auto_channels(self.config, self.event_private).server_of(server.guild_id)
        last_alive = None
        if kind == "GUILD_CREATE" and server.guild_id not in self.resynced:
            last_alive = self.last_alive_before_start
            self.resynced.add(server.guild_id)
        event_users = self.event_users
        if self.guild_event_users is not None:
            event_users = lambda event_id: self.guild_event_users(server.guild_id, event_id)  # noqa: E731
        handle_event(self.event_private, self.event_shared, kind, data, received_at, guild_id=server.guild_id,
                     tracked=set(server.voice_channel_ids), excluded=self.excluded(self.event_private), last_alive=last_alive,
                     event_users=event_users, channel_ids=server.channel_ids, forum_ids=server.forum_ids,
                     service_webhooks=self.config.service_webhook_ids)

    def _deliver_forgets(self) -> None:
        try:
            failing = {failure.name: failure.reason for failure in self.forget_job()}
        except Exception as error:  # noqa: BLE001（伝えられなくても、1回の処理は止めない。次の分にまた試す）
            failing = {"（全部）": f"{type(error).__name__}: {error}"}
        for name, reason in failing.items():
            if self.forget_failing.get(name) != reason:
                self.log(f"サービス {name} に「忘れて」を伝えられませんでした（{reason}）。1分ごとに送り直します")
        for name in self.forget_failing.keys() - failing.keys():
            self.log(f"サービス {name} に「忘れて」を伝えられるようになりました")
        self.forget_failing = failing

    def tick(self, now: datetime) -> None:
        self.heartbeat(now)
        self.run_jobs(now)

    def heartbeat(self, now: datetime) -> None:
        """生きている印。長い1回の処理のあいだも進むよう、知らせのスレッドで書く。"""
        set_state(self.event_private, ALIVE_KEY, now.isoformat())
        if self.listening_since is not None:
            self._listened_until(now)

    def _tell_api_alerts(self) -> None:
        """API の見張りの知らせを、運営者に1回ずつ送る（ADR 0041。API は bot の token を持たない）。書きかけの行は次の分に回す。"""
        path = alerts_path(self.data_dir)
        try:
            data = path.read_bytes() if path.is_file() else b""
        except OSError as error:
            self.log(f"API の知らせを読めませんでした: {type(error).__name__}: {error}")
            return
        done = int(get_state(self.private, TOLD_ALERTS_KEY) or 0)
        done = 0 if done > len(data) else done     # ファイルが作り直された
        end = data.rfind(b"\n") + 1
        if end <= done:
            return
        for line in data[done:end].decode("utf-8", errors="replace").splitlines():
            try:
                entry = json.loads(line)
                if entry.get("kind") == "admin":   # 管理画面で止めた・開け直した（ADR 0054 判断5）
                    text = f"管理画面（{entry['user_id']}）：{entry['text']}"
                else:
                    text = f"API の見張り（持ち主 {entry['user_id']}）：{entry['text']}。止めるときは neplector key stop --user {entry['user_id']}"
            except (json.JSONDecodeError, KeyError, TypeError):
                self.log("API の知らせに、読めない行がありました")
                continue
            self.log(f"⚠️ {text}")
            if self.notify is not None:
                self.notify("⚠️", text)
        set_state(self.private, TOLD_ALERTS_KEY, str(end))

    def run_jobs(self, now: datetime) -> None:
        self._tell_api_alerts()
        if self.forget_job is not None:
            self._deliver_forgets()
        if self.quick_job is not None:
            try:
                self.quick_job(now)
            except Exception as error:  # noqa: BLE001（速報の失敗で、1回の処理を止めない）
                self.log(f"速報に失敗しました: {type(error).__name__}: {error}")
        self._cycle_if_due(now)
        self._local_backup_if_due(now)
        self._run_due_services(now)

    def _local_backup_if_due(self, now: datetime) -> None:
        if self.local_backup_job is None:
            return
        # 外れた人の一覧の印は、写しを取る前に読む。取っているあいだに外れた人がいても、次の分に印が変わって、もう一度取る
        count, newest = self.private.execute("SELECT COUNT(*), MAX(since) FROM excluded").fetchone()
        excluded_mark = f"{count}:{newest}"
        last = _parse(get_state(self.private, LAST_LOCAL_BACKUP_KEY))
        hourly = is_due(now, last, self.config.cycle_minutes[0], self.config.tz)
        if not hourly and excluded_mark == get_state(self.private, LOCAL_BACKUP_EXCLUDED_KEY):
            return
        try:
            self.local_backup_job(now)
            failure = None
        except Exception as error:  # noqa: BLE001（写しを置くディスクが壊れても、本体は止めない。ADR 0050 判断3）
            failure = f"{type(error).__name__}: {error}"
        # 失敗しても時刻と印を進める（毎分やり直さない。次の毎時にまた試す）
        set_state(self.private, LAST_LOCAL_BACKUP_KEY, now.isoformat())
        set_state(self.private, LOCAL_BACKUP_EXCLUDED_KEY, excluded_mark)
        if failure is not None and failure != self.local_backup_failing:
            text = f"2か所目の写しを取れませんでした（{failure}）。毎時、また試します"
            self.log(f"⚠️ {text}")
            if self.notify is not None:
                self.notify("⚠️", text)
        elif failure is None and self.local_backup_failing is not None:
            self.log("2か所目の写しを取れるようになりました")
        self.local_backup_failing = failure

    def _run_due_services(self, now: datetime) -> None:
        if self.service_job is None:
            return
        due = [service for service in self.config.services
               if is_due(now, _parse(get_state(self.private, SERVICE_KEY.format(service.name))), SERVICE_MINUTE, self.config.tz, service.hours)]
        if not due:
            return
        # 外れた人の記録を消し直す。外れる前に始まった1回の処理が、発言を書き戻していても、サービスに渡さない（ADR 0024 判断4）
        for user_id in sorted(self.excluded()):
            purge_user(self.private, self.shared, user_id)
        for service in due:
            failure = self.service_job(service)
            set_state(self.private, SERVICE_KEY.format(service.name), now.isoformat())
            if failure is None:
                self.log(f"サービス {service.name} を動かしました")
                continue
            text = f"サービス {service.name} が失敗しました（{failure.reason}）"
            self.log(f"⚠️ {text}")
            if self.notify is not None:
                self.notify("⚠️", text)

    def _cycle_if_due(self, now: datetime) -> None:
        last_cycle = _parse(get_state(self.private, LAST_CYCLE_KEY))
        backfill_since = _parse(get_state(self.private, BACKFILL_KEY))
        # 頼まれたら、すぐ始める。失敗したら、ふつうの1回の処理の時刻に、また試す（長い取り込みを毎分くり返さない）
        if (backfill_since is None or self.backfill_failed) and not is_due(now, last_cycle, self.config.cycle_minutes, self.config.tz):
            return
        last_recheck = _parse(get_state(self.private, LAST_RECHECK_KEY))
        # 取り込み直しは、recheck_hour 時の最初の回だけ（0分と30分の両方で7日分を取り直さない）
        full = is_due(now, last_recheck, self.config.cycle_minutes[0], self.config.tz, (self.config.recheck_hour,))
        # 設定の excluded_ids_file の人も、設定で外した人として1回の処理に渡す（台帳から消え、戻っても外れたまま。漏れない側に倒す）
        config = replace(self.config, excluded_ids=tuple(sorted(set(self.config.excluded_ids) | self.file_excluded())))
        days = FULL_RECHECK_DAYS if full else HOURLY_RECHECK_DAYS
        # 止まっていた・失敗が続いていた期間を、1回でまとめて取り込む。分けて取ると、発言の順番が前後する（ADR 0036）
        last_ok = _parse(get_state(self.private, LAST_OK_KEY)) or last_cycle
        if last_ok is not None:
            days = max(days, (now - last_ok).days + 1)
        if backfill_since is not None:
            days = max(days, (now - backfill_since).days + 1)
            # 読み終わった時刻を、取り込みの最初の日まで戻す。戻さないと、あとから台帳に入った古い発言を「もう読んだ」と見なして飛ばす
            if get_state(self.private, BACKFILL_NO_REREAD_KEY) != "1":
                with self.private:
                    since_utc = backfill_since.astimezone(timezone.utc).isoformat()
                    self.private.execute("UPDATE read_cursors SET read_until = ? WHERE read_until > ?", (since_utc, since_utc))
            self.log(f"過去の取り込みを始めます（{backfill_since.astimezone(self.config.tz):%Y-%m-%d} から・{days}日分）")
        result = self.run_cycle_job(config, now, days)
        if backfill_since is not None:
            self.backfill_failed = getattr(result, "status", "ok") != "ok"
            if not self.backfill_failed:
                set_state(self.private, BACKFILL_KEY, "")
                set_state(self.private, BACKFILL_NO_REREAD_KEY, "")
                self.log("過去の取り込みが終わりました")
        if getattr(result, "status", "ok") == "ok":
            set_state(self.private, LAST_OK_KEY, now.isoformat())
        set_state(self.private, LAST_CYCLE_KEY, now.isoformat())
        if full:
            set_state(self.private, LAST_RECHECK_KEY, now.isoformat())
        # 取り込みで台帳に入った発言へのリアクションを、待たせていた private から移す（ADR 0019 判断1）
        settle_pending_reactions(self.private, self.shared, now, self.excluded())
        self.roster_job(self.excluded(), now)
        if full and self.backup_job is not None:
            self.backup_job(now)


def run_forever(worker: Worker, start_gateway: Callable[[Callable[[str, dict], None], Callable[[str], None]], None],
                clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), log: Callable[[str], None] = print) -> int:
    """ゲートウェイと知らせの記録を別のスレッドで動かし、このスレッドで時刻の仕事をする。つなぎ直しても直らない失敗で 1 を返す。"""
    events: queue.Queue = queue.Queue()
    stop = threading.Event()

    def on_dispatch(kind: str, data: dict) -> None:
        if kind in KINDS:
            events.put((kind, data, clock()))

    def on_fatal(reason: str) -> None:
        events.put(("__fatal__", reason, clock()))

    def next_minute() -> datetime:
        return clock().replace(second=0, microsecond=0) + timedelta(minutes=1)

    def record_events() -> None:
        try:
            worker.start_event_thread()
        except Exception as error:  # noqa: BLE001（記録だけが黙って止まらないよう、常駐ごと終える。見回りが起こし直す）
            log(f"知らせのスレッドを始められません: {type(error).__name__}: {error}")
            stop.set()
            return
        next_beat = clock()
        while True:
            now = clock()
            if now >= next_beat:
                try:
                    worker.heartbeat(now)
                except Exception as error:  # noqa: BLE001（1回の失敗で、常駐を止めない）
                    log(f"生きている印を書けませんでした: {type(error).__name__}: {error}")
                next_beat = next_minute()
                continue
            try:
                kind, data, received_at = events.get(timeout=(next_beat - now).total_seconds())
            except queue.Empty:
                continue
            if kind == "__fatal__":
                log(f"Discord につなげません: {data}")
                stop.set()
                return
            try:
                worker.handle(kind, data, received_at)
            except Exception as error:  # noqa: BLE001
                log(f"知らせ {kind} の記録に失敗しました: {type(error).__name__}: {error}")

    threading.Thread(target=record_events, daemon=True, name="events").start()
    threading.Thread(target=start_gateway, args=(on_dispatch, on_fatal), daemon=True, name="gateway").start()
    while True:
        try:
            worker.run_jobs(clock())
        except Exception as error:  # noqa: BLE001（1回の失敗で、常駐を止めない）
            log(f"時刻の仕事に失敗しました: {type(error).__name__}: {error}")
        if stop.wait(timeout=max(0.0, (next_minute() - clock()).total_seconds())):
            return 1
