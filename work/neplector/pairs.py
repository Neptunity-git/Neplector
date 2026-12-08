"""同じ会話の組（ADR 0035 判断7・0048）。別のサーバーにある同じ名前のチャンネルを、1つの会話として読むための印。

- 探すのは、設定の linked_categories に書いたカテゴリの組の中だけ。Discord では、別のカテゴリに同じ名前のチャンネルがあり得る
- チャンネルは、同じ種類・同じ名前のものを組にする。スレッドとフォーラムの投稿は、組になったチャンネルの中で、同じ題名のものを組にする。
  同じ題名が複数あれば、作られた時刻が近いものから組にする
- 名前を見るのは組を作るときだけ。組にしたら ID で固定し、名前が変わっても切らない
- 組の ID（pair_id）は、組の中でいちばん小さい ID（いちばん先に作られたもの）。どこまで読んだか（read_cursors）は組の ID で持つ
- 相手が見つからない・同じ名前が2つ以上あるときは、勝手につながず、運営者に1回だけ知らせる。
  相手は少し遅れてできるので、できてから GRACE たったものだけを知らせる
- この印はサービスを知らない。「この2つは同じ会話」という事実だけを持つ（ADR 0001）
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from .models import snowflake_to_datetime
from .private_state import get_state, set_state

GRACE = timedelta(hours=1)
TOLD_KEY = "pairs.told"   # 運営者に知らせ終わった、組にできなかったチャンネル・スレッド


def pair_keys(shared: sqlite3.Connection) -> dict[str, str]:
    """{チャンネルかスレッドの ID: 組の ID}。組に入っていないものは載らない。"""
    return dict(shared.execute("SELECT item_id, pair_id FROM conversation_pairs"))


def key_of(keys: dict[str, str], thread_id: str) -> str:
    """会話の単位の ID：組に入っていれば組の ID、そうでなければスレッド（テキストチャンネルはチャンネル）の ID。"""
    return keys.get(thread_id, thread_id)


def _created(item_id: str, created_at: str | None = None) -> datetime:
    return datetime.fromisoformat(created_at) if created_at else snowflake_to_datetime(item_id)


def _link(private: sqlite3.Connection, shared: sqlite3.Connection, kind: str, members: list[tuple[str, datetime]], now: datetime,
          cursor: bool = True) -> None:
    """組を作る。どこまで読んだかを、組の ID に1つにまとめる（cursor：フォーラムのチャンネルそのものには発言が無いので、まとめない）。
    2つ目ができる前の発言は、1つのチャンネルにしか無いので、今までの読み取りのまま。2つ目ができてからの分は、組として読み直す。
    まだ読んでいないチャンネルがあれば、その最初から読む（作られた時刻を、読んだところとみなす）。"""
    pair_id = min((item for item, _ in members), key=int)
    cursors = dict(private.execute(
        f"SELECT thread_id, read_until FROM read_cursors WHERE thread_id IN ({', '.join('?' * len(members))})",
        [item for item, _ in members]))
    starts = [max(created for _, created in members)]
    starts += [datetime.fromisoformat(cursors[item]) if item in cursors else created for item, created in members]
    read_until = min(starts)
    stamp = now.astimezone(timezone.utc).isoformat()
    with shared:
        shared.executemany("INSERT OR IGNORE INTO conversation_pairs (item_id, pair_id, kind, paired_at) VALUES (?, ?, ?, ?)",
                           [(item, pair_id, kind, stamp) for item, _ in members])
    if not cursor:
        return
    with private:
        private.executemany("DELETE FROM read_cursors WHERE thread_id = ?", [(item,) for item, _ in members])
        private.execute("INSERT INTO read_cursors (thread_id, read_until) VALUES (?, ?)", (pair_id, read_until.astimezone(timezone.utc).isoformat()))


def _match_channels(shared: sqlite3.Connection, left: str, right: str) -> tuple[list[tuple[str, list[tuple[str, datetime]]]], list[tuple[str, str, str]]]:
    """2つのカテゴリの、まだ組でないチャンネルを、種類と名前で合わせる。返す値：([(種類, 組にするもの)], 組にできないもの [(ID, 名前, 理由)])。"""
    rows = shared.execute(
        "SELECT channel_id, kind, name, category_id FROM channels WHERE category_id IN (?, ?) AND reading = 1 "
        "AND channel_id NOT IN (SELECT item_id FROM conversation_pairs)", (left, right)).fetchall()
    by_name: dict[tuple[str, str], dict[str, list[str]]] = defaultdict(lambda: {left: [], right: []})
    for channel_id, kind, name, category_id in rows:
        by_name[(kind, name)][category_id].append(channel_id)
    pairs, troubles = [], []
    for (kind, name), sides in sorted(by_name.items()):
        a, b = sides[left], sides[right]
        if len(a) == 1 and len(b) == 1:
            pairs.append((kind, [(a[0], _created(a[0])), (b[0], _created(b[0]))]))
        elif len(a) > 1 or len(b) > 1:
            troubles += [(item, name, "同じ名前のチャンネルが2つ以上あります") for item in (*a, *b)]
        else:
            troubles += [(item, name, "相手のサーバーに、同じ名前のチャンネルが見つかりません") for item in (*a, *b)]
    return pairs, troubles


def _match_threads(shared: sqlite3.Connection, left: str, right: str) -> tuple[list[list[tuple[str, datetime]]], list[tuple[str, str, str]]]:
    """組になった2つのチャンネルの中の、まだ組でないスレッドを、題名で合わせる。同じ題名が複数あれば、作られた時刻が近いものから。
    チャンネルの組ができる前のスレッドは、相手が無くて当たり前なので、組にできなくても知らせない。"""
    since = max(_created(left), _created(right))
    rows = shared.execute(
        "SELECT thread_id, channel_id, title, created_at FROM threads WHERE channel_id IN (?, ?) AND thread_id <> channel_id "
        "AND title IS NOT NULL AND thread_id NOT IN (SELECT item_id FROM conversation_pairs)", (left, right)).fetchall()
    by_title: dict[str, dict[str, list[tuple[str, datetime]]]] = defaultdict(lambda: {left: [], right: []})
    for thread_id, channel_id, title, created_at in rows:
        by_title[title][channel_id].append((thread_id, _created(thread_id, created_at)))
    pairs, troubles = [], []
    for title, sides in sorted(by_title.items()):
        candidates = sorted(((abs(a[1] - b[1]), a, b) for a in sides[left] for b in sides[right]), key=lambda c: (c[0], c[1][0], c[2][0]))
        used: set[str] = set()
        for _, a, b in candidates:
            if a[0] not in used and b[0] not in used:
                used |= {a[0], b[0]}
                pairs.append([a, b])
        troubles += [(item, title, "相手のチャンネルに、同じ題名のスレッドが見つかりません")
                     for item, created in (*sides[left], *sides[right]) if item not in used and created > since]
    return pairs, troubles


def link_pairs(private: sqlite3.Connection, shared: sqlite3.Connection, linked_categories, now: datetime) -> list[str]:
    """設定のカテゴリの組の中で、新しい組を作る。運営者に知らせる文（まだ知らせていないもの）を返す。"""
    pending: list[tuple[str, str, str, datetime]] = []
    for left, right in linked_categories:
        pairs, troubles = _match_channels(shared, left, right)
        for kind, members in pairs:
            _link(private, shared, "channel", members, now, cursor=kind == "text")
        pending += [(item, f"#{name}", reason, _created(item)) for item, name, reason in troubles]
        channel_pairs = shared.execute(
            "SELECT p.pair_id, p.item_id FROM conversation_pairs p JOIN channels c ON c.channel_id = p.item_id "
            "WHERE p.kind = 'channel' AND c.category_id IN (?, ?) ORDER BY p.pair_id, p.item_id", (left, right)).fetchall()
        members_of: dict[str, list[str]] = defaultdict(list)
        for pair_id, item in channel_pairs:
            members_of[pair_id].append(item)
        for members in members_of.values():
            if len(members) != 2:
                continue
            pairs, troubles = _match_threads(shared, *members)
            for found in pairs:
                _link(private, shared, "thread", found, now)
            for item, title, reason in troubles:
                row = shared.execute("SELECT created_at FROM threads WHERE thread_id = ?", (item,)).fetchone()
                pending.append((item, f"スレッド「{title}」", reason, _created(item, row[0] if row else None)))

    told = set(json.loads(get_state(private, TOLD_KEY) or "[]"))
    notices = [f"{place}：{reason}（同じ会話の組にしていません）" for item, place, reason, created in pending
               if item not in told and now - created >= GRACE]
    told_now = told | {item for item, _, _, created in pending if now - created >= GRACE}
    if told_now != told:
        set_state(private, TOLD_KEY, json.dumps(sorted(told_now)))
    return notices


def forget_pair_member(private: sqlite3.Connection, shared: sqlite3.Connection, item_id: str) -> None:
    """消されたチャンネル・スレッドを組から外し、どこまで読んだか（read_cursors）を片付ける。
    組にまだ残りがいれば、組の read_cursors は残す（残りの発言を、最初から読み直さないため）。"""
    row = shared.execute("SELECT pair_id FROM conversation_pairs WHERE item_id = ?", (item_id,)).fetchone()
    pair_id = row[0] if row else item_id
    with shared:
        shared.execute("DELETE FROM conversation_pairs WHERE item_id = ?", (item_id,))
    if shared.execute("SELECT 1 FROM conversation_pairs WHERE pair_id = ?", (pair_id,)).fetchone() is not None:
        return
    with private:
        private.execute("DELETE FROM read_cursors WHERE thread_id IN (?, ?)", (item_id, pair_id))
