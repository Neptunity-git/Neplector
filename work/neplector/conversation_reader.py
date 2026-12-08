"""会話が落ち着いたら読む（ADR 0015 判断2）：スレッドごとに、まだ読んでいない発言から落ち着いた会話を選び、1つずつ AI に読ませて shared.db に書く。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Callable

from .conversations import pick_conversations
from .labeling import analyze_transcripts
from .labeling_prompt import PROMPT_VERSION
from .pairs import key_of, pair_keys
from .preprocess import assign_pseudonyms, filter_thread
from .reading_store import save_reading
from .thread_loader import load_threads
from .transcript import render_transcripts


@dataclass(frozen=True)
class ReadResult:
    conversations: int               # 読もうとした会話のまとまりの数
    transcripts: int                 # AI に渡した会話の文章の数（読めたもの ＋ 2回とも読めなかったもの）
    failed: int                      # 2回とも読めなかった文章の数
    labels: int                      # save_reading に渡した印の数
    oldest_unread: datetime | None   # 読み終わったあとも、まだ読んでいない発言のうち、いちばん古い時刻（無ければ None）


def read_conversations(
    private: sqlite3.Connection,
    shared: sqlite3.Connection,
    llm: Callable[[str], str],
    model: str,
    now: datetime,
    excluded: set[str],
    known_topics: tuple[str, ...] = (),
    gap: timedelta = timedelta(hours=2),
    span: timedelta = timedelta(hours=24),
    max_messages: int = 100,
    context_messages: int = 20,
    max_chars: int = 6000,
) -> ReadResult:
    # 1. read_cursors を全部読み、{thread_id: datetime} にする
    cursors: dict[str, datetime] = {}
    for thread_id, read_until in private.execute("SELECT thread_id, read_until FROM read_cursors"):
        cursors[thread_id] = datetime.fromisoformat(read_until)

    # 2. まだ読んでいない発言の、いちばん古い時刻を探す。同じ会話の組は、組の ID で数える（ADR 0035 判断7）
    keys = pair_keys(shared)
    oldest_unread: datetime | None = None
    for thread_id, created_at in shared.execute("SELECT thread_id, created_at FROM messages WHERE counted = 1 AND length > 0"):
        created = datetime.fromisoformat(created_at)
        read_until = cursors.get(key_of(keys, thread_id))
        if read_until is not None and created <= read_until:
            continue
        if oldest_unread is None or created < oldest_unread:
            oldest_unread = created
    if oldest_unread is None:
        return ReadResult(0, 0, 0, 0, None)

    # 3. スレッドを組み立て、thread.id の順に並べる
    threads = load_threads(private, shared, oldest_unread, now + timedelta(days=1))
    threads.sort(key=lambda t: t.id)

    known = list(known_topics)
    conversations = 0
    transcripts = 0
    failed = 0
    labels = 0

    # スレッドごとに、最後に読んだ会話の最後の発言の時刻（read_until の更新値）を記録
    last_read: dict[str, datetime] = {}

    for thread in threads:
        read_until = cursors.get(thread.id)
        # まだ読んでいない発言
        unread = [m for m in thread.messages if read_until is None or m.created_at > read_until]
        if not unread:
            continue

        picked = pick_conversations(unread, now, gap, span, max_messages)
        if not picked:
            continue

        for conversation in picked:
            # a. AI に渡す範囲
            i = thread.messages.index(conversation[0])
            j = thread.messages.index(conversation[-1])
            begin = max(0, i - context_messages)
            kept = list(thread.messages[begin : j + 1])
            if begin > 0:
                kept.insert(0, thread.messages[0])

            # b. 前処理
            pseudonyms = assign_pseudonyms([m.author_id for m in kept])
            filtered = filter_thread(replace(thread, messages=tuple(kept)), frozenset(excluded))
            rendered = render_transcripts(filtered, pseudonyms, max_chars)

            # c. AI に渡す
            readable = {m.id for m in conversation}
            results, failed_count = analyze_transcripts(rendered, llm, tuple(known), readable)

            # d. 結果を書く
            if results:
                scenes = [scene for _, scene in results if scene.message_ids]
                all_labels = [label for labels_list, _ in results for label in labels_list]
                save_reading(
                    shared,
                    conversation[0].created_at,
                    conversation[-1].created_at,
                    model,
                    PROMPT_VERSION,
                    now,
                    scenes,
                    all_labels,
                    set(excluded),
                )
                labels += len(all_labels)

            # e. read_cursors を更新
            with private:
                private.execute(
                    """INSERT INTO read_cursors (thread_id, read_until) VALUES (?, ?)
                    ON CONFLICT(thread_id) DO UPDATE SET read_until = excluded.read_until""",
                    (thread.id, conversation[-1].created_at.isoformat()),
                )
            last_read[thread.id] = conversation[-1].created_at

            # f. 数える
            conversations += 1
            transcripts += len(results) + failed_count
            failed += failed_count

            # known を更新（読めた結果の話題の名前で、まだ無いものを後ろに足す）
            for _, scene in results:
                for topic in scene.topics:
                    if topic.name not in known:
                        known.append(topic.name)

    # 5. oldest_unread：全部のスレッドについて、4 のあとにまだ読んでいない発言のいちばん古い時刻
    oldest: datetime | None = None
    for thread in threads:
        last = last_read.get(thread.id)
        if last is None:
            read_until = cursors.get(thread.id)
        else:
            read_until = last
        for m in thread.messages:
            if read_until is not None and m.created_at <= read_until:
                continue
            if oldest is None or m.created_at < oldest:
                oldest = m.created_at

    return ReadResult(conversations, transcripts, failed, labels, oldest)
