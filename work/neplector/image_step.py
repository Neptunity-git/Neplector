"""30分ごとの処理のあとに、画像を読む（ADR 0063 判断4）。

設定の images.worker_url が空なら、何もしない（告知の追記を出すまで書かない）。
積む（fill_queue）→ 古い順に PER_CYCLE 枚まで読む（read_waiting）。読む直前に、発言を Discord から取り直して画像を取る。
画像は読むあいだだけメモリに置き、ディスクに保存しない。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timezone, tzinfo
from typing import Callable, Collection

from .discord_requests import DiscordError
from .image_queue import QueuedImage, ReadSummary, fill_queue, read_waiting

PER_CYCLE = 20                          # 1回に読む上限。1枚 約15秒で約5分。時刻の仕事（速報など）を長く止めない
MAX_IMAGE_BYTES = 25 * 1024 * 1024      # これより大きい画像は取らない（VM-1 のメモリと、受付の上限 40MB＝base64 で約4/3倍）
GONE_STATUSES = (403, 404)              # 消された・見られない。送り直しても同じなので諦める


def read_from_utc(day: date, tz: tzinfo) -> str:
    """設定の images.read_from（コミュニティの時刻の日付）の0時を、UTC の ISO 形式にする（台帳の created_at と比べるため）。"""
    return datetime.combine(day, time(0), tzinfo=tz).astimezone(timezone.utc).isoformat()


def make_image_fetch(shared: sqlite3.Connection, client, excluded: Collection[str]) -> Callable[[QueuedImage], bytes | None]:
    """順番待ちの画像の中身を取る関数を作る。取れない（消された・見られない・大きすぎる・外れた人）なら None。
    Discord に届かない・時間切れなどは例外のまま返す（その回は止め、数えずに次の回にまた試す）。"""
    excluded_set = set(excluded)

    def fetch(item: QueuedImage) -> bytes | None:
        row = shared.execute(
            "SELECT m.thread_id, m.author_id, f.size FROM messages m "
            "JOIN attachment_files f ON f.message_id = m.message_id AND f.attachment_id = ? "
            "WHERE m.message_id = ?",
            (item.attachment_id, item.message_id)).fetchone()
        if row is None:
            return None
        thread_id, author_id, size = row
        if author_id in excluded_set:          # 積んだあとに外れた人（消すのは外したときの処理。ここでは読まないだけ）
            return None
        if size is not None and size > MAX_IMAGE_BYTES:
            return None
        try:
            image = client.read_attachment(thread_id, item.message_id, item.attachment_id)
        except DiscordError as error:
            if error.status in GONE_STATUSES:
                return None
            raise
        return image if len(image) <= MAX_IMAGE_BYTES else None

    return fetch


def read_images(private: sqlite3.Connection, shared: sqlite3.Connection, config, client, excluded: Collection[str],
                now: datetime, text_llm: Callable[[str, bytes], str],
                describe_llm: Callable[[str, bytes], str]) -> tuple[int, ReadSummary] | None:
    """画像を積んで読み、（新しく積んだ数, 読んだ結果）を返す。worker_url が空なら None。"""
    images = config.images
    if not images.worker_url or images.read_from is None:
        return None
    queued = fill_queue(private, shared, read_from_utc(images.read_from, config.tz), excluded, now)
    summary = read_waiting(private, shared, make_image_fetch(shared, client, excluded), text_llm, describe_llm,
                           images.text_model, images.describe_model, PER_CYCLE, now)
    return queued, summary


def describe_result(queued: int, summary: ReadSummary) -> tuple[str, str] | None:
    """ログの1行（絵文字, 本文）。何も起きなければ None。誰の名前も ID も入れない。"""
    if not (queued or summary.done or summary.failed or summary.gave_up or summary.stopped):
        return None
    text = f"画像：積んだ {queued}・読んだ {summary.done}・失敗 {summary.failed}・諦めた {summary.gave_up}"
    if summary.stopped and summary.worker_answered:
        text += "（AI 係の受付の中で失敗したので、残りは次の回に。箱の ai-worker のログを見る）"
    elif summary.stopped:
        text += "（AI 係の受付に届かない・時間切れなので、残りは次の回に）"
    return ("⚠️" if summary.failed or summary.gave_up or summary.stopped else "✅"), text
