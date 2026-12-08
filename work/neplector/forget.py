"""外れた人・消された発言とスレッドを、サービスの忘れるコマンドに伝える（ADR 0019 判断4）。"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .cycle import ServiceFailure
from .private_state import get_state, set_state

BATCH = 500
API_FORGET_DAYS = 30      # API の「忘れるものの一覧」に残す日数（外れた人の ID が入るので、長く持たない。ADR 0031）
API_FORGET_STATE = "api.forget_seq"

FORGET_SCHEMA = """
CREATE TABLE IF NOT EXISTS forget_log (
    seq INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    queued_at TEXT NOT NULL
);
"""


def open_forget_log(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(FORGET_SCHEMA)
    return connection


def mirror_forgets(private: sqlite3.Connection, forget_log: sqlite3.Connection, now: datetime) -> int:
    """忘れるものを、API が読めるファイルに写す（ADR 0026 判断3）。サービスに伝えて待ち行列から消す前に呼ぶ。
    API は private.db を開けないので、別のファイルにする。shared.db には入れない（外れた人の ID を残さない。0004）。
    写した数を返す。API_FORGET_DAYS より古いものは消す。"""
    cursor = int(get_state(private, API_FORGET_STATE) or 0)
    rows = private.execute(
        "SELECT seq, kind, target_id, queued_at FROM forget_queue WHERE seq > ? ORDER BY seq", (cursor,)
    ).fetchall()
    limit = (now - timedelta(days=API_FORGET_DAYS)).astimezone(timezone.utc).isoformat()
    with forget_log:
        forget_log.executemany("INSERT OR IGNORE INTO forget_log (seq, kind, target_id, queued_at) VALUES (?, ?, ?, ?)", rows)
        forget_log.execute("DELETE FROM forget_log WHERE queued_at < ?", (limit,))
    if rows:
        set_state(private, API_FORGET_STATE, str(rows[-1][0]))
    return len(rows)


def deliver_forgets(private: sqlite3.Connection, services, run_command) -> list[ServiceFailure]:
    failures: list[ServiceFailure] = []
    forget_services = [service for service in services if service.forget]

    for service in forget_services:
        cursor = int(get_state(private, f"forget.{service.name}") or 0)
        rows = private.execute(
            "SELECT seq, kind, target_id FROM forget_queue WHERE seq > ? ORDER BY seq LIMIT ?",
            (cursor, BATCH),
        ).fetchall()
        if not rows:
            continue
        payload = json.dumps({"forget": [{"kind": kind, "id": target_id} for _, kind, target_id in rows]})
        try:
            result = run_command(
                list(service.forget), input=payload, text=True, timeout=service.timeout_minutes * 60
            )
        except subprocess.TimeoutExpired:
            failures.append(ServiceFailure(service.name, f"{service.timeout_minutes}分で終わらず止めました"))
            continue
        except Exception as e:  # noqa: BLE001（サービスの失敗で、ほかのサービスを止めない）
            failures.append(ServiceFailure(service.name, f"起動できませんでした（{type(e).__name__}: {e}）"))
            continue
        if result.returncode != 0:
            failures.append(ServiceFailure(service.name, f"終了コード {result.returncode}"))
            continue
        set_state(private, f"forget.{service.name}", str(rows[-1][0]))

    with private:
        if not forget_services:
            private.execute("DELETE FROM forget_queue")
        else:
            cursors = [int(get_state(private, f"forget.{service.name}") or 0) for service in forget_services]
            private.execute("DELETE FROM forget_queue WHERE seq <= ?", (min(cursors),))

    return failures
