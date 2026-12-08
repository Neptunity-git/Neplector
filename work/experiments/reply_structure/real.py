"""実験（実際の会話）：AI に応答先を読ませ、発案者が目で確かめるための表を作る。

- 本番の DB を読み取り専用で開く（動いている serve の邪魔をしない。何も書かない）
- 外れた人・bot は、本番の読み取りと同じに扱う（filter_thread・仮名）
- 表は data/experiments/reply_structure/ に書く（data/ はコミットしない。実データをコミットに入れない）

使い方（work フォルダで）：
    ..\\.venv\\Scripts\\python.exe -X utf8 experiments/reply_structure/real.py [--days 30] [--messages 60] [--seed 1]
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
ROOT = WORK.parent
sys.path.insert(0, str(WORK))
sys.path.insert(0, str(HERE))

from run import VARIANTS, add_gap_lines, build_prompt, parse  # noqa: E402
from neplector.config import load_config  # noqa: E402
from neplector.conversations import pick_conversations  # noqa: E402
from neplector.env import load_env  # noqa: E402
from neplector.llm import Usage, make_claude_llm  # noqa: E402
from neplector.preprocess import OPTED_OUT_AUTHOR, assign_pseudonyms, filter_thread  # noqa: E402
from neplector.private_state import read_excluded_file  # noqa: E402
from neplector.thread_loader import load_threads  # noqa: E402
from neplector.transcript import render_transcripts  # noqa: E402

JST = timezone(timedelta(hours=9))
CONTEXT = 20   # 本番と同じく、前の20件を参考に付ける


def open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--messages", type=int, default=60, help="確かめてもらう発言の数の目安")
    parser.add_argument("--min", type=int, default=6, help="1つの会話の発言の数の下限")
    parser.add_argument("--max", type=int, default=25, help="1つの会話の発言の数の上限")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--variant", default="original", choices=VARIANTS)
    parser.add_argument("--effort", default="medium", choices=("low", "medium", "high"))
    parser.add_argument("--now", help="この時刻（ISO 8601）に動かしたことにする。前と同じ会話を選び直すため")
    args = parser.parse_args()

    load_env(ROOT / ".env")
    data = ROOT / "data"
    config = load_config(data / "neplector.toml")
    private, shared = open_ro(data / "private.db"), open_ro(data / "shared.db")
    excluded = {row[0] for row in private.execute("SELECT user_id FROM excluded")} | set(config.excluded_ids)
    if config.excluded_ids_file:
        excluded |= read_excluded_file((data / config.excluded_ids_file).resolve())

    now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
    threads = load_threads(private, shared, now - timedelta(days=args.days), now + timedelta(days=1))
    threads = [replace(t, messages=tuple(m for m in t.messages if m.created_at <= now)) for t in threads]
    candidates = []
    for thread in threads:
        recent = [m for m in thread.messages if m.created_at >= now - timedelta(days=args.days)]
        for conversation in pick_conversations(recent, now):
            people = {m.author_id for m in conversation if m.author_id not in excluded}
            if args.min <= len(conversation) <= args.max and len(people) >= 2:
                candidates.append((thread, conversation))
    random.Random(args.seed).shuffle(candidates)

    usage = Usage()
    llm = make_claude_llm(model=args.model, usage=usage, effort=args.effort)
    picked, total = [], 0
    for thread, conversation in candidates:
        if total >= args.messages:
            break
        i = thread.messages.index(conversation[0])
        j = thread.messages.index(conversation[-1])
        begin = max(0, i - CONTEXT)
        kept = list(thread.messages[begin:j + 1])
        if begin > 0:
            kept.insert(0, thread.messages[0])
        pseudonyms = assign_pseudonyms([m.author_id for m in kept])
        filtered = filter_thread(replace(thread, messages=tuple(kept)), frozenset(excluded))
        transcripts = render_transcripts(filtered, pseudonyms, 6000)
        if len(transcripts) != 1:
            continue   # 1回で渡せない長さの会話は、この実験では使わない
        transcript = transcripts[0]
        local_of = {message_id: local for local, message_id in transcript.local_to_message.items()}
        judged_ids = {m.id for m in conversation} & set(local_of)
        judged = sorted((local_of[m] for m in judged_ids), key=lambda x: int(x[1:]))
        if not judged:
            continue
        judged_authors = {transcript.local_to_author[x] for x in judged}
        if judged_authors <= {OPTED_OUT_AUTHOR}:
            continue
        first = judged[0]
        try:
            text = transcript.text
            if "gap" in args.variant:
                created = {m.id: m.created_at for m in filtered.messages}
                text = add_gap_lines(text, {local: created[mid] for local, mid in transcript.local_to_message.items()})
            answers = parse(llm(build_prompt(text, first if first != "m1" else None, args.variant)))
        except Exception as e:
            print(f"読めなかった返事：{type(e).__name__}", file=sys.stderr)
            continue
        picked.append((thread, transcript, judged, answers))
        total += len(judged)

    out_dir = data / "experiments" / "reply_structure"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now(JST):%Y%m%d-%H%M%S}-{args.variant}-{args.effort}"
    lines = [f"# 応答先の読み取り：実際の会話（{datetime.now(JST):%Y-%m-%d %H:%M}・{args.model}）", "",
             "**コミットしない（実データ）。** 判定の列の「？」を、合っていれば ○、違えば × に書き換えてください。",
             "× のときは、正しい答え（例：reply m3・new・continuation m5）を書き添えてもらえると助かります。",
             "灰色の行（参考）は、判定しない前の発言です。", "",
             "- new：新しく話し始めた　continuation：自分の直前の発言の続き　reply：前の発言を受けた", ""]
    raw = []
    for n, (thread, transcript, judged, answers) in enumerate(picked, start=1):
        text_lines = transcript.text.split("\n")
        lines += [f"## 会話 {n}", "", text_lines[0], "", "| 番号 | 発言 | AI の答え | 判定 |", "|---|---|---|---|"]
        judged_set = set(judged)
        for line in text_lines[1:]:
            local = line.split(" ", 1)[0]
            body = line.replace("|", "｜")
            if local not in transcript.local_to_message:
                lines.append(f"|  | {body} |  |  |")       # 日付の区切り
            elif local not in judged_set:
                lines.append(f"| <span style=\"color:gray\">{local}</span> | <span style=\"color:gray\">{body.split(' ', 1)[1]}</span> | （参考） |  |")
            else:
                kind, to = answers.get(local, ("（答え無し）", frozenset()))
                target = ",".join(sorted(to, key=lambda x: int(x[1:]))) if to else ""
                lines.append(f"| **{local}** | {body.split(' ', 1)[1]} | {kind} {target} | ？ |")
                raw.append({"conversation": n, "message": local, "type": kind, "to": sorted(to)})
        lines.append("")
    sheet = out_dir / f"real-{stamp}.md"
    sheet.write_text("\n".join(lines), encoding="utf-8")
    (out_dir / f"real-{stamp}.json").write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    cost = usage.cost_usd(args.model)
    print(f"{usage}")
    print(f"会話 {len(picked)} 本・判定した発言 {total} 件・呼び出し {usage.calls} 回・費用 {'不明' if cost is None else f'${cost:.3f}'}")
    print(f"書きました：{sheet}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
