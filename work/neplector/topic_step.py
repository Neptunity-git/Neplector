"""話題の名前の整理（ADR 0006）：新しい名前が出たときだけ AI に似た名前をまとめさせ、shared.db の名前の表を作り直す。"""

from __future__ import annotations

import json
import sqlite3

from .private_state import get_state, set_state
from .reading_store import save_topic_names
from .topics import canonical, consolidate, unchecked_names


def _counts(shared: sqlite3.Connection, aliases: dict[str, str]) -> dict[str, int]:
    """current_topics から (canonical(raw_name), message_id) の重なりを除いて、名前ごとに件数を数える。"""
    rows = shared.execute("SELECT DISTINCT raw_name, message_id FROM current_topics").fetchall()
    seen: set[tuple[str, str]] = set()
    counts: dict[str, int] = {}
    for raw_name, message_id in rows:
        name = canonical(raw_name, aliases)
        key = (name, message_id)
        if key in seen:
            continue
        seen.add(key)
        counts[name] = counts.get(name, 0) + 1
    return counts


def _checked_names(private: sqlite3.Connection) -> set[str] | None:
    """前回見た名前（まとめた後の名前）。まだ一度も整理していなければ None。"""
    rows = private.execute("SELECT name FROM topic_checked").fetchall()
    if not rows:
        return None
    return {row[0] for row in rows}


def _replace_checked(private: sqlite3.Connection, names) -> None:
    """topic_checked を全部消してから、名前で置き換える。"""
    with private:
        private.execute("DELETE FROM topic_checked")
        for name in sorted(names):
            private.execute("INSERT INTO topic_checked (name) VALUES (?)", (name,))


def refresh_topic_names(private: sqlite3.Connection, shared: sqlite3.Connection, llm) -> bool:
    """新しい名前が出たときだけ AI に似た名前をまとめさせ、shared.db の名前の表を作り直す。

    AI を呼んだら True、呼ばなかったら False を返す。
    """
    raw = get_state(private, "topic_aliases")
    aliases = json.loads(raw) if raw else {}

    counts = _counts(shared, aliases)
    checked = _checked_names(private)

    called = False
    if unchecked_names(counts, checked) and len(counts) >= 2:
        new_aliases = consolidate(counts, llm, aliases)
        set_state(private, "topic_aliases", json.dumps(new_aliases, ensure_ascii=False))
        counts = _counts(shared, new_aliases)
        _replace_checked(private, counts)
        aliases = new_aliases
        called = True

    save_topic_names(shared, aliases)
    return called
