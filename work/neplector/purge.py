"""記録を消す：Discord で消された発言・スレッド（ADR 0004 判断5）、外れた人（ADR 0004・0011）。"""

from __future__ import annotations

import sqlite3

from datetime import datetime, timedelta, timezone

from .changes import CHANNEL_DELETE, MESSAGE_DELETE, REACTION_REMOVE, THREAD_DELETE, message_place, record_change
from .ledger import UNKNOWN_USER
from .pairs import forget_pair_member
from .private_state import queue_forget

REMEMBER_DELETED_DAYS = 2   # 1回の処理より十分長く


def _chunks(items: list, size: int = 500) -> list:
    """リストを size 件ずつに分けたリストのリストを返す。"""
    return [items[i : i + size] for i in range(0, len(items), size)]


def remember_deleted(private: sqlite3.Connection, item_ids: list, now: datetime | None = None) -> None:
    """Discord で消された ID を覚える。取り込みの途中で消されたものを、古い答えで書き戻さないため（ADR 0036）。"""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    with private:
        private.executemany("INSERT OR REPLACE INTO recently_deleted (item_id, deleted_at) VALUES (?, ?)",
                            [(item_id, moment) for item_id in item_ids])


def forget_old_deleted(private: sqlite3.Connection, now: datetime, days: int = REMEMBER_DELETED_DAYS) -> None:
    cutoff = (now - timedelta(days=days)).astimezone(timezone.utc).isoformat()
    with private:
        private.execute("DELETE FROM recently_deleted WHERE deleted_at < ?", (cutoff,))


