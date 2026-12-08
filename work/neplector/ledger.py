"""台帳への書き込み：取り込んだスレッドと発言を、private.db（本文）と shared.db（本文なし）に書く（ADR 0009・0012）。"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from typing import Collection
from urllib.parse import urlsplit

from .changes import (MESSAGE_CREATE, MESSAGE_UPDATE, POLL_VOTE_ADD, POLL_VOTE_REMOVE, REACTION_ADD, REACTION_REMOVE, THREAD_CREATE,
                      THREAD_UPDATE, record_change)
from .models import Message, Thread, service_webhook_author
from .reply_links import REPLY, record_reply


UNKNOWN_USER = "@unknown-user"   # 外れた人を呼んだところの書き換え。Discord が知らない人を表す形と同じにして、外れたことが分からないようにする
_USER_MENTION = re.compile(r"<@!?(\d+)>")


def hide_mentions(content: str, excluded: set[str]) -> str:
    """本文の中の、外れた人を呼んだところを消す（ADR 0004・0039）。"""
    return _USER_MENTION.sub(lambda match: UNKNOWN_USER if match.group(1) in excluded else match.group(0), content)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _domain(url: str) -> str:
    hostname = urlsplit(url).hostname or ""
    hostname = hostname.lower()
    if hostname.startswith("www."):
        hostname = hostname[4:]
    return hostname


def save_channel(shared: sqlite3.Connection, channel_id: str, kind: str, name: str, guild_id: str | None = None, category_id: str | None = None) -> None:
    with shared:
        shared.execute(
            "INSERT INTO channels (channel_id, kind, name, guild_id, category_id) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(channel_id) DO UPDATE SET reading = 1, kind = excluded.kind, name = excluded.name, "
            "guild_id = COALESCE(excluded.guild_id, guild_id), category_id = COALESCE(excluded.category_id, category_id)",
            (channel_id, kind, name, guild_id, category_id),
        )


def save_forum_tags(shared: sqlite3.Connection, channel_id: str, tags: list[dict]) -> None:
    """フォーラムで選べるタグを、今の一覧に入れ替える（ADR 0039）。"""
    with shared:
        shared.execute("DELETE FROM forum_tags WHERE channel_id = ?", (channel_id,))
        for tag in tags:
            emoji = tag.get("emoji_name") or (f":{tag['emoji_id']}" if tag.get("emoji_id") else None)
            shared.execute("INSERT OR REPLACE INTO forum_tags (channel_id, tag_id, name, emoji) VALUES (?, ?, ?, ?)",
                           (channel_id, str(tag["id"]), str(tag.get("name") or ""), emoji))


def save_category(shared: sqlite3.Connection, category_id: str, guild_id: str | None, name: str, position: int | None) -> None:
    with shared:
        shared.execute("INSERT OR REPLACE INTO categories (category_id, guild_id, name, position) VALUES (?, ?, ?, ?)",
                       (category_id, guild_id, name, position))


def fill_server_marks(shared: sqlite3.Connection) -> None:
    """印の無い古いスレッドと発言に、チャンネルのサーバーの印を付ける（ADR 0035 判断4）。"""
    with shared:
        for table in ("threads", "messages"):
            shared.execute(f"UPDATE {table} SET guild_id = (SELECT c.guild_id FROM channels c WHERE c.channel_id = {table}.channel_id) WHERE guild_id IS NULL")


def _is_stale(shared: sqlite3.Connection, message: Message) -> bool:
    """取り込みの答えが、知らせで記録した編集より古いか。知らせの時刻はマイクロ秒まで、取り込みの答えはミリ秒までなので、
    ミリ秒にそろえて比べる（そろえないと、同じ編集が少し新しく見えて、毎回飛ばしてしまう）。"""
    row = shared.execute("SELECT edited_at FROM messages WHERE message_id = ?", (message.id,)).fetchone()
    if row is None or row[0] is None:
        return False
    if message.edited_at is None:
        return True
    recorded = datetime.fromisoformat(row[0])
    return _to_millis(recorded) > _to_millis(message.edited_at)


def _to_millis(moment: datetime) -> datetime:
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


def _save_reactions(shared: sqlite3.Connection, message: Message, thread: Thread, excluded: set[str], now: datetime) -> None:
    """取り込みで分かったリアクションに合わせる。取り込みを始めた後に知らせで付いた分は、古い答えで消さない（ADR 0036）。"""
    rows = shared.execute("SELECT emoji, user_id, burst FROM reactions WHERE message_id = ?", (message.id,)).fetchall()
    old = {(emoji, user_id) for emoji, user_id, _ in rows}
    bursts = {(reaction.emoji, user_id) for reaction in message.reactions for user_id in reaction.burst_user_ids if user_id not in excluded}
    new = bursts | {(reaction.emoji, user_id) for reaction in message.reactions for user_id in reaction.user_ids if user_id not in excluded}
    for emoji, user_id, burst in rows:   # 同じ人の同じ絵文字で、種類だけ分かった・変わった
        if (emoji, user_id) in new and burst != int((emoji, user_id) in bursts):
            shared.execute("UPDATE reactions SET burst = ? WHERE message_id = ? AND emoji = ? AND user_id = ?",
                           (int((emoji, user_id) in bursts), message.id, emoji, user_id))
    for emoji, user_id in old - new:
        reacted = shared.execute("SELECT reacted_at FROM reaction_times WHERE message_id = ? AND emoji = ? AND user_id = ?",
                                 (message.id, emoji, user_id)).fetchone()
        if reacted is not None and datetime.fromisoformat(reacted[0]) >= now:
            continue
        shared.execute("DELETE FROM reactions WHERE message_id = ? AND emoji = ? AND user_id = ?", (message.id, emoji, user_id))
        record_change(shared, REACTION_REMOVE, now, message_id=message.id, thread_id=thread.id, channel_id=thread.parent_id,
                      user_id=user_id, emoji=emoji)
    for emoji, user_id in new - old:
        burst = int((emoji, user_id) in bursts)
        shared.execute("INSERT OR IGNORE INTO reactions (message_id, emoji, user_id, burst) VALUES (?, ?, ?, ?)", (message.id, emoji, user_id, burst))
        record_change(shared, REACTION_ADD, now, message_id=message.id, thread_id=thread.id, channel_id=thread.parent_id,
                      user_id=user_id, emoji=emoji, burst=burst)


def _attribute_service_webhooks(private: sqlite3.Connection, shared: sqlite3.Connection, threads: list[Thread], excluded: set[str],
                                service_webhooks: Collection[str]) -> list[Thread]:
    """サービスの Webhook の発言を、書いた人の発言にする（ADR 0061）。書いた人が外れた人なら、bot の発言として
    記録済みの行があれば消す（ふつうの外れた人の発言と同じに、何も残さない。ADR 0004）。"""
    known = dict(private.execute("SELECT message_id, user_id FROM webhook_authors").fetchall())
    threads = [replace(thread, messages=tuple(service_webhook_author(message, service_webhooks, known) for message in thread.messages))
               for thread in threads]
    hidden = [message.id for thread in threads for message in thread.messages
              if message.webhook_id in service_webhooks and not message.author_is_bot and message.author_id in excluded]
    stored = [message_id for message_id in hidden if shared.execute("SELECT 1 FROM messages WHERE message_id = ?", (message_id,)).fetchone()]
    if stored:
        from .purge import delete_messages   # purge が ledger を読むので、ここで読む
        delete_messages(private, shared, stored, remember=False)
    return threads


def import_webhook_authors(private: sqlite3.Connection, rows: list[tuple[str, str]]) -> int:
    """サービスから渡された「過去の Webhook の発言 → 書いた人」の一覧を取り込む（ADR 0061）。次に取り込み直したときに効く。"""
    for message_id, user_id in rows:
        if not (message_id.isdigit() and user_id.isdigit()):
            raise ValueError(f"発言の ID と書いた人の ID は、数字だけで書いてください（{message_id}・{user_id}）")
    with private:
        private.executemany("INSERT OR REPLACE INTO webhook_authors (message_id, user_id) VALUES (?, ?)", rows)
    return len(rows)


def save_threads(
    private: sqlite3.Connection,
    shared: sqlite3.Connection,
    threads: list[Thread],
    excluded: set[str],
    now: datetime,
    from_gateway: bool = False,
    service_webhooks: Collection[str] = (),
) -> None:
    """from_gateway：知らせ1つを記録するとき。知らせには無いもの（スレッドのタグ・リアクション・投票の票）を、今の記録のまま残す。
    service_webhooks：設定の service_webhook_ids。その Webhook の発言は、名前の末尾の ID の人の発言として記録する（ADR 0061）。"""
    # 取り込みの途中で消された発言とスレッドは、書き戻さない（ADR 0036）
    gone = {row[0] for row in private.execute("SELECT item_id FROM recently_deleted")}
    threads = [thread for thread in threads if thread.id not in gone]
    if service_webhooks:
        threads = _attribute_service_webhooks(private, shared, threads, excluded, service_webhooks)
    skipped = gone | {message.id for thread in threads for message in thread.messages if _is_stale(shared, message)}

    with shared:
        for thread in threads:
            for message in thread.messages:
                if message.author_id in excluded or message.id in skipped:
                    continue
                person = not message.author_is_bot and message.type in (0, 19)
                source = message.forward_source
                if person and source is not None and source.content.strip():   # 転送した人が見せた引用として、本文と同じ扱い（ADR 0040）
                    shared.execute("INSERT OR REPLACE INTO forward_texts (message_id, thread_id, created_at, content) VALUES (?, ?, ?, ?)",
                                   (message.id, thread.id, _iso(message.created_at), hide_mentions(source.content, excluded)))
                if not (person and message.content.strip()):
                    continue
                content = hide_mentions(message.content, excluded)
                existing = shared.execute(
                    "SELECT content FROM texts WHERE message_id = ?", (message.id,)
                ).fetchone()
                if existing is None:
                    shared.execute(
                        "INSERT INTO texts (message_id, thread_id, created_at, content, edited_at) "
                        "VALUES (?, ?, ?, ?, NULL)",
                        (message.id, thread.id, _iso(message.created_at), content),
                    )
                elif existing[0] != content:
                    shared.execute(
                        "UPDATE texts SET content = ?, edited_at = ? WHERE message_id = ?",
                        (content, _iso(now), message.id),
                    )

    with shared:
        for thread in threads:
            if thread.owner_id in excluded:
                owner_id = None
                title = None
            else:
                owner_id = thread.owner_id if thread.owner_id else None
                title = thread.title
            tags = json.dumps(list(thread.tags), ensure_ascii=False)
            guild_row = shared.execute("SELECT guild_id FROM channels WHERE channel_id = ?", (thread.parent_id,)).fetchone()
            guild_id = guild_row[0] if guild_row else None
            before = shared.execute("SELECT title, tags, archived, locked FROM threads WHERE thread_id = ?", (thread.id,)).fetchone()
            if before is None:
                record_change(shared, THREAD_CREATE, now, thread_id=thread.id, channel_id=thread.parent_id, user_id=owner_id)
            elif not from_gateway and before != (title, tags, int(thread.archived), int(thread.locked)):
                record_change(shared, THREAD_UPDATE, now, thread_id=thread.id, channel_id=thread.parent_id, user_id=owner_id)
            conflict = ("DO NOTHING" if from_gateway else
                        "DO UPDATE SET channel_id = excluded.channel_id, owner_id = excluded.owner_id, "
                        "created_at = excluded.created_at, title = excluded.title, tags = excluded.tags, "
                        "guild_id = COALESCE(excluded.guild_id, guild_id), archived = excluded.archived, locked = excluded.locked")
            shared.execute(
                "INSERT INTO threads (thread_id, channel_id, owner_id, created_at, title, tags, guild_id, archived, locked) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(thread_id) {conflict}",
                (thread.id, thread.parent_id, owner_id, _iso(thread.created_at), title, tags, guild_id, int(thread.archived), int(thread.locked)),
            )

            for message in thread.messages:
                if message.author_id in excluded or message.id in skipped:
                    continue
                counted = int(
                    not message.author_is_bot
                    and message.type in (0, 19)
                    and (
                        bool(message.content.strip())
                        or message.has_attachments
                        or message.sticker
                        or message.forwarded
                        or message.poll is not None
                    )
                )
                stored = shared.execute("SELECT edited_at, length, pinned, flags FROM messages WHERE message_id = ?", (message.id,)).fetchone()
                edited_at = _iso(message.edited_at) if message.edited_at is not None else None
                if stored is None:
                    record_change(shared, MESSAGE_CREATE, now, message_id=message.id, thread_id=thread.id, channel_id=thread.parent_id,
                                  user_id=message.author_id, counted=counted)
                elif stored != (edited_at, len(message.content), int(message.pinned), message.flags):
                    record_change(shared, MESSAGE_UPDATE, now, message_id=message.id, thread_id=thread.id, channel_id=thread.parent_id,
                                  user_id=message.author_id, counted=counted)
                shared.execute(
                    "INSERT INTO messages "
                    "(message_id, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length, type, edited_at, pinned, sticker, forwarded, guild_id, flags, webhook_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(message_id) DO UPDATE SET "
                    "guild_id = COALESCE(excluded.guild_id, guild_id), "
                    "thread_id = excluded.thread_id, channel_id = excluded.channel_id, "
                    "author_id = excluded.author_id, created_at = excluded.created_at, "
                    "reply_to_id = excluded.reply_to_id, counted = excluded.counted, "
                    "has_attachments = excluded.has_attachments, length = excluded.length, "
                    "type = excluded.type, edited_at = excluded.edited_at, "
                    "pinned = excluded.pinned, sticker = excluded.sticker, forwarded = excluded.forwarded, "
                    "flags = excluded.flags, webhook_id = excluded.webhook_id",
                    (
                        message.id,
                        thread.id,
                        thread.parent_id,
                        message.author_id,
                        _iso(message.created_at),
                        message.reply_to_id,
                        counted,
                        int(message.has_attachments),
                        len(message.content),
                        message.type,
                        edited_at,
                        int(message.pinned),
                        int(message.sticker),
                        int(message.forwarded),
                        guild_id,
                        message.flags,
                        message.webhook_id,
                    ),
                )

                if counted and message.reply_to_id is not None:   # 返信ボタンは事実。ここで親が決まる（ADR 0030 判断1）
                    record_reply(shared, message.id, REPLY, message.reply_to_id, "button", now, thread.id, thread.parent_id, message.author_id)

                old_votes = set(shared.execute("SELECT answer_id, user_id FROM poll_votes WHERE message_id = ?", (message.id,)).fetchall())
                refreshed = ("links", "attachments", "attachment_files", "attachment_names", "mentions", "message_stickers", "forwards")
                if not from_gateway:
                    refreshed += ("polls", "poll_answers", "poll_votes")
                for table in refreshed:
                    shared.execute(f"DELETE FROM {table} WHERE message_id = ?", (message.id,))
                for url in message.links:
                    shared.execute(
                        "INSERT INTO links (message_id, url, domain) VALUES (?, ?, ?)",
                        (message.id, url, _domain(url)),
                    )
                for kind, count in sorted({kind: message.attachment_kinds.count(kind) for kind in message.attachment_kinds}.items()):
                    shared.execute(
                        "INSERT INTO attachments (message_id, kind, count) VALUES (?, ?, ?)",
                        (message.id, kind, count),
                    )
                for item in message.attachment_files:
                    shared.execute(
                        "INSERT OR REPLACE INTO attachment_files (message_id, attachment_id, kind, content_type, extension, size, url, url_at, width, height, duration_secs, spoiler, from_forward) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (message.id, item.id, item.kind, item.content_type, item.extension, item.size, item.url, _iso(now),
                         item.width, item.height, item.duration_secs, int(item.spoiler), int(item.from_forward)),
                    )
                    if (item.filename or item.title) and not message.author_is_bot and message.type in (0, 19):   # bot の投稿の本文と同じく、残さない
                        shared.execute("INSERT OR REPLACE INTO attachment_names (message_id, attachment_id, filename, title, created_at) VALUES (?, ?, ?, ?, ?)",
                                       (message.id, item.id, item.filename or "", item.title, _iso(message.created_at)))
                kept = [item.id for item in message.attachment_files if (item.filename or item.title) and not message.author_is_bot and message.type in (0, 19)]
                for table in ("image_texts", "image_readings"):   # 編集で外された画像を読んだ結果は消す（ADR 0063 判断5）
                    shared.execute(f"DELETE FROM {table} WHERE message_id = ? AND attachment_id NOT IN ({', '.join('?' * len(kept))})",
                                   (message.id, *kept))
                for sticker in message.stickers:
                    shared.execute("INSERT OR REPLACE INTO message_stickers (message_id, sticker_id, name, format_type) VALUES (?, ?, ?, ?)",
                                   (message.id, sticker.id, sticker.name, sticker.format_type))
                if message.forward_source is not None:
                    source = message.forward_source
                    shared.execute("INSERT OR REPLACE INTO forwards (message_id, source_message_id, source_channel_id, source_guild_id, source_created_at) VALUES (?, ?, ?, ?, ?)",
                                   (message.id, source.message_id, source.channel_id, source.guild_id, _iso(source.created_at) if source.created_at else None))
                for kind, target_id in message.mentions:
                    if kind == "user" and target_id in excluded:
                        continue
                    shared.execute(
                        "INSERT OR IGNORE INTO mentions (message_id, kind, target_id) VALUES (?, ?, ?)",
                        (message.id, kind, target_id),
                    )
                if message.poll is not None:
                    poll = message.poll
                    shared.execute(
                        "INSERT OR IGNORE INTO polls (message_id, question, expires_at, multiselect) VALUES (?, ?, ?, ?)",
                        (
                            message.id,
                            poll.question,
                            _iso(poll.expires_at) if poll.expires_at is not None else None,
                            int(poll.multiselect),
                        ),
                    )
                    emojis = dict(poll.answer_emojis)
                    for answer_id, text in poll.answers:
                        shared.execute(
                            "INSERT OR IGNORE INTO poll_answers (message_id, answer_id, text, emoji) VALUES (?, ?, ?, ?)",
                            (message.id, answer_id, text, emojis.get(answer_id)),
                        )
                    for answer_id, user_id in poll.votes:
                        if user_id in excluded:
                            continue
                        shared.execute(
                            "INSERT OR IGNORE INTO poll_votes (message_id, answer_id, user_id) VALUES (?, ?, ?)",
                            (message.id, answer_id, user_id),
                        )
                    if not from_gateway:   # 止まっていたあいだの票も、変わったことに残す（ADR 0039）
                        new_votes = {(answer_id, user_id) for answer_id, user_id in poll.votes if user_id not in excluded}
                        for kind, votes in ((POLL_VOTE_REMOVE, old_votes - new_votes), (POLL_VOTE_ADD, new_votes - old_votes)):
                            for answer_id, user_id in sorted(votes):
                                record_change(shared, kind, now, message_id=message.id, thread_id=thread.id, channel_id=thread.parent_id,
                                              user_id=user_id, answer_id=answer_id)

                if not from_gateway:
                    _save_reactions(shared, message, thread, excluded, now)
