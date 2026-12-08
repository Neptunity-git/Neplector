"""画像を読む順番待ちの表（ADR 0063 判断4・5）。

積む：30分ごとの処理の初めに、記録済みの添付から、人が貼った静止画を積む（取り込みのコードは変えない）。
読む：貼られた古い順に取り出し、画像を取り寄せて読み、結果を shared.db に書く。
失敗：受付が中身を見て断った（permanent）なら、その場で諦める。ほかは回数を数え、MAX_ATTEMPTS 回で諦める。
受付に届かない・時間切れ・受付の中の失敗のときは、その回の残りは試さない（待っている全部の回数が増えないように）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Collection

from .image_reading import PROMPT_VERSION, ImageReading, ImageReadingError, read_image
from .llm import ImageLlmError

MAX_ATTEMPTS = 5
STATIC_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp")   # GIF は読まない（ADR 0063 判断1）
ERROR_MAX_CHARS = 500


@dataclass(frozen=True)
class QueuedImage:
    message_id: str
    attachment_id: str
    created_at: str
    attempts: int


@dataclass(frozen=True)
class ReadSummary:
    done: int
    failed: int
    gave_up: int
    stopped: bool
    worker_answered: bool = False   # 止めた理由：真なら受付が失敗を返した、偽なら受付に届かない・時間切れ


def _now_iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat()


def fill_queue(private: sqlite3.Connection, shared: sqlite3.Connection, read_from: str,
               excluded: Collection[str], now: datetime) -> int:
    """shared.db の添付から、人が貼った静止画を image_queue に積み、新しく積んだ数を返す。"""
    now_iso = _now_iso(now)
    placeholders = ",".join("?" for _ in STATIC_IMAGE_TYPES)
    rows = shared.execute(
        f"""SELECT n.message_id, n.attachment_id, n.created_at
            FROM attachment_names n
            JOIN attachment_files f ON f.message_id = n.message_id AND f.attachment_id = n.attachment_id
            WHERE f.kind = 'image'
              AND f.content_type IN ({placeholders})
              AND n.created_at >= ?""",
        (*STATIC_IMAGE_TYPES, read_from)).fetchall()
    excluded_set = set(excluded)
    new_count = 0
    with private:
        for message_id, attachment_id, created_at in rows:
            author = shared.execute(
                "SELECT author_id FROM messages WHERE message_id = ?", (message_id,)).fetchone()
            if author is not None and author[0] in excluded_set:
                continue
            before = private.execute(
                "SELECT 1 FROM image_queue WHERE message_id = ? AND attachment_id = ?",
                (message_id, attachment_id)).fetchone()
            if before is not None:
                continue
            private.execute(
                "INSERT OR IGNORE INTO image_queue (message_id, attachment_id, created_at, queued_at, status, attempts, last_error, updated_at) "
                "VALUES (?, ?, ?, ?, 'waiting', 0, NULL, ?)",
                (message_id, attachment_id, created_at, now_iso, now_iso))
            new_count += 1
    return new_count


def take_waiting(private: sqlite3.Connection, limit: int) -> list[QueuedImage]:
    """status = 'waiting' の行を、created_at・message_id・attachment_id の順に並べて、最大 limit 件を返す。"""
    rows = private.execute(
        "SELECT message_id, attachment_id, created_at, attempts FROM image_queue "
        "WHERE status = 'waiting' ORDER BY created_at, message_id, attachment_id LIMIT ?",
        (limit,)).fetchall()
    return [QueuedImage(message_id, attachment_id, created_at, attempts) for message_id, attachment_id, created_at, attempts in rows]


def mark_done(private: sqlite3.Connection, shared: sqlite3.Connection, item: QueuedImage,
              reading: ImageReading, text_model: str, describe_model: str, now: datetime) -> int | None:
    """読んだ結果を shared.db に書き、image_queue の行を done にする。足した image_readings の行番号を返す。
    読んでいるあいだに発言が消された・貼った人が外れた（attachment_names の行が無い）なら、結果を書かずに諦め、None を返す。
    消すのは別のスレッドなので、確かめと書き込みを1つの文にして、あいだに消されないようにする（ADR 0063 判断5）。"""
    now_iso = _now_iso(now)
    with shared:
        cursor = shared.execute(
            "INSERT INTO image_readings (message_id, attachment_id, kind, spoiler, text_model, describe_model, prompt_version, read_at) "
            "SELECT n.message_id, n.attachment_id, ?, COALESCE(f.spoiler, 0), ?, ?, ?, ? FROM attachment_names n "
            "LEFT JOIN attachment_files f ON f.message_id = n.message_id AND f.attachment_id = n.attachment_id "
            "WHERE n.message_id = ? AND n.attachment_id = ?",
            (reading.kind, text_model, describe_model, PROMPT_VERSION, now_iso, item.message_id, item.attachment_id))
        reading_id = cursor.lastrowid if cursor.rowcount else None
        if reading_id is not None:   # 同じ区切りの中なので、行を足したあとは消す側が待つ
            shared.execute(
                "INSERT INTO image_texts (image_reading_id, message_id, attachment_id, created_at, text, description) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (reading_id, item.message_id, item.attachment_id, item.created_at, reading.text, reading.description))
    if reading_id is None:
        with private:
            private.execute(
                "UPDATE image_queue SET status = 'gave_up', last_error = ?, updated_at = ? WHERE message_id = ? AND attachment_id = ?",
                ("読んでいるあいだに消された", now_iso, item.message_id, item.attachment_id))
        return None
    with private:
        private.execute(
            "UPDATE image_queue SET status = 'done', last_error = NULL, updated_at = ? WHERE message_id = ? AND attachment_id = ?",
            (now_iso, item.message_id, item.attachment_id))
    return reading_id


def mark_failed(private: sqlite3.Connection, item: QueuedImage, error: str, permanent: bool, now: datetime) -> bool:
    """失敗を1回数える。諦めたら True、まだ待つなら False を返す。"""
    now_iso = _now_iso(now)
    row = private.execute(
        "SELECT attempts FROM image_queue WHERE message_id = ? AND attachment_id = ?",
        (item.message_id, item.attachment_id)).fetchone()
    attempts = (row[0] if row is not None else item.attempts) + 1
    gave_up = permanent or attempts >= MAX_ATTEMPTS
    status = "gave_up" if gave_up else "waiting"
    with private:
        private.execute(
            "UPDATE image_queue SET attempts = ?, status = ?, last_error = ?, updated_at = ? WHERE message_id = ? AND attachment_id = ?",
            (attempts, status, error[:ERROR_MAX_CHARS], now_iso, item.message_id, item.attachment_id))
    return gave_up


def read_waiting(private: sqlite3.Connection, shared: sqlite3.Connection,
                 fetch: Callable[[QueuedImage], bytes | None],
                 text_llm: Callable[[str, bytes], str], describe_llm: Callable[[str, bytes], str],
                 text_model: str, describe_model: str, limit: int, now: datetime) -> ReadSummary:
    """waiting の画像を古い順に読み、結果を shared.db に書く。"""
    done = failed = gave_up = 0
    stopped = worker_answered = False
    for item in take_waiting(private, limit):
        image = fetch(item)
        if image is None:
            if mark_failed(private, item, "画像を取り出せません（消された・見られない・大きすぎる）", True, now):
                gave_up += 1
            else:
                failed += 1
            continue
        try:
            reading = read_image(image, text_llm, describe_llm)
        except ImageLlmError as exc:
            if mark_failed(private, item, str(exc), exc.permanent, now):
                gave_up += 1
            else:
                failed += 1
            if not exc.permanent:
                stopped, worker_answered = True, exc.answered
                break
            continue
        except ImageReadingError as exc:
            if mark_failed(private, item, str(exc), False, now):
                gave_up += 1
            else:
                failed += 1
            continue
        if mark_done(private, shared, item, reading, text_model, describe_model, now) is None:
            gave_up += 1
        else:
            done += 1
    return ReadSummary(done=done, failed=failed, gave_up=gave_up, stopped=stopped, worker_answered=worker_answered)
