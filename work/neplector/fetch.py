"""取り込み：設定したチャンネルの、直近の会話を Discord から読んで台帳と本文に書く。消えた発言を消す（ADR 0004 判断5・ADR 0012 判断4）。

取り込み方（ページめくり・429 の待ち・フォーラムのアクティブとアーカイブ済み）は Neptalyst の collector.py をそのまま使う。
毎回、直近 recheck_days 日分を取り込み直す。その範囲で、台帳にあるのに Discord から返ってこなかった発言は、
bot が止まっている間に消されたものなので、消す。
ただし、そのチャンネルに問い合わせ始めた時刻の LIVE_MARGIN 前より後に作られた発言は比べない。問い合わせのあとに書かれ、
知らせで台帳に入った発言は、答えに無くても消されていない（2026-12-07 に見つけた取り違え。ADR 0066 の追記）。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .category_reading import channels_to_fetch_whole, mark_fetched_whole, reconcile, visible_to_role
from .collector import collect_forum_threads, collect_text_channel
from .config import Config
from .discord_requests import DiscordError
from .ledger import fill_server_marks, save_category, save_channel, save_forum_tags, save_threads
from .models import Thread
from .polls import refresh_open_polls
from .private_state import get_state, set_state
from .purge import delete_channel, delete_messages, delete_thread

RECHECK_DAYS = 7
LIVE_MARGIN = timedelta(minutes=1)   # 問い合わせ始めの、この時間前より後に作られた発言は、消されたかを比べない（時計のずれの余裕）
WHOLE_HISTORY = datetime(2015, 1, 1, tzinfo=timezone.utc)   # Discord ができる前。新しく読み始めたチャンネルは、最初から取る
UNKNOWN_CHANNEL = 10003     # Discord の答えの番号：そのチャンネルは無い
TOLD_TROUBLES_KEY = "fetch.told_troubles"   # 運営者に知らせ終わった、読めないチャンネルと、見えないチャンネル


def _is_gone(error: DiscordError) -> bool:
    return error.status == 404 and isinstance(error.body, dict) and error.body.get("code") == UNKNOWN_CHANNEL


def make_fetch(client: Any, config: Config, now: datetime, recheck_days: int = RECHECK_DAYS,
               log: Callable[[str], None] = print, tell: Callable[[str], None] | None = None,
               clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Callable:
    """cycle.run_cycle に渡す取り込みの関数 fetch(private, shared, excluded) を作る。tell：運営者に知らせる。
    clock：今の時刻（チャンネルごとに、問い合わせ始めの時刻を測る。now は1回の処理の始まりで、長い処理では古くなる）。

    消えたチャンネル・権限が無くなったチャンネル・追い出されたサーバーがあっても、ほかのチャンネルと、
    そのあとの処理（外れた人の記録を消す・本文の期限など）を止めない（ADR 0039）。"""
    since = now - timedelta(days=recheck_days)

    def fetch(private, shared, excluded) -> None:
        troubles: dict[str, str] = {}
        categories: set[str] = set()
        reading = reconcile(client, private, shared, config, now, log, tell)
        whole = channels_to_fetch_whole(private)
        for server in reading.servers:
            roles = _roles(client, server.guild_id) if config.api.role else None
            for channel_id, kind in [(forum_id, "forum") for forum_id in server.forum_ids] + [(channel_id, "text") for channel_id in server.channel_ids]:
                try:
                    info = _save_channel(client, shared, channel_id, kind, server.guild_id, categories)
                    if (roles is not None and channel_id not in config.hidden_ok_channel_ids
                            and visible_to_role(info, server.guild_id, roles, config.api.role) is False):
                        troubles[channel_id] = f"チャンネル {channel_id} は、もう「{config.api.role}」の人には見えません。読み続けてよいか確かめてください（ADR 0033）"
                    listed: set[str] = set()
                    collect = collect_forum_threads if kind == "forum" else collect_text_channel
                    from_when = WHOLE_HISTORY if channel_id in whole else since
                    asked_at = clock()
                    threads = collect(client, server.guild_id, channel_id, since=from_when, listed=listed)
                    _save(private, shared, threads, excluded, from_when, now, log, config.service_webhook_ids,
                          until=asked_at - LIVE_MARGIN)
                    _drop_vanished_threads(client, private, shared, channel_id, listed, log)
                    if channel_id in whole:
                        mark_fetched_whole(private, channel_id)
                except DiscordError as error:
                    if _is_gone(error):
                        delete_channel(private, shared, channel_id)
                        troubles[channel_id] = f"チャンネル {channel_id} は Discord で消されていたので、記録も消しました。設定から外してください"
                    elif error.status in (403, 404):
                        troubles[channel_id] = f"チャンネル {channel_id} を読めません（{error.status}）。権限を確かめてください。これまでの記録は残しています"
                    else:
                        raise
        fill_server_marks(shared)
        refresh_open_polls(client, shared, excluded, now, since)
        _tell_new_troubles(private, troubles, log, tell)

    return fetch


def _roles(client: Any, guild_id: str) -> list[dict] | None:
    try:
        return client.list_roles(guild_id)
    except DiscordError as error:
        if error.status in (403, 404):
            return None
        raise


def _tell_new_troubles(private, troubles: dict[str, str], log: Callable[[str], None], tell: Callable[[str], None] | None) -> None:
    """同じことを30分ごとに知らせない。起きたときに1回だけ。直ったら忘れる（また起きたら、また知らせる）。"""
    told = set(json.loads(get_state(private, TOLD_TROUBLES_KEY) or "[]"))
    for channel_id, text in troubles.items():
        log(text)
        if channel_id not in told and tell is not None:
            tell(text)
    set_state(private, TOLD_TROUBLES_KEY, json.dumps(sorted(troubles)))


def _drop_vanished_threads(client: Any, private, shared, channel_id: str, listed: set[str], log: Callable[[str], None]) -> None:
    """止まっていたあいだに消されたスレッドを消す。一覧に無いだけでは消さず、Discord に聞いて「無い」と言われたものだけ（ADR 0039）。"""
    known = [row[0] for row in shared.execute("SELECT thread_id FROM threads WHERE channel_id = ? AND thread_id != ?", (channel_id, channel_id))]
    for thread_id in known:
        if thread_id in listed:
            continue
        try:
            client.get_channel(thread_id)
        except DiscordError as error:
            if _is_gone(error):
                delete_thread(private, shared, thread_id)
                log(f"Discord で消されたスレッド {thread_id} を消しました")


def _save_channel(client: Any, shared, channel_id: str, kind: str, guild_id: str, categories: set[str]) -> dict:
    info = client.get_channel(channel_id)
    info = info if isinstance(info, dict) else {}
    category = str(info["parent_id"]) if info.get("parent_id") else None
    save_channel(shared, channel_id, kind, str(info.get("name") or channel_id), guild_id, category)
    if info.get("available_tags") is not None:
        save_forum_tags(shared, channel_id, info["available_tags"])
    if category and category not in categories:
        categories.add(category)
        try:
            parent = client.get_channel(category)
            if isinstance(parent, dict) and parent.get("name"):
                save_category(shared, category, guild_id, str(parent["name"]), parent.get("position"))
        except DiscordError:
            pass   # カテゴリの名前が取れなくても、発言の取り込みは続ける
    return info


def _save(private, shared, threads: list[Thread], excluded, since: datetime, now: datetime, log: Callable[[str], None],
          service_webhooks: tuple[str, ...] = (), until: datetime | None = None) -> None:
    """until：これより前に作られた発言だけを、消されたかを比べる（問い合わせのあとに知らせで入った発言を消さない）。"""
    save_threads(private, shared, threads, excluded, now, service_webhooks=service_webhooks)
    returned = {message.id for thread in threads for message in thread.messages}
    since_iso = since.astimezone(timezone.utc).isoformat()
    until_iso = (until or now).astimezone(timezone.utc).isoformat()
    gone: list[str] = []
    for thread in threads:
        rows = shared.execute("SELECT message_id FROM messages WHERE thread_id = ? AND created_at >= ? AND created_at < ?",
                              (thread.id, since_iso, until_iso))
        gone.extend(message_id for (message_id,) in rows if message_id not in returned)
    if gone:
        delete_messages(private, shared, gone)
        log(f"Discord で消された発言を {len(gone)}件 消しました")
