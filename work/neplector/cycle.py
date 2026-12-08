"""1回の処理（サイクル）：除外の反映 → 取り込み → 同じ会話の組 → 会話の読み取り（会話が落ち着いたら読む。ADR 0015） → 話題の名前の整理 → 日ごとの集計 → 本文の期限 → 処理の記録（docs/design/overview.md の3）。

サービスは、ここではなく `serve` が、サービスごとの時刻に動かす（ADR 0015・0024）。動かし方（`run_service`）は、ここに置く。
サービスはコミュニティが選んで入れるオプションで、互いに依存しない（ADR 0013）。1つが失敗しても、ほかのサービスと Neplector の処理は止めない。
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .category_reading import with_auto_channels
from .changes import prune_changes
from .conversation_reader import read_conversations
from .daily_stats import rebuild_daily_stats
from .pairs import link_pairs
from .private_state import add_excluded, excluded_ids, expire_texts
from .purge import forget_old_deleted, purge_user
from .reply_reader import read_settled_replies
from .topic_step import refresh_topic_names


@dataclass(frozen=True)
class ServiceFailure:
    name: str      # 設定の services.name
    reason: str    # 例：「終了コード 1」「10分で終わらず止めました」「起動できませんでした（FileNotFoundError: …）」


@dataclass(frozen=True)
class CycleResult:
    run_id: int
    status: str                      # "ok" か "error"
    error: str | None                # "error" のとき、f"{type(e).__name__}: {e}"
    conversations: int               # read_conversations の conversations
    transcripts: int                 # read_conversations の transcripts
    failed: int                      # read_conversations の failed
    topics_refreshed: bool           # refresh_topic_names の返り値
    read_through: datetime | None    # この時刻より前の会話は、全部読み終わった（"error" のときは None）


def _known_topics(shared) -> tuple[str, ...]:
    """すでにある話題の名前：current_topics ビューの name ごとの COUNT(DISTINCT message_id) の多い順（同じなら name の順）、最大40件。"""
    rows = shared.execute(
        "SELECT name FROM current_topics GROUP BY name ORDER BY COUNT(DISTINCT message_id) DESC, name LIMIT 40"
    ).fetchall()
    return tuple(name for (name,) in rows)


def run_service(service, run_command) -> ServiceFailure | None:
    """サービスのコマンドを1つ動かす。run_command(command, timeout=秒) は subprocess.run と同じ形。
    起動できない・時間切れ・終了コードが 0 でない、のどれも例外にせず、失敗として返す。"""
    try:
        returncode = run_command(list(service.command), timeout=service.timeout_minutes * 60).returncode
    except subprocess.TimeoutExpired:
        return ServiceFailure(service.name, f"{service.timeout_minutes}分で終わらず止めました")
    except Exception as e:  # noqa: BLE001（サービスの失敗で、ほかのサービスを止めない）
        return ServiceFailure(service.name, f"起動できませんでした（{type(e).__name__}: {e}）")
    if returncode != 0:
        return ServiceFailure(service.name, f"終了コード {returncode}")
    return None


def run_cycle(private, shared, config, now, fetch, read_llm, names_llm, usages=(), tell=None) -> CycleResult:
    """tell：運営者に知らせる（同じ会話の組にできなかったチャンネルなど）。無ければ知らせない。"""
    started_at = now.astimezone(timezone.utc).isoformat()
    with shared:
        run_id = shared.execute(
            "INSERT INTO runs (started_at, status) VALUES (?, 'running')",
            (started_at,),
        ).lastrowid

    conversations = 0
    transcripts = 0
    failed = 0
    topics_refreshed = False
    read_through: datetime | None = None

    try:
        for user_id in config.excluded_ids:
            add_excluded(private, user_id, "config", now)
        excluded = excluded_ids(private)

        fetch(private, shared, excluded)

        for user_id in sorted(excluded):
            purge_user(private, shared, user_id)

        # 同じ会話の組を作る（ADR 0035 判断7・0048）。読む前に作り、新しい組の発言を組として読む
        for notice in link_pairs(private, shared, config.linked_categories, now):
            if tell is not None:
                tell(notice)

        result = read_conversations(
            private, shared, read_llm, config.read_model, now, excluded, _known_topics(shared),
            gap=timedelta(hours=config.settle_hours), span=timedelta(hours=config.max_span_hours),
            max_messages=config.max_messages,
        )
        conversations, transcripts, failed = result.conversations, result.transcripts, result.failed
        read_through = result.oldest_unread or now
        read_settled_replies(private, shared, read_llm, with_auto_channels(config, private), now, excluded)   # 速報しないチャンネルの応答先（ADR 0030 判断2）

        topics_refreshed = refresh_topic_names(private, shared, names_llm)
        rebuild_daily_stats(shared, config.tz)
        expire_texts(shared, now, config.text_days)
        prune_changes(shared, now)
        forget_old_deleted(private, now)
    except Exception as e:
        finished_at = now.astimezone(timezone.utc).isoformat()
        with shared:
            shared.execute(
                "UPDATE runs SET finished_at = ?, status = 'error', conversations_read = ? WHERE run_id = ?",
                (finished_at, conversations, run_id),
            )
        return CycleResult(
            run_id, "error", f"{type(e).__name__}: {e}",
            conversations, transcripts, failed, topics_refreshed, None,
        )

    finished_at = now.astimezone(timezone.utc).isoformat()
    ai_calls = sum(u.calls for u, _ in usages)
    costs = [u.cost_usd(model) for u, model in usages]
    cost_usd = None if (not usages or any(c is None for c in costs)) else sum(costs)
    with shared:
        shared.execute(
            "UPDATE runs SET finished_at = ?, status = 'ok', conversations_read = ?, ai_calls = ?, cost_usd = ? WHERE run_id = ?",
            (finished_at, conversations, ai_calls, cost_usd, run_id),
        )
        shared.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('read_through', ?)", (read_through.astimezone(timezone.utc).isoformat(),))

    return CycleResult(
        run_id, "ok", None,
        conversations, transcripts, failed, topics_refreshed, read_through,
    )