def delete_messages(private: sqlite3.Connection, shared: sqlite3.Connection, message_ids: list, remember: bool = True) -> None:
    """Discord で消された発言を、private・shared の両方から消す。remember：消したことを覚える（外れた人の分は、戻ったら取り込み直せるよう覚えない）。"""
    if not message_ids:
        return
    if remember:
        remember_deleted(private, message_ids)

    # 台帳か本文にあった発言だけを、サービスに「忘れて」と伝える（ADR 0022）。順は message_ids のまま、重なりは1つに
    found: set = set()
    places: dict = {}
    for chunk in _chunks(message_ids):
        marks = ", ".join("?" * len(chunk))
        for message_id, thread_id, channel_id in shared.execute(
                f"SELECT message_id, thread_id, channel_id FROM messages WHERE message_id IN ({marks})", chunk):
            found.add(message_id)
            places[message_id] = (thread_id, channel_id)
        found.update(row[0] for row in shared.execute(f"SELECT message_id FROM texts WHERE message_id IN ({marks})", chunk))
    queue_forget(private, "message", [item for item in dict.fromkeys(message_ids) if item in found])

    with private:
        for chunk in _chunks(message_ids):
            private.execute(
                "DELETE FROM pending_reactions WHERE message_id IN ({})".format(", ".join("?" * len(chunk))),
                chunk,
            )
            private.execute("DELETE FROM image_queue WHERE message_id IN ({})".format(", ".join("?" * len(chunk))), chunk)

    with shared:
        for chunk in _chunks(message_ids):
            marks = ", ".join("?" * len(chunk))
            # 止まっていたサービスが、もう消えた発言を受け取らないように、前の行を消してから「消えた」だけを残す（ADR 0036）
            shared.execute("DELETE FROM changes WHERE message_id IN ({})".format(marks), chunk)
            for message_id in chunk:
                if message_id in places:
                    record_change(shared, MESSAGE_DELETE, message_id=message_id, thread_id=places[message_id][0],
                                  channel_id=places[message_id][1])
            shared.execute("DELETE FROM texts WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("DELETE FROM forward_texts WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("DELETE FROM image_texts WHERE message_id IN ({})".format(marks), chunk)      # ADR 0063 判断5
            shared.execute("DELETE FROM image_readings WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("DELETE FROM messages WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("DELETE FROM reply_links WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("UPDATE reply_links SET parent_id = NULL WHERE parent_id IN ({})".format(marks), chunk)   # ADR 0030 判断4
            shared.execute("DELETE FROM reactions WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("DELETE FROM reaction_times WHERE message_id IN ({})".format(marks), chunk)
            for table in ("links", "attachments", "attachment_files", "attachment_names", "message_stickers", "forwards", "mentions", "polls", "poll_answers", "poll_votes"):
                shared.execute(f"DELETE FROM {table} WHERE message_id IN ({marks})", chunk)
            shared.execute("DELETE FROM labels WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("DELETE FROM segment_messages WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("DELETE FROM topic_mentions WHERE message_id IN ({})".format(marks), chunk)
            shared.execute("DELETE FROM event_mentions WHERE message_id IN ({})".format(marks), chunk)
            shared.execute(
                "UPDATE messages SET reply_to_id = NULL WHERE reply_to_id IN ({})".format(marks),
                chunk,
            )
            shared.execute(
                "UPDATE labels SET target_message_id = NULL WHERE target_message_id IN ({})".format(marks),
                chunk,
            )


def delete_thread(private: sqlite3.Connection, shared: sqlite3.Connection, thread_id: str) -> None:
    """Discord で消されたスレッドを、private・shared の両方から消す。"""
    remember_deleted(private, [thread_id])
    shared_ids = [row[0] for row in shared.execute("SELECT message_id FROM messages WHERE thread_id = ?", (thread_id,))]
    private_ids = [row[0] for row in shared.execute("SELECT message_id FROM texts WHERE thread_id = ?", (thread_id,))]
    message_ids = list(dict.fromkeys(shared_ids + private_ids))

    delete_messages(private, shared, message_ids)

    row = shared.execute("SELECT channel_id FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
    if row is not None:
        queue_forget(private, "thread", [thread_id])

    with shared:
        shared.execute("DELETE FROM changes WHERE thread_id = ? AND kind IN ('thread.create', 'thread.update')", (thread_id,))
        if row is not None:
            record_change(shared, THREAD_DELETE, thread_id=thread_id, channel_id=row[0])
        shared.execute("DELETE FROM threads WHERE thread_id = ?", (thread_id,))

    forget_pair_member(private, shared, thread_id)   # どこまで読んだかも片付ける。同じ会話の組に残りがいれば、組の分は残す


def delete_channel(private: sqlite3.Connection, shared: sqlite3.Connection, channel_id: str) -> None:
    """Discord で消されたチャンネルを、中のスレッドと発言ごと消す（ADR 0004 判断5・0039）。Discord はチャンネルの発言ごとの知らせを送らない。"""
    threads = [row[0] for row in shared.execute("SELECT thread_id FROM threads WHERE channel_id = ?", (channel_id,))]
    for thread_id in threads:
        delete_thread(private, shared, thread_id)
    remember_deleted(private, [channel_id])
    forget_pair_member(private, shared, channel_id)   # フォーラムは、チャンネルそのものも組に入っている
    with private:
        private.execute("DELETE FROM auto_channels WHERE channel_id = ?", (channel_id,))
    with shared:
        if shared.execute("SELECT 1 FROM channels WHERE channel_id = ?", (channel_id,)).fetchone() is not None:
            record_change(shared, CHANNEL_DELETE, channel_id=channel_id)
        shared.execute("DELETE FROM channels WHERE channel_id = ?", (channel_id,))
        shared.execute("DELETE FROM forum_tags WHERE channel_id = ?", (channel_id,))


def hide_user_in_texts(shared: sqlite3.Connection, user_id: str) -> None:
    """ほかの人の本文の中で、その人を呼んだところを書き換える（ADR 0004・0039）。編集とは扱わない。"""
    for mention in (f"<@{user_id}>", f"<@!{user_id}>"):
        for table in ("texts", "forward_texts"):
            shared.execute(f"UPDATE {table} SET content = REPLACE(content, ?, ?) WHERE instr(content, ?) > 0", (mention, UNKNOWN_USER, mention))


def _drop_forwards_of(shared: sqlite3.Connection, message_ids: list) -> None:
    """外れた人の発言を、ほかの人が転送していたら、その中身を消す（ADR 0040）。転送の行は残す（転送した人の事実なので）。"""
    for chunk in _chunks(message_ids):
        marks = ", ".join("?" * len(chunk))
        forwarders = [row[0] for row in shared.execute(f"SELECT message_id FROM forwards WHERE source_message_id IN ({marks})", chunk)]
        for part in _chunks(forwarders):
            inner = ", ".join("?" * len(part))
            shared.execute(f"DELETE FROM forward_texts WHERE message_id IN ({inner})", part)
            for table in ("image_texts", "image_readings"):   # 転送の中の画像を読んだ結果も（ADR 0063 判断5）
                shared.execute(f"DELETE FROM {table} WHERE message_id IN ({inner}) AND attachment_id IN "
                               f"(SELECT attachment_id FROM attachment_files WHERE from_forward = 1 AND message_id IN ({inner}))", part + part)
            shared.execute(f"DELETE FROM attachment_names WHERE message_id IN ({inner}) AND attachment_id IN "
                           f"(SELECT attachment_id FROM attachment_files WHERE from_forward = 1 AND message_id IN ({inner}))", part + part)
            shared.execute(f"DELETE FROM attachment_files WHERE from_forward = 1 AND message_id IN ({inner})", part)
            shared.execute(f"DELETE FROM message_stickers WHERE message_id IN ({inner})", part)


def purge_user(private: sqlite3.Connection, shared: sqlite3.Connection, user_id: str) -> None:
    """外れた人（本人のコマンド・運営者の設定）と、Discord で削除されたアカウントの記録を消す（ADR 0011）。"""
    message_ids = [row[0] for row in shared.execute("SELECT message_id FROM messages WHERE author_id = ?", (user_id,))]
    with shared:
        _drop_forwards_of(shared, message_ids)
    delete_messages(private, shared, message_ids, remember=False)

    with private:
        private.execute("DELETE FROM pending_reactions WHERE user_id = ?", (user_id,))

    with shared:
        # その人の行を消す。付けていたリアクションが無くなったことは、誰のものかを書かずに残す（数の再現に要る）
        reactions = shared.execute("SELECT message_id, emoji FROM reactions WHERE user_id = ?", (user_id,)).fetchall()
        shared.execute("DELETE FROM changes WHERE user_id = ?", (user_id,))
        for message_id, emoji in reactions:
            thread_id, channel_id = message_place(shared, message_id)
            record_change(shared, REACTION_REMOVE, message_id=message_id, thread_id=thread_id, channel_id=channel_id, emoji=emoji)
        shared.execute("DELETE FROM reactions WHERE user_id = ?", (user_id,))
        shared.execute("DELETE FROM reaction_times WHERE user_id = ?", (user_id,))
        shared.execute("DELETE FROM mentions WHERE kind = 'user' AND target_id = ?", (user_id,))
        hide_user_in_texts(shared, user_id)
        shared.execute("DELETE FROM poll_votes WHERE user_id = ?", (user_id,))
        shared.execute("UPDATE labels SET target_user_id = NULL WHERE target_user_id = ?", (user_id,))
        shared.execute("DELETE FROM members WHERE user_id = ?", (user_id,))
        shared.execute("DELETE FROM member_servers WHERE user_id = ?", (user_id,))
        shared.execute("DELETE FROM membership_snapshots WHERE user_id = ?", (user_id,))
        shared.execute("DELETE FROM role_snapshots WHERE user_id = ?", (user_id,))
        shared.execute("DELETE FROM voice_sessions WHERE user_id = ?", (user_id,))
        shared.execute("DELETE FROM event_interests WHERE user_id = ?", (user_id,))
        shared.execute("UPDATE scheduled_events SET interested = "
                       "(SELECT COUNT(*) FROM event_interests i WHERE i.event_id = scheduled_events.event_id)")
        shared.execute("DELETE FROM daily_stats WHERE user_id = ?", (user_id,))
        shared.execute("DELETE FROM daily_labels WHERE user_id = ?", (user_id,))
        shared.execute("UPDATE threads SET owner_id = NULL, title = NULL WHERE owner_id = ?", (user_id,))
        shared.execute("UPDATE scheduled_events SET creator_id = NULL, name = NULL WHERE creator_id = ?", (user_id,))
