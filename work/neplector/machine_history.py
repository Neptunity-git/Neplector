"""機械の様子の記録（ADR 0056 判断3）。5分ごとに1行書き、7日より古い行は消す。管理画面の推移のグラフのために読む。sudo は要らない。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .admin_usage import read_jsonl
from .machine_status import Machine

HISTORY_KEEP = timedelta(days=7)


def history_path(data: Path) -> Path:
    """管理画面のサービスが書ける data/admin に置く（data/logs は読むだけ）。"""
    return Path(data) / "admin" / "machine-history.jsonl"


def snapshot(machine: Machine, now: datetime) -> dict:
    """機械の様子を、記録の1行にする。読めない値は None。"""
    memory_used = None
    if machine.memory_total is not None and machine.memory_available is not None:
        memory_used = machine.memory_total - machine.memory_available
    return {
        "at": now.astimezone(timezone.utc).replace(microsecond=0).isoformat(),
        "load": machine.load[0] if machine.load is not None else None,
        "cpus": machine.cpus,
        "memory_used": memory_used,
        "memory_total": machine.memory_total,
        "disks": [{"path": disk.path, "free": disk.free, "total": disk.total} for disk in machine.disks],
        "temp_max": max((value for _, value in machine.temperatures), default=None),
        "battery": machine.batteries[0].capacity if machine.batteries else None,
        "on_mains": machine.on_mains,
    }


def _time_of(row: dict) -> datetime | None:
    """行の時刻。時差の無い時刻は UTC とみなす。無い・読めなければ None。"""
    at = row.get("at")
    if not isinstance(at, str):
        return None
    try:
        moment = datetime.fromisoformat(at)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def record(path: Path, row: dict, now: datetime, keep: timedelta = HISTORY_KEEP) -> None:
    """row を終わりに足し、keep より古い行・時刻の無い行を消す。書きかけのファイルを残さないよう、別の名前に書いてから置き換える。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    oldest = now - keep
    rows = [item for item in read_jsonl(path) if (moment := _time_of(item)) is not None and moment >= oldest]
    rows.append(row)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in rows), encoding="utf-8")
    os.replace(temporary, path)


def read_history(path: Path, now: datetime, keep: timedelta = HISTORY_KEEP) -> list[dict]:
    """keep の間（now まで）の行を、時刻の古い順に（同じ時刻ならファイルの順）。"""
    oldest = now - keep
    found = [(moment, index, item) for index, item in enumerate(read_jsonl(Path(path)))
             if (moment := _time_of(item)) is not None and oldest <= moment <= now]
    found.sort(key=lambda entry: (entry[0], entry[1]))
    return [item for _, _, item in found]
