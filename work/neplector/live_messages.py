"""発言とスレッドの知らせを、届いたときに記録する（ADR 0030 の即時・ADR 0036）。

- 知らせは bot が見えるすべてのチャンネルから届く。**設定で選んだチャンネルと、その中のスレッドだけ**を記録し、ほかは何も残さない
- 知らないスレッドの発言は捨てる。次の1回の処理の取り込みが拾う。ここでは Discord に問い合わせない（知らせの処理を止めないため）
- 外れた人の発言は `save_threads` が捨てる
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Collection

from .changes import CHANNEL_UPDATE, THREAD_UPDATE, record_change
from .ledger import save_forum_tags, save_threads
from .members import _avatar_url, _display_name, _joined_at
from .models import Thread, is_private_thread, parse_message, parse_thread, snowflake_to_datetime


def tracked_thread(shared: sqlite3.Connection, channel_id: str, channel_ids: Collection[str], forum_ids: Collection[str]) -> Thread | None:
    """知らせの channel_id（チャンネルか、スレッドの ID）を、記録するスレッドにする。記録しない場所なら None。"""
    row = shared.execute("SELECT channel_id, owner_id, created_at, title, tags FROM threads WHERE thread_id = ?", (channel_id,)).fetchone()
    if row is not None:
        parent_id, owner_id, created_at, title, tags = row
        if parent_id not in channel_ids and parent_id not in forum_ids:
            return None
        return Thread(id=channel_id, parent_id=parent_id, title=title or "", tags=tuple(json.loads(tags)),
                      created_at=datetime.fromisoformat(created_at), messages=(), owner_id=owner_id or "")
    if channel_id in channel_ids:   # チャンネル本体。題名の形は取り込み（collector.py）と同じ
        name = shared.execute("SELECT name FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
        return Thread(id=channel_id, parent_id=channel_id, title=f"#{name[0] if name else channel_id}", tags=(),
                      created_at=snowflake_to_datetime(channel_id), messages=())
    return None


def _ensure_channel(shared: sqlite3.Connection, channel_id: str, channel_ids: Collection[str], guild_id: str | None) -> None:
    """まだ取り込みで見ていないチャンネルを、サーバーの印が付くように足す。名前は次の取り込みで直る。"""
    with shared:
        shared.execute("INSERT OR IGNORE INTO channels (channel_id, kind, name, guild_id) VALUES (?, ?, ?, ?)",
                       (channel_id, "text" if channel_id in channel_ids else "forum", channel_id, guild_id))


def _member_seen(shared: sqlite3.Connection, data: dict, guild_id: str | None, excluded: set[str]) -> None:
    """発言の知らせに入っている名前とアイコンで、名簿を直す。入ったばかりの人や名前を変えた人を、30分ごとの記録まで待たせない（ADR 0039）。"""
    author, member = data.get("author") or {}, data.get("member")
    user_id = str(author.get("id", ""))
    if not member or not guild_id or not user_id or author.get("bot") or data.get("webhook_id") or user_id in excluded:
        return
    whole = {**member, "user": {**author, "id": user_id}}
    name, avatar, joined = _display_name(whole), _avatar_url(whole), _joined_at(whole)
    with shared:
        shared.execute("INSERT OR IGNORE INTO members (user_id, display_name, avatar_url, is_bot, joined_at) VALUES (?, ?, ?, 0, ?)",
                       (user_id, name, avatar, joined))
        shared.execute("INSERT INTO member_servers (guild_id, user_id, display_name, avatar_url, joined_at) VALUES (?, ?, ?, ?, ?) "
                       "ON CONFLICT(guild_id, user_id) DO UPDATE SET display_name = excluded.display_name, avatar_url = excluded.avatar_url",
                       (guild_id, user_id, name, avatar, joined))


def message_created(private: sqlite3.Connection, shared: sqlite3.Connection, data: dict, at: datetime, excluded: set[str],
                    channel_ids: Collection[str], forum_ids: Collection[str], service_webhooks: Collection[str] = ()) -> None:
    thread = tracked_thread(shared, str(data["channel_id"]), channel_ids, forum_ids)
    if thread is None:
        return
    guild_id = str(data["guild_id"]) if data.get("guild_id") else None
    _ensure_channel(shared, thread.parent_id, channel_ids, guild_id)
    message = parse_message(data)
    _member_seen(shared, data, guild_id, excluded)
    save_threads(private, shared, [Thread(thread.id, thread.parent_id, thread.title, thread.tags, thread.created_at, (message,), thread.owner_id)],
                 excluded, at, from_gateway=True, service_webhooks=service_webhooks)


def message_updated(private: sqlite3.Connection, shared: sqlite3.Connection, data: dict, at: datetime, excluded: set[str],
                    channel_ids: Collection[str], forum_ids: Collection[str], service_webhooks: Collection[str] = ()) -> None:
    """編集・ピン留めの知らせ。リンクの展開だけの知らせは中身が欠けるので、無視する。台帳に無い発言は、取り込みに任せる。"""
    if "author" not in data or "timestamp" not in data or "content" not in data or "attachments" not in data:
        return
    if shared.execute("SELECT 1 FROM messages WHERE message_id = ?", (str(data["id"]),)).fetchone() is None:
        return
    message_created(private, shared, data, at, excluded, channel_ids, forum_ids, service_webhooks)


def thread_seen(private: sqlite3.Connection, shared: sqlite3.Connection, raw: dict, at: datetime, excluded: set[str],
                channel_ids: Collection[str], forum_ids: Collection[str], guild_id: str | None = None) -> None:
    """スレッドを知った（作られた・つないだときの一覧・アーカイブから戻った）。記録するチャンネルの中にあれば、無いときだけ台帳に足す。"""
    parent_id = str(raw.get("parent_id"))
    if (parent_id not in channel_ids and parent_id not in forum_ids) or is_private_thread(raw):
        return
    _ensure_channel(shared, parent_id, channel_ids, guild_id)
    save_threads(private, shared, [parse_thread(raw, {})], excluded, at, from_gateway=True)


def thread_changed(shared: sqlite3.Connection, raw: dict, at: datetime) -> None:
    """スレッドの題名・タグ・アーカイブ・ロックが変わった。"""
    thread_id = str(raw["id"])
    metadata = raw.get("thread_metadata") or {}
    with shared:
        row = shared.execute("SELECT title, tags, archived, locked, channel_id, owner_id FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
        if row is None:
            return
        tags = row[1]
        if raw.get("applied_tags") is not None:
            names = dict(shared.execute("SELECT tag_id, name FROM forum_tags WHERE channel_id = ?", (row[4],)).fetchall())
            if names:   # 一覧がまだ無いときは、次の取り込みに任せる
                tags = json.dumps([names[str(tag)] for tag in raw["applied_tags"] if str(tag) in names], ensure_ascii=False)
        new = (raw.get("name") or row[0], tags, int(bool(metadata.get("archived", row[2]))), int(bool(metadata.get("locked", row[3]))))
        if new == row[:4]:
            return
        shared.execute("UPDATE threads SET title = ?, tags = ?, archived = ?, locked = ? WHERE thread_id = ?", (*new, thread_id))
        record_change(shared, THREAD_UPDATE, at, thread_id=thread_id, channel_id=row[4], user_id=row[5])


def channel_changed(shared: sqlite3.Connection, raw: dict, at: datetime) -> None:
    """読んでいるチャンネルの名前・カテゴリ・タグの一覧が変わった（ADR 0039）。"""
    channel_id = str(raw["id"])
    with shared:
        row = shared.execute("SELECT name, category_id FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
    if row is None:
        return
    new = (str(raw.get("name") or row[0]), str(raw["parent_id"]) if raw.get("parent_id") else None)
    tags_before = shared.execute("SELECT tag_id, name, emoji FROM forum_tags WHERE channel_id = ? ORDER BY tag_id", (channel_id,)).fetchall()
    if raw.get("available_tags") is not None:
        save_forum_tags(shared, channel_id, raw["available_tags"])
    tags_after = shared.execute("SELECT tag_id, name, emoji FROM forum_tags WHERE channel_id = ? ORDER BY tag_id", (channel_id,)).fetchall()
    if new == row and tags_before == tags_after:
        return
    with shared:
        shared.execute("UPDATE channels SET name = ?, category_id = ? WHERE channel_id = ?", (*new, channel_id))
        record_change(shared, CHANNEL_UPDATE, at, channel_id=channel_id)
