"""Discord の知らせ（ゲートウェイの dispatch）を、種類ごとに記録の関数へ振り分ける（design/serve.md の1・3）。
知らない種類と、ほかのサーバーの知らせは無視する。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Callable, Collection

from .events import record_events
from .live_messages import channel_changed, message_created, message_updated, thread_changed, thread_seen
from .polls import vote_added, vote_removed
from .purge import delete_channel, delete_messages, delete_thread
from .reaction_times import emoji_key, reaction_added, reaction_removed, reactions_cleared
from .voice import voice_resync, voice_update


def handle_event(private: sqlite3.Connection, shared: sqlite3.Connection, kind: str, data: dict, received_at: datetime, *,
                 guild_id: str, tracked: set[str], excluded: set[str], last_alive: datetime | None,
                 event_users: Callable[[str], list[dict]], channel_ids: Collection[str] = (), forum_ids: Collection[str] = (),
                 service_webhooks: Collection[str] = ()) -> None:
    """Discord の知らせ（ゲートウェイの dispatch）を、種類ごとに記録の関数へ振り分ける。知らない種類と、ほかのサーバーの知らせは無視する。
    channel_ids・forum_ids：発言を記録するチャンネル（ADR 0036）。service_webhooks：設定の service_webhook_ids（ADR 0061）。"""
    if kind == "GUILD_CREATE":
        if str(data.get("id")) != guild_id:
            return
        present = {str(state["user_id"]): str(state["channel_id"])
                   for state in data.get("voice_states", []) if state.get("channel_id")}
        voice_resync(shared, present, received_at, last_alive, tracked, excluded | _bot_ids(shared))
        events = data.get("guild_scheduled_events", [])
        record_events(shared, events, {str(event["id"]): event_users(str(event["id"])) for event in events}, excluded)
        for raw in data.get("threads", []):
            thread_seen(private, shared, raw, received_at, excluded, channel_ids, forum_ids, guild_id)
        return

    if kind == "MESSAGE_CREATE":
        if str(data.get("guild_id")) != guild_id:
            return
        message_created(private, shared, data, received_at, excluded, channel_ids, forum_ids, service_webhooks)
        return

    if kind == "MESSAGE_UPDATE":
        if str(data.get("guild_id")) != guild_id:
            return
        message_updated(private, shared, data, received_at, excluded, channel_ids, forum_ids, service_webhooks)
        return

    if kind == "THREAD_CREATE":
        if str(data.get("guild_id")) != guild_id:
            return
        thread_seen(private, shared, data, received_at, excluded, channel_ids, forum_ids, guild_id)
        return

    if kind == "THREAD_LIST_SYNC":
        if str(data.get("guild_id")) != guild_id:
            return
        for raw in data.get("threads", []):
            thread_seen(private, shared, raw, received_at, excluded, channel_ids, forum_ids, guild_id)
        return

    if kind == "MESSAGE_DELETE":
        if str(data.get("guild_id")) != guild_id:
            return
        delete_messages(private, shared, [str(data["id"])])
        return

    if kind == "MESSAGE_DELETE_BULK":
        if str(data.get("guild_id")) != guild_id:
            return
        delete_messages(private, shared, [str(message_id) for message_id in data.get("ids", [])])
        return

    if kind == "THREAD_DELETE":
        if str(data.get("guild_id")) != guild_id:
            return
        delete_thread(private, shared, str(data["id"]))
        return

    if kind == "THREAD_UPDATE":
        if str(data.get("guild_id")) != guild_id:
            return
        name = data.get("name")
        if not name:
            return
        if str(data.get("owner_id")) in excluded:
            return
        if data.get("parent_id") is not None:   # アーカイブから戻ったスレッドなど、まだ知らないものを足す
            thread_seen(private, shared, data, received_at, excluded, channel_ids, forum_ids, guild_id)
        thread_changed(shared, data, received_at)
        return

    if kind == "CHANNEL_UPDATE":
        if str(data.get("guild_id")) != guild_id:
            return
        if data.get("type") == 4:   # カテゴリ。読んでいるチャンネルが入っているものだけ、表にある
            with shared:
                shared.execute("UPDATE categories SET name = ?, position = ? WHERE category_id = ?", (data.get("name"), data.get("position"), str(data["id"])))
        elif str(data["id"]) in channel_ids or str(data["id"]) in forum_ids:
            channel_changed(shared, data, received_at)
        return

    if kind == "CHANNEL_DELETE":
        if str(data.get("guild_id")) != guild_id:
            return
        if str(data["id"]) in channel_ids or str(data["id"]) in forum_ids:
            delete_channel(private, shared, str(data["id"]))
        return

    if kind == "MESSAGE_POLL_VOTE_ADD":
        if str(data.get("guild_id")) != guild_id:
            return
        vote_added(shared, str(data["message_id"]), int(data["answer_id"]), str(data["user_id"]), received_at, excluded)
        return

    if kind == "MESSAGE_POLL_VOTE_REMOVE":
        if str(data.get("guild_id")) != guild_id:
            return
        vote_removed(shared, str(data["message_id"]), int(data["answer_id"]), str(data["user_id"]), received_at)
        return

    if kind == "VOICE_STATE_UPDATE":
        if str(data.get("guild_id")) != guild_id:
            return
        user_id = str(data["user_id"])
        member = data.get("member") or {}
        if (member.get("user") or {}).get("bot") or user_id in _bot_ids(shared):
            return
        voice_update(shared, user_id, data.get("channel_id"), received_at, tracked, excluded)
        return

    if kind == "MESSAGE_REACTION_ADD":
        if str(data.get("guild_id")) != guild_id:
            return
        # bot のリアクションは、取り込み（collector.py）と同じく記録しない
        if ((data.get("member") or {}).get("user") or {}).get("bot") or str(data["user_id"]) in _bot_ids(shared):
            return
        reaction_added(private, shared, str(data["message_id"]), emoji_key(data["emoji"]), str(data["user_id"]),
                       received_at, excluded, burst=bool(data.get("burst")))
        return

    if kind == "MESSAGE_REACTION_REMOVE":
        if str(data.get("guild_id")) != guild_id:
            return
        reaction_removed(private, shared, str(data["message_id"]), emoji_key(data["emoji"]), str(data["user_id"]))
        return

    if kind == "MESSAGE_REACTION_REMOVE_EMOJI":
        if str(data.get("guild_id")) != guild_id:
            return
        reactions_cleared(private, shared, str(data["message_id"]), emoji_key(data["emoji"]))
        return

    if kind == "MESSAGE_REACTION_REMOVE_ALL":
        if str(data.get("guild_id")) != guild_id:
            return
        reactions_cleared(private, shared, str(data["message_id"]), None)
        return

    if kind in ("GUILD_SCHEDULED_EVENT_CREATE", "GUILD_SCHEDULED_EVENT_UPDATE"):
        if str(data.get("guild_id")) != guild_id:
            return
        event_id = str(data["id"])
        record_events(shared, [data], {event_id: event_users(event_id)}, excluded)
        return

    if kind == "GUILD_SCHEDULED_EVENT_DELETE":
        if str(data.get("guild_id")) != guild_id:
            return
        event_id = str(data["id"])
        copy = dict(data)
        if copy.get("status") in (1, 2):
            copy["status"] = 4
        users = [row[0] for row in shared.execute("SELECT user_id FROM event_interests WHERE event_id = ?", (event_id,))]
        record_events(shared, [copy], {event_id: [{"user": {"id": user_id}} for user_id in users]}, excluded)
        return

    # イベントの「興味あり」の増減（GUILD_SCHEDULED_EVENT_USER_ADD・REMOVE）は受けない。discord.py がその人を覚えていないと捨てるので、
    # 30分ごとのイベントの記録で直す（ADR 0046 判断5）


def _bot_ids(shared: sqlite3.Connection) -> set[str]:
    return {row[0] for row in shared.execute("SELECT user_id FROM members WHERE is_bot = 1")}
