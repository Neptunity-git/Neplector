"""応答先を AI で読む（ADR 0030）。速報（設定で選んだチャンネル）と、確定（ほかのチャンネル）で同じ指示を使う。

- AI が読むのは、返信ボタンを使っていない、本文のある発言だけ。読み始めた時刻（state の since）より前の発言は読まない
- 親はいつも前の発言なので、1回読めば決まる。読み直さない
- 指示は実験（work/experiments/reply_structure/）で決めた最初の版。手を入れすぎない（ADR 0030 の結果）
- AI の答えは、保存する前に機械で確かめる：親は自分より前の発言だけ。2つ以上なら、いちばん後の発言を親にする
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Collection

from .llm import Usage
from .pairs import key_of, pair_keys
from .preprocess import assign_pseudonyms, filter_thread
from .private_state import get_state, set_state
from .reply_links import CONTINUATION, NEW, REPLY, UNKNOWN, save_ai_reply
from .thread_loader import load_threads
from .transcript import render_transcripts

REPLY_PROMPT_VERSION = "1"
CONTEXT_MESSAGES = 20        # 直前の発言を、流れを知るための参考に付ける
RETRY_AFTER = timedelta(minutes=10)   # 通信などで失敗したら、毎分くり返さない（費用を増やさない）
QUICK_SINCE_KEY, SETTLED_SINCE_KEY = "reply.since.quick", "reply.since.settled"


def build_reply_prompt(transcript_text: str, first_message: str) -> str:
    return (
        "あなたは、コミュニティの会話を読み、発言ごとに「どの発言を受けて書かれたか」を判定する係です。\n"
        "このチャットでは、返信ボタンを使わずに返事をすることが多く、1つの話を何回かに分けて書く（連投する）ことも多いです。\n"
        "\n"
        "発言ごとに、type を次のどれかに決めてください：\n"
        "- new：前の発言を受けずに、新しく話し始めた（つぶやき・話題の切り替え・あいさつなど）\n"
        "- continuation：同じ人の、直前の自分の発言の続き。1つの話を分けて書いた、または言い足した\n"
        "- reply：前の発言（ほかの人の発言でも、自分の発言でもよい）を受けて、答えた・反応した・触れた\n"
        "\n"
        "to には、受けた発言の番号を書きます：\n"
        "- reply：受けた発言を1つ以上。いくつかの発言にまとめて反応したなら全部\n"
        "- continuation：続けた自分の発言を1つ\n"
        "- new：空の配列\n"
        "\n"
        "手がかり：\n"
        "- 行の ↩m3 は、返信ボタンで m3 に返信したしるしです\n"
        "- 時刻も手がかりにしてください。同じ人が続けてすぐ書いたものは continuation のことが多く、時間が空いて別の話なら new です\n"
        "- 自分の前の投稿に、時間がたってから触れたもの（補足・その後の報告）は、その投稿への reply です\n"
        "- 迷ったら、いちばん直接に受けている発言を選んでください\n"
        f"- 判定するのは、{first_message} から後の発言だけです。それより前の発言は、流れを知るための参考です（受けた発言としては選んでよい）\n"
        "\n"
        "判定する発言すべてについて、1回ずつ書いてください。出力は、次の形の JSON だけです。説明文やコードブロックは付けないでください。\n"
        '{"messages": [{"message": "m1", "type": "new", "to": []}, {"message": "m2", "type": "reply", "to": ["m1"]}]}\n'
        "\n"
        "以下が会話の記録です。\n"
        + transcript_text
    )


def _number(local: str) -> int:
    return int(local[1:]) if local[:1] == "m" and local[1:].isdigit() else 10**9


def parse_answers(text: str) -> dict[str, tuple[str, str | None]]:
    """AI の返事を {発言の番号: (種類, 親の番号)} にする。読めなければ ValueError。機械の確かめもここで行う。"""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("JSON がありません")
    items = json.loads(text[start:end + 1]).get("messages")
    if not isinstance(items, list):
        raise ValueError("messages がありません")
    answers: dict[str, tuple[str, str | None]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        local, kind, to = str(item.get("message")), item.get("type"), item.get("to") or []
        if kind not in (NEW, CONTINUATION, REPLY) or not isinstance(to, list):
            answers[local] = (UNKNOWN, None)
            continue
        earlier = [str(target) for target in to if _number(str(target)) < _number(local)]
        answers[local] = (kind, None if kind == NEW or not earlier else max(earlier, key=_number))
    return answers


def pending_messages(shared: sqlite3.Connection, channel_ids: Collection[str], since: str, before: datetime | None = None,
                     service_webhooks: Collection[str] = ()) -> dict[str, list[tuple[str, datetime]]]:
    """まだ応答先の決まっていない発言を、スレッド（組なら組）ごとに古い順で返す：{スレッドか組の ID: [(発言, 時刻)]}。
    service_webhooks（設定の service_webhook_ids）の発言は選ばない。どれへの発言かはサービスが知っていて、AI で見分けるのは
    返信ボタンを使わない Discord の発言のため（ADR 0061 の追記）。前後の発言としては AI に渡り、返信の相手にもなる。"""
    if not channel_ids:
        return {}
    marks = ", ".join("?" * len(channel_ids))
    sql = (f"SELECT m.thread_id, m.message_id, m.created_at FROM messages m "
           f"WHERE m.counted = 1 AND m.length > 0 AND m.reply_to_id IS NULL AND m.channel_id IN ({marks}) AND m.created_at >= ? "
           "AND NOT EXISTS (SELECT 1 FROM reply_links r WHERE r.message_id = m.message_id)")
    values: list[str] = [*channel_ids, since]
    if service_webhooks:
        sql += f" AND (m.webhook_id IS NULL OR m.webhook_id NOT IN ({', '.join('?' * len(service_webhooks))}))"
        values.extend(service_webhooks)
    if before is not None:
        sql += " AND m.created_at < ?"
        values.append(before.astimezone(timezone.utc).isoformat())
    keys = pair_keys(shared)   # 同じ会話の組は、組の ID でまとめる（ADR 0035 判断7）
    pending: dict[str, list[tuple[str, datetime]]] = {}
    for thread_id, message_id, created_at in shared.execute(sql + " ORDER BY m.created_at, m.message_id", values):
        pending.setdefault(key_of(keys, thread_id), []).append((message_id, datetime.fromisoformat(created_at)))
    return pending


def due_threads(pending: dict[str, list[tuple[str, datetime]]], now: datetime, quiet: timedelta, max_wait: timedelta) -> dict[str, list[tuple[str, datetime]]]:
    """連投が書き終わるのを少し待つ。最後の発言から quiet たった、または最初の未読から max_wait たったスレッドを選ぶ。"""
    return {thread_id: rows for thread_id, rows in pending.items()
            if now - rows[-1][1] >= quiet or now - rows[0][1] >= max_wait}


@dataclass(frozen=True)
class ReplyResult:
    decided: int      # 応答先を決めた発言の数
    failed: int       # 2回とも読めなかった会話の文章の数


def read_replies(private: sqlite3.Connection, shared: sqlite3.Connection, llm: Callable[[str], str], model: str, now: datetime,
                 excluded: set[str], targets: dict[str, list[tuple[str, datetime]]]) -> ReplyResult:
    """スレッドごとに、targets の発言の応答先を読んで書く。読めなかった発言は unknown にして、読み直さない。
    通信の失敗（llm の例外）はそのまま出す。その発言はまだ決まっていないので、次に読み直す。"""
    if not targets:
        return ReplyResult(0, 0)
    oldest = min(rows[0][1] for rows in targets.values())
    threads = {thread.id: thread for thread in load_threads(private, shared, oldest, now + timedelta(days=1))}
    decided = failed = 0

    for thread_id, rows in targets.items():
        wanted = {message_id for message_id, _ in rows}
        answered: set[str] = set()
        thread = threads.get(thread_id)
        positions = [i for i, message in enumerate(thread.messages) if message.id in wanted] if thread else []
        if positions:
            begin = max(0, positions[0] - CONTEXT_MESSAGES)
            kept = list(thread.messages[begin : positions[-1] + 1])
            if begin > 0:
                kept.insert(0, thread.messages[0])
            pseudonyms = assign_pseudonyms([message.author_id for message in kept])
            filtered = filter_thread(replace(thread, messages=tuple(kept)), frozenset(excluded))
            for transcript in render_transcripts(filtered, pseudonyms):
                locals_wanted = sorted((local for local, message_id in transcript.local_to_message.items() if message_id in wanted), key=_number)
                if not locals_wanted:
                    continue
                prompt = build_reply_prompt(transcript.text, locals_wanted[0])
                answers: dict[str, tuple[str, str | None]] | None = None
                for _ in range(2):   # 読めない返事なら、1回だけ聞き直す
                    try:
                        answers = parse_answers(llm(prompt))
                        break
                    except ValueError:
                        continue
                if answers is None:
                    failed += 1
                    answers = {}
                for local in locals_wanted:
                    kind, parent_local = answers.get(local, (UNKNOWN, None))
                    message_id = transcript.local_to_message[local]
                    if save_ai_reply(shared, message_id, kind, transcript.local_to_message.get(parent_local) if parent_local else None,
                                     now, model, REPLY_PROMPT_VERSION):
                        decided += 1
                    answered.add(message_id)
        # 本文が無くなっていて、AI に渡せなかった発言。毎分選ばれないように閉じる
        for message_id in wanted - answered:
            if save_ai_reply(shared, message_id, UNKNOWN, None, now, model, REPLY_PROMPT_VERSION):
                decided += 1
    return ReplyResult(decided, failed)


def _since(private: sqlite3.Connection, key: str, now: datetime) -> str:
    """読み始める時刻。初めて動かしたときを覚える。過去の発言をまとめて読まない（費用のため。全期間を読むかは別に決める）。"""
    value = get_state(private, key)
    if value is None:
        value = now.astimezone(timezone.utc).isoformat()
        set_state(private, key, value)
    return value


def read_settled_replies(private: sqlite3.Connection, shared: sqlite3.Connection, llm: Callable[[str], str], config, now: datetime, excluded: set[str]) -> ReplyResult:
    """確定：速報しないチャンネルの、落ち着いた発言の応答先を読む（印の読み取りとは別の呼び出し。ADR 0030 判断2）。"""
    channels = [channel for channel in (*config.all_forum_ids, *config.all_channel_ids) if channel not in config.quick_channel_ids]
    since = _since(private, SETTLED_SINCE_KEY, now)
    targets = pending_messages(shared, channels, since, before=now - timedelta(hours=config.settle_hours),
                               service_webhooks=config.service_webhook_ids)
    return read_replies(private, shared, llm, config.read_model, now, excluded, targets)


class QuickReader:
    """速報：設定で選んだチャンネルの応答先を、1〜5分で読む。時刻の仕事のスレッドから1分ごとに呼ぶ。読むものが無ければ AI を呼ばない。"""

    def __init__(self, private: sqlite3.Connection, shared: sqlite3.Connection, llm: Callable[[str], str], config,
                 excluded: Callable[[], set[str]], log: Callable[[str], None] = print, usage: Usage | None = None) -> None:
        self.private, self.shared, self.llm, self.config, self.excluded, self.log, self.usage = private, shared, llm, config, excluded, log, usage
        self.retry_at: datetime | None = None

    def run(self, now: datetime) -> ReplyResult | None:
        if self.retry_at is not None and now < self.retry_at:
            return None
        since = _since(self.private, QUICK_SINCE_KEY, now)
        targets = due_threads(pending_messages(self.shared, self.config.quick_channel_ids, since, service_webhooks=self.config.service_webhook_ids), now,
                              timedelta(seconds=self.config.quick_quiet_seconds), timedelta(seconds=self.config.quick_max_wait_seconds))
        if not targets:
            return None
        before = self.usage.cost_usd(self.config.read_model) if self.usage else None
        try:
            result = read_replies(self.private, self.shared, self.llm, self.config.read_model, now, self.excluded(), targets)
        except Exception as error:  # noqa: BLE001（速報の失敗で、ほかの仕事を止めない）
            self.retry_at = now + RETRY_AFTER
            self.log(f"速報に失敗しました（10分後にまた読みます）: {type(error).__name__}: {error}")
            return None
        self.retry_at = None
        after = self.usage.cost_usd(self.config.read_model) if self.usage else None
        cost = f"・費用 ${after - before:.4f}" if before is not None and after is not None else ""
        self.log(f"速報：発言 {result.decided}件の応答先を読みました（読めなかったもの {result.failed}{cost}）")
        return result
