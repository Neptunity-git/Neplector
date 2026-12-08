"""カテゴリごとに読む（ADR 0040）。設定の category_ids のカテゴリの中のチャンネルを、新しくできたものも含めて、すべて読む。

- 読むのは、そのサーバーの `member`（設定の api.role）の人が見られるチャンネルだけ（ADR 0033）。確かめられないときは読まない
- 見えなくなった・カテゴリの外へ出たチャンネルは読むのをやめる。これまでの記録は残す
- 設定の exclude_channel_ids・ログ・バックアップのチャンネルは読まない
- チャンネルができたら知らせで受けてすぐ読み始め、1回の処理ごとに Discord の一覧と合わせる（止まっていたあいだの分も拾う）
- 運営者には1回の処理のときに、増えた・やめたチャンネルを知らせる。知らせの処理の中では Discord に問い合わせない
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable

from .changes import CHANNEL_CREATE, CHANNEL_STOP, record_change
from .config import Config, Server
from .discord_requests import DiscordError
from .ledger import save_channel, save_forum_tags
from .private_state import get_state, set_state

KINDS = {0: "text", 5: "text", 15: "forum", 16: "forum"}   # テキスト・アナウンス・フォーラム・メディア。ボイスは読まない
TOLD_KEY = "category.told"            # 運営者に知らせ終わった、自動で読んでいるチャンネル
ROLES_KEY = "category.roles.{}"       # サーバーのロールの権限の控え。知らせを受けたときに Discord に聞かずに見分けるため
VIEW_CHANNEL, ADMINISTRATOR = 1 << 10, 1 << 3


def visible_to_role(channel: dict, guild_id: str, roles: list[dict], role_name: str) -> bool | None:
    """そのロールの人が、チャンネルを見られるか（ADR 0033）。サーバーにそのロールが無ければ None（まだ作っていない）。人ごとの権限は見ない。"""
    by_id = {str(role["id"]): role for role in roles}
    role = next((item for item in roles if item.get("name") == role_name), None)
    if role is None:
        return None
    allowed = int((by_id.get(guild_id) or {}).get("permissions") or 0) | int(role.get("permissions") or 0)
    if allowed & ADMINISTRATOR:
        return True
    overwrites = {str(item.get("id")): item for item in channel.get("permission_overwrites") or []}
    for target in (guild_id, str(role["id"])):   # Discord の決まり：全員の上書きのあとに、ロールの上書き
        if target in overwrites:
            allowed = (allowed & ~int(overwrites[target].get("deny") or 0)) | int(overwrites[target].get("allow") or 0)
    return bool(allowed & VIEW_CHANNEL)


def _wanted(channel: dict, server: Server, config: Config, roles: list[dict] | None) -> bool:
    """自動で読むチャンネルか。設定に書いたチャンネルは、ここでは数えない。確かめられないときは読まない。"""
    channel_id = str(channel.get("id"))
    if channel.get("type") not in KINDS or str(channel.get("parent_id")) not in server.category_ids:
        return False
    if channel_id in (*server.channel_ids, *server.forum_ids, *config.exclude_channel_ids, config.log_channel_id, config.backup_channel_id):
        return False
    return bool(config.api.role and roles is not None and visible_to_role(channel, server.guild_id, roles, config.api.role))


def with_auto_channels(config: Config, private: sqlite3.Connection) -> Config:
    """設定のチャンネルに、自動で読むチャンネルを足した設定を返す。"""
    if not any(server.category_ids for server in config.servers):
        return config
    extra: dict[str, dict[str, list[str]]] = {}
    for channel_id, guild_id, kind in private.execute("SELECT channel_id, guild_id, kind FROM auto_channels ORDER BY channel_id"):
        extra.setdefault(guild_id, {"text": [], "forum": []})[kind].append(channel_id)

    def grown(server: Server) -> Server:
        more = extra.get(server.guild_id, {"text": [], "forum": []})
        return replace(server, channel_ids=(*server.channel_ids, *more["text"]), forum_ids=(*server.forum_ids, *more["forum"]))

    first = grown(config.servers[0])
    return replace(config, channel_ids=first.channel_ids, forum_ids=first.forum_ids, extra_servers=tuple(grown(server) for server in config.extra_servers))


def _start(private: sqlite3.Connection, shared: sqlite3.Connection, channel: dict, server: Server, at: datetime) -> None:
    channel_id = str(channel["id"])
    kind = KINDS[channel["type"]]
    with private:
        private.execute("INSERT OR IGNORE INTO auto_channels (channel_id, guild_id, kind, since) VALUES (?, ?, ?, ?)",
                        (channel_id, server.guild_id, kind, at.astimezone(timezone.utc).isoformat()))
    save_channel(shared, channel_id, kind, str(channel.get("name") or channel_id), server.guild_id, str(channel["parent_id"]))
    if channel.get("available_tags") is not None:
        save_forum_tags(shared, channel_id, channel["available_tags"])
    with shared:
        record_change(shared, CHANNEL_CREATE, at, channel_id=channel_id)


def _stop(private: sqlite3.Connection, shared: sqlite3.Connection, channel_id: str, at: datetime) -> None:
    with private:
        private.execute("DELETE FROM auto_channels WHERE channel_id = ?", (channel_id,))
    with shared:
        shared.execute("UPDATE channels SET reading = 0 WHERE channel_id = ?", (channel_id,))
        record_change(shared, CHANNEL_STOP, at, channel_id=channel_id)


def _is_reading(private: sqlite3.Connection, channel_id: str) -> bool:
    return private.execute("SELECT 1 FROM auto_channels WHERE channel_id = ?", (channel_id,)).fetchone() is not None


def channel_event(private: sqlite3.Connection, shared: sqlite3.Connection, config: Config, server: Server, channel: dict, at: datetime) -> None:
    """チャンネルができた・変わった知らせ。Discord に問い合わせず、控えのロールの権限で見分ける。控えが無ければ、次の1回の処理に任せる。"""
    if not server.category_ids:
        return
    saved = get_state(private, ROLES_KEY.format(server.guild_id))
    if saved is None:
        return
    wanted = _wanted(channel, server, config, json.loads(saved))
    reading = _is_reading(private, str(channel["id"]))
    if wanted and not reading:
        _start(private, shared, channel, server, at)
    elif reading and not wanted:
        _stop(private, shared, str(channel["id"]), at)


def reconcile(client: Any, private: sqlite3.Connection, shared: sqlite3.Connection, config: Config, now: datetime,
              log: Callable[[str], None] = print, tell: Callable[[str], None] | None = None) -> Config:
    """Discord の一覧と合わせて、自動で読むチャンネルを足した設定を返す。一覧を読めないサーバーは、今の記録のまま。"""
    for server in config.servers:
        if not server.category_ids:
            continue
        try:
            roles, channels = client.list_roles(server.guild_id), client.list_guild_channels(server.guild_id)
        except DiscordError as error:
            if error.status not in (403, 404):
                raise
            log(f"サーバー {server.guild_id} のチャンネルの一覧を読めません（{error.status}）")
            continue
        set_state(private, ROLES_KEY.format(server.guild_id), json.dumps(
            [{"id": str(role["id"]), "name": role.get("name"), "permissions": str(role.get("permissions") or 0)} for role in roles], ensure_ascii=False))
        by_id = {str(channel["id"]): channel for channel in channels}
        wanted = {channel_id for channel_id, channel in by_id.items() if _wanted(channel, server, config, roles)}
        reading = {row[0] for row in private.execute("SELECT channel_id FROM auto_channels WHERE guild_id = ?", (server.guild_id,))}
        for channel_id in sorted(wanted - reading):
            _start(private, shared, by_id[channel_id], server, now)
        for channel_id in sorted(reading - wanted):
            if channel_id in by_id:   # 消えたチャンネルは、取り込みが記録ごと消す
                _stop(private, shared, channel_id, now)
        if config.api.role and all(role.get("name") != config.api.role for role in roles):
            log(f"サーバー {server.guild_id} に「{config.api.role}」のロールが無いので、カテゴリのチャンネルを読みません")
    _tell_changes(private, log, tell)
    return with_auto_channels(config, private)


def _tell_changes(private: sqlite3.Connection, log: Callable[[str], None], tell: Callable[[str], None] | None) -> None:
    current = {row[0] for row in private.execute("SELECT channel_id FROM auto_channels")}
    told = set(json.loads(get_state(private, TOLD_KEY) or "[]"))
    for channel_id, text in [(item, f"カテゴリのチャンネル {item} を読み始めました") for item in sorted(current - told)] + \
                            [(item, f"チャンネル {item} を読むのをやめました（カテゴリの外へ出た・`member` に見えなくなった・消された。記録は、消されたとき以外は残しています）") for item in sorted(told - current)]:
        log(text)
        if tell is not None:
            tell(text)
    set_state(private, TOLD_KEY, json.dumps(sorted(current)))


def channels_to_fetch_whole(private: sqlite3.Connection) -> set[str]:
    """まだ過去の発言を取っていない、自動で読むチャンネル。"""
    return {row[0] for row in private.execute("SELECT channel_id FROM auto_channels WHERE fetched_whole = 0")}


def mark_fetched_whole(private: sqlite3.Connection, channel_id: str) -> None:
    with private:
        private.execute("UPDATE auto_channels SET fetched_whole = 1 WHERE channel_id = ?", (channel_id,))
