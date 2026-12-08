"""区切りの中に発言のあったスレッドを、台帳（shared.db）と本文（private.db）から組み立て直す。AI に渡すのは、数える発言だけ。
同じ会話の組（ADR 0035 判断7・0048）は、組の全部の発言を時刻順に並べた1つのスレッドにする。スレッドの ID は組の ID。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone

from .models import Message, Reaction, Thread
from .pairs import key_of, pair_keys


def load_threads(
    private: sqlite3.Connection,
    shared: sqlite3.Connection,
    start: datetime,
    end: datetime,
) -> list[Thread]:
    """区切りの中に発言のあったスレッドを、台帳（shared.db）と本文（private.db）から組み立て直す。AI に渡すのは、数える発言だけ。"""
    start_iso = start.astimezone(timezone.utc).isoformat()
    end_iso = end.astimezone(timezone.utc).isoformat()

    # 対象のスレッド：shared の messages に、counted = 1 で、created_at が区切りの中の発言が1つ以上あるスレッド
    cursor = shared.execute(
        """
        SELECT DISTINCT thread_id
        FROM messages
        WHERE counted = 1 AND created_at >= ? AND created_at < ?
        """,
        (start_iso, end_iso),
    )
    thread_ids = [row[0] for row in cursor.fetchall()]
    if not thread_ids:
        return []
    # 組の相手も読む。区切りの中に発言が無くても、会話の流れに要る
    keys = pair_keys(shared)
    wanted = {key_of(keys, thread_id) for thread_id in thread_ids}
    thread_ids += sorted(item for item, pair_id in keys.items() if pair_id in wanted and item not in thread_ids)

    # threads の表の情報（無いスレッドは後で補う）
    thread_meta: dict[str, dict] = {}
    for thread_id in thread_ids:
        row = shared.execute(
            """
            SELECT channel_id, owner_id, created_at, title, tags
            FROM threads
            WHERE thread_id = ?
            """,
            (thread_id,),
        ).fetchone()
        if row is not None:
            channel_id, owner_id, created_at, title, tags = row
            thread_meta[thread_id] = {
                "channel_id": channel_id,
                "owner_id": owner_id if owner_id is not None else "",
                "created_at": datetime.fromisoformat(created_at),
                "title": title if title is not None else "",
                "tags": tuple(json.loads(tags)) if tags else (),
            }

    # 対象のスレッドの全部の期間の発言のうち、counted = 1 かつ texts に本文があるもの
    # 発言と本文を、Python の dict で message_id ごとに繋ぐ
    messages_by_thread: dict[str, list[Message]] = {thread_id: [] for thread_id in thread_ids}
    for thread_id in thread_ids:
        # shared から、counted = 1 の発言のメタデータを読む
        cursor = shared.execute(
            """
            SELECT message_id, author_id, reply_to_id, created_at, has_attachments, channel_id
            FROM messages
            WHERE thread_id = ? AND counted = 1
            """,
            (thread_id,),
        )
        shared_rows = cursor.fetchall()

        # そのスレッドの本文を読む
        text_cursor = shared.execute(
            "SELECT message_id, content FROM texts WHERE thread_id = ?",
            (thread_id,),
        )
        texts: dict[str, str] = {row[0]: row[1] for row in text_cursor.fetchall()}

        for message_id, author_id, reply_to_id, created_at, has_attachments, channel_id in shared_rows:
            # 本文が無い発言は入れない
            if message_id not in texts:
                continue
            content = texts[message_id]

            # reactions を絵文字ごとにまとめる
            reaction_cursor = shared.execute(
                """
                SELECT emoji, user_id
                FROM reactions
                WHERE message_id = ?
                ORDER BY rowid
                """,
                (message_id,),
            )
            reactions: list[Reaction] = []
            emoji_order: list[str] = []
            emoji_users: dict[str, list[str]] = {}
            for emoji, user_id in reaction_cursor.fetchall():
                if emoji not in emoji_users:
                    emoji_users[emoji] = []
                    emoji_order.append(emoji)
                emoji_users[emoji].append(user_id)
            for emoji in emoji_order:
                user_ids = tuple(emoji_users[emoji])
                reactions.append(Reaction(emoji=emoji, count=len(user_ids), user_ids=user_ids))

            messages_by_thread[thread_id].append(
                Message(
                    id=message_id,
                    author_id=author_id,
                    author_is_bot=False,
                    type=0,
                    content=content,
                    created_at=datetime.fromisoformat(created_at),
                    reply_to_id=reply_to_id,
                    reactions=tuple(reactions),
                    has_attachments=bool(has_attachments),
                    author_name="",
                )
            )

    # スレッドごとに Thread を作る
    threads: list[Thread] = []
    for thread_id in thread_ids:
        messages = messages_by_thread[thread_id]
        # 発言を created_at の古い順（同じなら id の順）に並べる
        messages.sort(key=lambda m: (m.created_at, m.id))

        if thread_id in thread_meta:
            meta = thread_meta[thread_id]
            parent_id = meta["channel_id"]
            created_at = meta["created_at"]
            title = meta["title"]
            tags = meta["tags"]
            owner_id = meta["owner_id"]
        else:
            # threads の表に行が無いスレッド
            if messages:
                # 発言の channel_id を取得
                channel_row = shared.execute(
                    "SELECT channel_id FROM messages WHERE message_id = ?",
                    (messages[0].id,),
                ).fetchone()
                parent_id = channel_row[0] if channel_row is not None else ""
                created_at = messages[0].created_at
            else:
                parent_id = ""
                created_at = start
            title = ""
            tags = ()
            owner_id = ""

        threads.append(
            Thread(
                id=thread_id,
                parent_id=parent_id,
                title=title,
                tags=tags,
                created_at=created_at,
                messages=tuple(messages),
                owner_id=owner_id,
            )
        )

    threads = _merge_pairs(threads, keys)

    # 返すスレッドの並びは、created_at の古い順（同じなら id の順）
    threads.sort(key=lambda t: (t.created_at, t.id))
    return threads


def _merge_pairs(threads: list[Thread], keys: dict[str, str]) -> list[Thread]:
    """組のスレッドを1つにする。題名・タグ・持ち主は組の ID のスレッド（無ければいちばん古いもの）から取る。"""
    groups: dict[str, list[Thread]] = {}
    for thread in threads:
        groups.setdefault(key_of(keys, thread.id), []).append(thread)
    merged: list[Thread] = []
    for key, group in groups.items():
        if len(group) == 1 and group[0].id == key:
            merged.append(group[0])
            continue
        group.sort(key=lambda t: (t.created_at, t.id))
        base = next((thread for thread in group if thread.id == key), group[0])
        messages = sorted((message for thread in group for message in thread.messages), key=lambda m: (m.created_at, m.id))
        merged.append(replace(base, id=key, created_at=group[0].created_at, messages=tuple(messages)))
    return merged
